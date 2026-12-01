// `lookup_attr` and the name rules are ported from Chameleon's src/chameleon/utils.py
// (`lookup_attr`) and compiler.py (`NameTransform`); the TALES expression types from
// tales.py (`TalesExpr`, `ExistsExpr`, `NotExpr`, `StructureExpr`, `ImportExpr`, `StringExpr`,
// `ProxyExpr`); modified: evaluated natively over a Rust expression tree instead of generated
// Python code.

//! The fast-path expression tree (D4) and its evaluation.

use std::cell::{Cell, OnceCell, RefCell};
use std::collections::BTreeSet;

use pyo3::exceptions::{
    PyAttributeError, PyKeyError, PyLookupError, PyNameError, PyTypeError, PyUnboundLocalError, PyValueError,
};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::pyclass::CompareOp;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PySlice, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit};

/// CPython's compiler (3.12 to 3.15, from its `STACK_USE_GUIDELINE` of 30): a dict display of
/// up to `DICT_SMALL` pairs has them all on the stack before `BUILD_MAP`; a larger one is
/// built `DICT_CHUNK` pairs at a time, each added as it is evaluated.
const DICT_SMALL: usize = 15;
const DICT_CHUNK: usize = 17;

use chameleon_core::{Escape, FreeVars, Step};

use crate::custom::Custom;
use crate::markdown::MarkdownProfile;
use crate::scope::Scope;

#[derive(Clone, Copy, Debug)]
pub(crate) enum UnaryOp {
    Neg,
    Pos,
    Invert,
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum BinaryOp {
    Add,
    Sub,
    Mul,
    MatMul,
    Div,
    FloorDiv,
    Mod,
    Pow,
    LShift,
    RShift,
    BitOr,
    BitXor,
    BitAnd,
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum CmpOp {
    Rich(CompareOp),
    Is,
    IsNot,
    In,
    NotIn,
}

/// An expression: a Python expression lowered from CPython's `ast` (the census's node
/// types), a TALES expression type, or the exact fallback (a Python function built from the
/// rewritten `ast`).
#[derive(Debug)]
pub(crate) enum Expr {
    /// An ordinary name: local scope, then root, else `NameError`.
    Name(Py<PyString>),
    /// A builtin name: `econtext.get(name, builtin)`, so a render keyword overrides it.
    Builtin(Py<PyString>, Py<PyAny>),
    /// A template builtin (`template`, `macros`, `nothing`, `extra_builtins`): like
    /// [`Expr::Builtin`], with the value the render supplies (the template is never stored
    /// in the program, D4).
    TemplateBuiltin(Py<PyString>),
    /// A template builtin whose name starts with `__` (`__loader`): `NameTransform` leaves
    /// such names alone, so it is the render's value itself, never looked up in the scope.
    RenderBuiltin(Py<PyString>),
    Const(Py<PyAny>),
    /// An attribute of an original constant, resolved at compile time (one level, D4).
    Folded(Py<PyAny>),
    /// `econtext`: the current scope itself.
    Econtext,
    /// `rcontext`: the per-render dict.
    Rcontext,
    /// `translate`, `decode`, `on_error_handler`: Chameleon binds these from the scope
    /// (`econtext['__translate']`, ...) at the start of every render function.
    ScopeKey(Py<PyString>),
    Attr(Box<Expr>, Py<PyString>),
    Call {
        func: Box<Expr>,
        args: Vec<Expr>,
        kwargs: Vec<(Py<PyString>, Expr)>,
    },
    /// Python's `not x`, and the `not:` expression type (`target = not target`).
    Not(Box<Expr>),
    Unary(UnaryOp, Box<Expr>),
    Binary(BinaryOp, Box<Expr>, Box<Expr>),
    And(Vec<Expr>),
    Or(Vec<Expr>),
    Compare(Box<Expr>, Vec<(CmpOp, Expr)>),
    IfExp(Box<Expr>, Box<Expr>, Box<Expr>),
    Subscript(Box<Expr>, Box<Expr>),
    /// `lower:upper:step` in a subscript: `slice(lower, upper, step)`, as `BINARY_SLICE` /
    /// `BUILD_SLICE` build it (missing parts are `None`).
    Slice(Box<[Option<Expr>; 3]>),
    Tuple(Vec<Expr>),
    List(Vec<Expr>),
    Dict(Vec<(Expr, Expr)>),
    /// TALES `a | b`: the first alternative that does not raise one of Chameleon's
    /// `TalesExpr.exceptions`.
    Pipe(Vec<Expr>),
    /// `exists:`: `1`, or `0` if evaluating raised one of `ExistsExpr.exceptions`.
    Exists(Box<Expr>),
    /// `structure:`: the value wrapped in `Markup`.
    Structure(Box<Expr>),
    /// `markdown:` (and the other configured Markdown prefixes): the value converted from
    /// Markdown to HTML, as `Markup` (Phase 11b).
    Markdown(Py<MarkdownProfile>, Box<Expr>),
    /// `import:`: `resolve_dotted(name)`, at every evaluation (it caches imports).
    Import(Py<PyString>),
    /// `string:` and each path of `load:` (Chameleon's `Interpolator`, braces optional).
    Interp(Box<StrInterp>),
    /// A top-level `render_partial(path, **kw)` in an emitted position: a native frame when
    /// `render_partial` is the built-in or `chameleon_partials`' (see [`crate::partials`]), else
    /// the ordinary call (`call`).
    Partial {
        path: Box<Expr>,
        kwargs: Vec<(Py<PyString>, Expr)>,
        call: Box<Expr>,
    },
    /// `f(econtext, rcontext, default_marker, template_builtins)` built by
    /// `chameleon_rs._rewrite`.
    Fallback(Box<Fallback>),
    /// A user-registered expression type, through the AST bridge (`chameleon_rs._bridge`).
    Custom(Box<Custom>),
    /// Non-strict mode: raises `ExpressionError(*args)` (a syntax error deferred to render
    /// time, raised fresh each time, as Chameleon unpickles a new copy).
    Raise(Py<PyTuple>),
    /// Records a nested error token, then evaluates: the sub-expressions an expression type
    /// parses with `engine.parse` (`not:`, `structure:`, a type prefix after a pipe, each
    /// `${...}` of `string:`), which Chameleon gives a `TokenRef` of their own. Holds the
    /// enclosing site's `ExprId` plus one and the token (see [`RenderCtx::nested`]).
    Token(u32, u32, Box<Expr>),
    /// Code run in the render's namespace (see [`NsCode`]).
    Ns(Box<NsCode>),
}

/// A compiled expression site: the expression and its error token (index into the program's
/// token table plus one; `0` leaves the previous token in place). One table, so `eval` does a
/// single bounds check.
#[derive(Debug)]
pub(crate) struct Site {
    pub(crate) expr: Expr,
    pub(crate) token: u32,
    /// The expression contains [`Expr::Token`] nodes: evaluating it clears
    /// [`RenderCtx::nested`] first.
    pub(crate) nested: bool,
    /// How deeply its evaluation recurses ([`Expr::depth`]).
    pub(crate) depth: u32,
}

/// Iterative: the default drop of an expression tree recurses once per level, on whatever
/// thread drops the last reference to the program, whose stack may be far smaller than the
/// compiling thread's (a 546-level `string:` nesting killed a 64 KiB thread). Each node's
/// sub-expressions move to a heap stack before it drops. Values are released on this thread's
/// own stack, as the default drop would release them.
impl Drop for Site {
    fn drop(&mut self) {
        self.expr.dismantle();
    }
}

/// A `<?python ?>` block (`exec`), or a fallback expression that reads a name a code block
/// defined (`eval`): Chameleon inlines both into the render function, whose locals they
/// share. They run with the namespace of the frame running them (one per frame: each macro
/// or slot body is a function of its own in Chameleon) as globals.
#[derive(Debug)]
pub(crate) struct NsCode {
    pub(crate) code: Py<PyAny>,
    /// The `attrs` alias where the code appears.
    pub(crate) attrs: Option<Py<PyDict>>,
    /// Statements (`exec`, the value is `None`) rather than an expression (`eval`).
    pub(crate) exec: bool,
    /// The names the render function binds (see `chameleon_rs._rewrite.compile_code`): a
    /// `NameError` for one of them is an `UnboundLocalError` in Chameleon.
    pub(crate) bound: Py<PySet>,
}

/// The exact fallback: a Python function, and the names its rewritten code reads and writes.
#[derive(Debug)]
pub(crate) struct Fallback {
    pub(crate) func: Py<PyAny>,
    pub(crate) free: FreeVars,
}

/// How an expression type converts a sub-expression to text: the engine settings of the site
/// (`chameleon_core::Engine`), with the default as a Python string.
#[derive(Debug)]
pub(crate) struct TextConv {
    pub(crate) escape: Option<Escape>,
    pub(crate) marker: bool,
    pub(crate) default: Option<Py<PyString>>,
    pub(crate) literal_false: bool,
}

/// An interpolated string: `string:` and the paths of `load:`.
#[derive(Debug)]
pub(crate) struct StrInterp {
    pub(crate) parts: Vec<StrPart>,
    pub(crate) conv: TextConv,
}

#[derive(Debug)]
pub(crate) enum StrPart {
    Text(Py<PyString>),
    Expr(Expr),
}

impl Expr {
    /// Visits every reference the tree holds. Iterative: an expression tree is as deep as the
    /// compile allowed on the thread that compiled it, and the collector traverses it on any
    /// thread, whose stack may be far smaller (recursing, a 546-level `string:` nesting killed
    /// a 64 KiB thread).
    pub(crate) fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        let mut pending = vec![self];
        while let Some(e) = pending.pop() {
            e.traverse_own(visit)?;
            e.for_each_child(&mut |child| pending.push(child));
        }
        Ok(())
    }

    /// The references this node holds itself, not those of its sub-expressions.
    fn traverse_own(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        match self {
            Self::Name(n) | Self::ScopeKey(n) | Self::TemplateBuiltin(n) | Self::RenderBuiltin(n) | Self::Import(n) => {
                visit.call(n)
            }
            Self::Builtin(n, v) => {
                visit.call(n)?;
                visit.call(v)
            }
            Self::Const(v) | Self::Folded(v) => visit.call(v),
            Self::Raise(v) => visit.call(v),
            Self::Ns(n) => {
                visit.call(&n.code)?;
                visit.call(&n.bound)?;
                n.attrs.as_ref().map_or(Ok(()), |a| visit.call(a))
            }
            Self::Fallback(f) => visit.call(&f.func),
            Self::Custom(c) => c.traverse_own(visit),
            Self::Attr(_, n) => visit.call(n),
            Self::Call { kwargs, .. } | Self::Partial { kwargs, .. } => {
                kwargs.iter().try_for_each(|(k, _)| visit.call(k))
            }
            Self::Interp(s) => s.traverse_own(visit),
            Self::Econtext
            | Self::Rcontext
            | Self::Not(_)
            | Self::Unary(..)
            | Self::Exists(_)
            | Self::Structure(_)
            | Self::Markdown(..)
            | Self::Token(..)
            | Self::Binary(..)
            | Self::Subscript(..)
            | Self::Slice(_)
            | Self::And(_)
            | Self::Or(_)
            | Self::Tuple(_)
            | Self::List(_)
            | Self::Pipe(_)
            | Self::Compare(..)
            | Self::IfExp(..)
            | Self::Dict(_) => Ok(()),
        }
    }

    /// The templates this expression names by a literal path, as `(kind, path)`: `"partial"`
    /// for `render_partial('path', ...)`, `"load"` for `load: path` (one per alternative of a
    /// pipe). A path computed at render time is not listed.
    pub(crate) fn literal_paths(&self, py: Python<'_>, out: &mut Vec<(&'static str, String)>) {
        let mut pending = vec![self];
        while let Some(e) = pending.pop() {
            if let Self::Call { func, args, .. } = e
                && let Some(first) = args.first()
            {
                let kind = match func.as_ref() {
                    Self::Name(n) | Self::Builtin(n, _) | Self::TemplateBuiltin(n)
                        if n.bind(py) == "render_partial" =>
                    {
                        Some("partial")
                    }
                    Self::RenderBuiltin(n) if n.bind(py) == "__loader" => Some("load"),
                    _ => None,
                };
                // Stripped, as the loader and `render_partial` strip a path.
                if let Some(kind) = kind
                    && let Some(path) = first.literal_str(py).map(|p| p.trim().to_owned())
                    && !out.iter().any(|(k, p)| *k == kind && *p == path)
                {
                    out.push((kind, path));
                }
            }
            e.for_each_child(&mut |child| pending.push(child));
        }
    }

    /// The text of a constant string (or of an interpolated string with no expressions).
    fn literal_str(&self, py: Python<'_>) -> Option<String> {
        match self {
            Self::Token(_, _, e) => e.literal_str(py),
            Self::Const(v) => v.bind(py).cast::<PyString>().ok().map(ToString::to_string),
            Self::Interp(s) => {
                let mut text = String::new();
                for part in &s.parts {
                    match part {
                        StrPart::Text(t) => text.push_str(&t.bind(py).to_string()),
                        StrPart::Expr(_) => return None,
                    }
                }
                Some(text)
            }
            _ => None,
        }
    }

    /// Calls `f` on each direct sub-expression (a `string:`'s parts and a custom type's
    /// sub-expressions included).
    fn for_each_child<'a>(&'a self, f: &mut impl FnMut(&'a Expr)) {
        match self {
            Self::Name(_)
            | Self::ScopeKey(_)
            | Self::TemplateBuiltin(_)
            | Self::RenderBuiltin(_)
            | Self::Import(_)
            | Self::Builtin(..)
            | Self::Const(_)
            | Self::Folded(_)
            | Self::Raise(_)
            | Self::Ns(_)
            | Self::Fallback(_)
            | Self::Econtext
            | Self::Rcontext => {}
            Self::Custom(c) => c.subs.iter().for_each(|sub| f(&sub.expr)),
            Self::Attr(e, _)
            | Self::Not(e)
            | Self::Unary(_, e)
            | Self::Exists(e)
            | Self::Structure(e)
            | Self::Markdown(_, e)
            | Self::Token(_, _, e) => f(e),
            Self::Call { func, args, kwargs } => {
                f(func);
                args.iter().for_each(&mut *f);
                for (_, v) in kwargs {
                    f(v);
                }
            }
            Self::Binary(_, a, b) | Self::Subscript(a, b) => {
                f(a);
                f(b);
            }
            Self::Slice(parts) => parts.iter().flatten().for_each(f),
            Self::And(v) | Self::Or(v) | Self::Tuple(v) | Self::List(v) | Self::Pipe(v) => v.iter().for_each(f),
            Self::Compare(left, ops) => {
                f(left);
                for (_, e) in ops {
                    f(e);
                }
            }
            Self::IfExp(a, b, c) => {
                f(a);
                f(b);
                f(c);
            }
            Self::Dict(items) => items.iter().for_each(|(k, v)| {
                f(k);
                f(v);
            }),
            Self::Interp(s) => s.parts.iter().for_each(|part| {
                if let StrPart::Expr(e) = part {
                    f(e);
                }
            }),
            Self::Partial { path, kwargs, call } => {
                f(path);
                for (_, v) in kwargs {
                    f(v);
                }
                f(call);
            }
        }
    }

    /// Drops its sub-expressions without recursing (see [`Site`]'s `Drop`), leaving a leaf.
    pub(crate) fn dismantle(&mut self) {
        let mut pending = Vec::new();
        self.take_children(&mut pending);
        while let Some(mut e) = pending.pop() {
            e.take_children(&mut pending);
        }
    }

    /// Moves each direct sub-expression into `out` (leaving a leaf in its place), so that
    /// dropping this node no longer recurses into them (see [`Site`]'s `Drop`). A custom
    /// type's sub-expressions are taken only from its last owner.
    fn take_children(&mut self, out: &mut Vec<Expr>) {
        let take = |e: &mut Box<Expr>| std::mem::replace(&mut **e, Self::Econtext);
        match self {
            Self::Name(_)
            | Self::ScopeKey(_)
            | Self::TemplateBuiltin(_)
            | Self::RenderBuiltin(_)
            | Self::Import(_)
            | Self::Builtin(..)
            | Self::Const(_)
            | Self::Folded(_)
            | Self::Raise(_)
            | Self::Ns(_)
            | Self::Fallback(_)
            | Self::Econtext
            | Self::Rcontext => {}
            Self::Custom(c) => {
                if let Some(subs) = std::sync::Arc::get_mut(&mut c.subs) {
                    out.extend(subs.iter_mut().map(|sub| std::mem::replace(&mut sub.expr, Self::Econtext)));
                }
            }
            Self::Attr(e, _)
            | Self::Not(e)
            | Self::Unary(_, e)
            | Self::Exists(e)
            | Self::Structure(e)
            | Self::Markdown(_, e)
            | Self::Token(_, _, e) => out.push(take(e)),
            Self::Call { func, args, kwargs } => {
                out.push(take(func));
                out.append(args);
                out.extend(kwargs.drain(..).map(|(_, v)| v));
            }
            Self::Binary(_, a, b) | Self::Subscript(a, b) => {
                out.push(take(a));
                out.push(take(b));
            }
            Self::Slice(parts) => out.extend(parts.iter_mut().filter_map(Option::take)),
            Self::And(v) | Self::Or(v) | Self::Tuple(v) | Self::List(v) | Self::Pipe(v) => out.append(v),
            Self::Compare(left, ops) => {
                out.push(take(left));
                out.extend(ops.drain(..).map(|(_, e)| e));
            }
            Self::IfExp(a, b, c) => {
                out.push(take(a));
                out.push(take(b));
                out.push(take(c));
            }
            Self::Dict(items) => {
                for (k, v) in items.drain(..) {
                    out.push(k);
                    out.push(v);
                }
            }
            Self::Interp(s) => out.extend(s.parts.drain(..).filter_map(|part| match part {
                StrPart::Expr(e) => Some(e),
                StrPart::Text(_) => None,
            })),
            Self::Partial { path, kwargs, call } => {
                out.push(take(path));
                out.extend(kwargs.drain(..).map(|(_, v)| v));
                out.push(take(call));
            }
        }
    }

    /// How deeply evaluating it recurses on the native stack: 1 for a leaf, else one more than
    /// its deepest part (the parts of a sequence are evaluated one after another).
    pub(crate) fn depth(&self) -> u32 {
        fn deepest<'a>(parts: impl IntoIterator<Item = &'a Expr>) -> u32 {
            parts.into_iter().map(Expr::depth).max().unwrap_or(0)
        }
        1 + match self {
            Self::Name(_)
            | Self::ScopeKey(_)
            | Self::TemplateBuiltin(_)
            | Self::RenderBuiltin(_)
            | Self::Import(_)
            | Self::Builtin(..)
            | Self::Const(_)
            | Self::Folded(_)
            | Self::Raise(_)
            | Self::Ns(_)
            | Self::Fallback(_)
            | Self::Econtext
            | Self::Rcontext => 0,
            Self::Custom(c) => deepest(c.subs.iter().map(|sub| &sub.expr)),
            Self::Attr(e, _)
            | Self::Not(e)
            | Self::Unary(_, e)
            | Self::Exists(e)
            | Self::Structure(e)
            | Self::Markdown(_, e)
            | Self::Token(_, _, e) => e.depth(),
            Self::Call { func, args, kwargs } => {
                deepest(std::iter::once(&**func).chain(args).chain(kwargs.iter().map(|(_, v)| v)))
            }
            Self::Binary(_, a, b) | Self::Subscript(a, b) => a.depth().max(b.depth()),
            Self::Slice(parts) => deepest(parts.iter().flatten()),
            Self::And(v) | Self::Or(v) | Self::Tuple(v) | Self::List(v) | Self::Pipe(v) => deepest(v),
            Self::Compare(left, ops) => deepest(std::iter::once(&**left).chain(ops.iter().map(|(_, e)| e))),
            Self::IfExp(a, b, c) => a.depth().max(b.depth()).max(c.depth()),
            Self::Dict(items) => deepest(items.iter().flat_map(|(k, v)| [k, v])),
            Self::Interp(s) => deepest(s.parts.iter().filter_map(|part| match part {
                StrPart::Expr(e) => Some(e),
                StrPart::Text(_) => None,
            })),
            Self::Partial { path, kwargs, call } => {
                deepest(std::iter::once(&**path).chain(kwargs.iter().map(|(_, v)| v)).chain(std::iter::once(&**call)))
            }
        }
    }

    /// Whether any part runs as Python code (the fallback or a custom type).
    pub(crate) fn uses_fallback(&self) -> bool {
        match self {
            Self::Fallback(_) | Self::Custom(_) | Self::Ns(_) => true,
            Self::Name(_)
            | Self::Builtin(..)
            | Self::TemplateBuiltin(_)
            | Self::RenderBuiltin(_)
            | Self::Const(_)
            | Self::Folded(_)
            | Self::Econtext
            | Self::Rcontext
            | Self::ScopeKey(_)
            | Self::Import(_)
            | Self::Raise(_) => false,
            Self::Attr(e, _)
            | Self::Not(e)
            | Self::Unary(_, e)
            | Self::Exists(e)
            | Self::Structure(e)
            | Self::Markdown(_, e)
            | Self::Token(_, _, e) => e.uses_fallback(),
            Self::Call { func, args, kwargs } => {
                func.uses_fallback()
                    || args.iter().any(Self::uses_fallback)
                    || kwargs.iter().any(|(_, v)| v.uses_fallback())
            }
            Self::Binary(_, a, b) | Self::Subscript(a, b) => a.uses_fallback() || b.uses_fallback(),
            Self::Slice(parts) => parts.iter().flatten().any(Self::uses_fallback),
            Self::And(v) | Self::Or(v) | Self::Tuple(v) | Self::List(v) | Self::Pipe(v) => {
                v.iter().any(Self::uses_fallback)
            }
            Self::Compare(left, ops) => left.uses_fallback() || ops.iter().any(|(_, e)| e.uses_fallback()),
            Self::IfExp(a, b, c) => a.uses_fallback() || b.uses_fallback() || c.uses_fallback(),
            Self::Dict(items) => items.iter().any(|(k, v)| k.uses_fallback() || v.uses_fallback()),
            Self::Interp(s) => s.parts.iter().any(|p| matches!(p, StrPart::Expr(e) if e.uses_fallback())),
            Self::Partial { path, kwargs, call } => {
                path.uses_fallback() || kwargs.iter().any(|(_, v)| v.uses_fallback()) || call.uses_fallback()
            }
        }
    }

    /// The scope names this expression reads and writes (D9).
    pub(crate) fn free_vars(&self) -> FreeVars {
        let mut free = Free::default();
        self.collect(&mut free);
        free.finish()
    }

    fn collect(&self, f: &mut Free) {
        let py_name = |n: &Py<PyString>| Python::attach(|py| n.bind(py).to_string());
        match self {
            Self::Name(n) | Self::Builtin(n, _) | Self::TemplateBuiltin(n) | Self::ScopeKey(n) => {
                f.reads.insert(py_name(n));
            }
            Self::RenderBuiltin(_) | Self::Const(_) | Self::Folded(_) | Self::Import(_) | Self::Raise(_) => {}
            Self::Econtext | Self::Rcontext | Self::Custom(_) | Self::Ns(_) => f.dynamic = true,
            Self::Fallback(fb) => match &fb.free {
                FreeVars::Dynamic => f.dynamic = true,
                FreeVars::Known { reads, writes } => {
                    f.reads.extend(reads.iter().map(ToString::to_string));
                    f.writes.extend(writes.iter().map(ToString::to_string));
                }
            },
            Self::Attr(e, _)
            | Self::Not(e)
            | Self::Unary(_, e)
            | Self::Exists(e)
            | Self::Structure(e)
            | Self::Markdown(_, e)
            | Self::Token(_, _, e) => e.collect(f),
            Self::Call { func, args, kwargs } => {
                func.collect(f);
                for a in args {
                    a.collect(f);
                }
                for (_, v) in kwargs {
                    v.collect(f);
                }
            }
            Self::Binary(_, a, b) | Self::Subscript(a, b) => {
                a.collect(f);
                b.collect(f);
            }
            Self::Slice(parts) => parts.iter().flatten().for_each(|e| e.collect(f)),
            Self::And(v) | Self::Or(v) | Self::Tuple(v) | Self::List(v) | Self::Pipe(v) => {
                for e in v {
                    e.collect(f);
                }
            }
            Self::Compare(left, ops) => {
                left.collect(f);
                for (_, e) in ops {
                    e.collect(f);
                }
            }
            Self::IfExp(a, b, c) => {
                a.collect(f);
                b.collect(f);
                c.collect(f);
            }
            Self::Dict(items) => items.iter().for_each(|(k, v)| {
                k.collect(f);
                v.collect(f);
            }),
            Self::Interp(s) => {
                let mut any = false;
                for part in &s.parts {
                    if let StrPart::Expr(e) = part {
                        e.collect(f);
                        any = true;
                    }
                }
                if any {
                    // Converting a sub-expression's value reads the template's helpers.
                    f.reads.extend(["__decode", "__translate", "target_language"].map(String::from));
                }
            }
            Self::Partial { path, kwargs, call } => {
                path.collect(f);
                for (_, v) in kwargs {
                    v.collect(f);
                }
                call.collect(f);
            }
        }
    }
}

impl StrInterp {
    /// Its own references: the default and the text parts (the expression parts are visited
    /// as sub-expressions, see [`Expr::traverse`]).
    fn traverse_own(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Some(d) = &self.conv.default {
            visit.call(d)?;
        }
        self.parts.iter().try_for_each(|p| match p {
            StrPart::Text(t) => visit.call(t),
            StrPart::Expr(_) => Ok(()),
        })
    }
}

#[derive(Default)]
struct Free {
    reads: BTreeSet<String>,
    writes: BTreeSet<String>,
    dynamic: bool,
}

impl Free {
    fn finish(self) -> FreeVars {
        if self.dynamic {
            return FreeVars::Dynamic;
        }
        FreeVars::Known {
            reads: self.reads.into_iter().map(String::into_boxed_str).collect(),
            writes: self.writes.into_iter().map(String::into_boxed_str).collect(),
        }
    }
}

/// The model of a render whose scope was not given the render defaults (see
/// `Program::full_scope`), to complete its `econtext` for an error message
/// (`crate::program::completed_econtext`).
pub(crate) struct Model<'py> {
    /// How many keys the scope started with.
    pub(crate) initial: usize,
    /// What a native partial's model gets as `render_partial` (`crate::partials`).
    pub(crate) added: Option<Bound<'py, PyAny>>,
}

/// Render-wide state shared by every frame.
#[allow(clippy::struct_excessive_bools)] // the render's independent flags
pub(crate) struct RenderCtx<'py> {
    pub(crate) marker: Bound<'py, PyAny>,
    /// Native partial frames: their units (builtins, defaults, `rcontext`) and the render's
    /// resolutions.
    pub(crate) partials: crate::partials::Partials<'py>,
    /// The template's default `__translate`, `__decode`, ... for scopes that lack them.
    pub(crate) defaults: Option<Bound<'py, PyDict>>,
    /// The render's scope was not given the defaults: its model.
    pub(crate) model: Option<Model<'py>>,
    /// The template builtins' values (`template`, `macros`, `nothing`, `__loader`, ...).
    pub(crate) builtins: Bound<'py, PyDict>,
    /// `rcontext`, created on first use.
    pub(crate) rcontext: OnceCell<Bound<'py, PyDict>>,
    /// The last nested error token set (see [`Expr::Token`]): the site it belongs to (its
    /// `ExprId` plus one) and the token. Read only on the error path, for the site the VM
    /// reports (`chameleon_core::ErrorSite`).
    pub(crate) nested: Cell<(u32, u32)>,
    /// Each frame's namespace for code blocks, by frame serial, created on first use (see
    /// [`NsCode`]). Only those of frames on the stack: serials grow up the stack, so when a
    /// frame becomes active those above it have returned and their namespaces are dropped
    /// (`PyRuntime::activate`). (Kept for the whole render, a macro with a code block called
    /// in a long `tal:repeat` made each lookup a search of one namespace per call so far.)
    pub(crate) namespaces: RefCell<Vec<(u64, Bound<'py, PyDict>)>>,
    /// A scope object of this render was handed to user code (`econtext` as a value, a code
    /// block, a custom expression type, a dynamic fallback, a call from outside): from then
    /// on no function shares its caller's scope (`chameleon_core::Macros::may_share_scope`).
    pub(crate) scope_exposed: Cell<bool>,
    /// The last translation function `convert` checked for being `simple_translate` in
    /// disguise (its address, and the answer); the defaults keep it alive for the render.
    pub(crate) simple_wrapper: Cell<(usize, bool)>,
    /// An asynchronous render (`render_async`, D9): an expression whose final value is
    /// awaitable suspends the render until the value is awaited.
    pub(crate) awaits: bool,
    /// Native partials called with an awaitable argument render concurrently (opt-in, see
    /// `crate::deferred`).
    pub(crate) concurrent: bool,
    /// The render is a native partial's, started for a concurrent placeholder: itself a task
    /// of the page's render, it starts none (a `@concurrent` call in it is awaited in place,
    /// as in any partial, and the page's task limit holds).
    pub(crate) fanned_out: bool,
    /// The partial just returned as `Step::Call` is to render concurrently.
    pub(crate) defer_next: Cell<bool>,
    /// Tasks started for placeholders, in document order, and the placeholders' nonce.
    pub(crate) deferred: RefCell<Vec<crate::deferred::Deferred>>,
    /// Drawn at the first placeholder (`0`: none yet), see [`RenderCtx::nonce`].
    pub(crate) nonce: Cell<u128>,
    /// An asynchronous render's answers to "is this type awaitable".
    pub(crate) await_types: crate::awaitable::AwaitTypes<'py>,
    /// The request of a render for a web framework (`render_view`): every native partial frame
    /// of the render gets it as its variable `req`, besides its arguments, and a partial called
    /// with `req=` is refused.
    pub(crate) req: Option<Bound<'py, PyAny>>,
    /// A synchronous render that raises `TypeError` where an expression's final value is
    /// awaitable (the values an asynchronous render would await), instead of writing it.
    pub(crate) refuse_awaitables: bool,
}

/// What expressions see of the active frame: its template's builtins (a macro's are those
/// of the template it belongs to), its serial, and its i18n settings (Chameleon's
/// `__i18n_domain`, `__i18n_context` and `target_language` locals).
pub(crate) struct FrameCx<'py> {
    /// A macro of another template: that template's builtins (`None`: the unit's).
    pub(crate) builtins: Option<Bound<'py, PyDict>>,
    /// The native partial whose render the frame belongs to: its serial (`0`: the render's
    /// own) and its template.
    pub(crate) unit: u64,
    pub(crate) target: Option<std::rc::Rc<crate::partials::Target<'py>>>,
    /// The object `default` evaluates to: the render's template's, or the unit's (kept here,
    /// set when the unit changes: every converted value compares with it).
    pub(crate) marker: Bound<'py, PyAny>,
    pub(crate) serial: u64,
    pub(crate) domain: Option<Bound<'py, PyString>>,
    pub(crate) context: Option<Bound<'py, PyString>>,
    pub(crate) target_language: Bound<'py, PyAny>,
    /// A slot body's: the i18n settings its conversion helpers use, when they are not the
    /// frame's own (`Translate::i18n_changed`).
    pub(crate) helpers: Option<Box<Helpers<'py>>>,
}

/// The i18n settings Chameleon's conversion helpers (`__convert`, `__quote`) see in a slot
/// body: those of the render function they are closures of.
#[derive(Clone)]
pub(crate) struct Helpers<'py> {
    pub(crate) domain: Option<Bound<'py, PyString>>,
    pub(crate) context: Option<Bound<'py, PyString>>,
    pub(crate) target_language: Bound<'py, PyAny>,
}

/// [`Helpers`] kept beyond the render step (a deferred value's site, a custom expression's
/// sub-expressions).
pub(crate) struct HelpersPy {
    domain: Option<Py<PyString>>,
    context: Option<Py<PyString>>,
    target_language: Py<PyAny>,
}

impl Helpers<'_> {
    pub(crate) fn unbind(&self) -> HelpersPy {
        HelpersPy {
            domain: self.domain.clone().map(Bound::unbind),
            context: self.context.clone().map(Bound::unbind),
            target_language: self.target_language.clone().unbind(),
        }
    }
}

impl HelpersPy {
    pub(crate) fn bind<'py>(&self, py: Python<'py>) -> Helpers<'py> {
        Helpers {
            domain: self.domain.as_ref().map(|d| d.bind(py).clone()),
            context: self.context.as_ref().map(|c| c.bind(py).clone()),
            target_language: self.target_language.bind(py).clone(),
        }
    }

    pub(crate) fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Some(d) = &self.domain {
            visit.call(d)?;
        }
        if let Some(c) = &self.context {
            visit.call(c)?;
        }
        visit.call(&self.target_language)
    }
}

impl<'py> FrameCx<'py> {
    /// A frame with no i18n domain or context.
    pub(crate) fn new(
        builtins: Option<Bound<'py, PyDict>>,
        serial: u64,
        target_language: Bound<'py, PyAny>,
        marker: Bound<'py, PyAny>,
    ) -> Self {
        Self {
            builtins,
            unit: 0,
            target: None,
            marker,
            serial,
            domain: None,
            context: None,
            target_language,
            helpers: None,
        }
    }
}

impl<'py> RenderCtx<'py> {
    pub(crate) fn new(
        marker: Bound<'py, PyAny>,
        defaults: Option<Bound<'py, PyDict>>,
        builtins: Bound<'py, PyDict>,
    ) -> Self {
        Self {
            marker,
            partials: crate::partials::Partials::default(),
            defaults,
            model: None,
            builtins,
            rcontext: OnceCell::new(),
            nested: Cell::new((0, 0)),
            namespaces: RefCell::new(Vec::new()),
            scope_exposed: Cell::new(false),
            simple_wrapper: Cell::new((0, false)),
            awaits: false,
            concurrent: false,
            fanned_out: false,
            defer_next: Cell::new(false),
            deferred: RefCell::new(Vec::new()),
            nonce: Cell::new(0),
            await_types: RefCell::new(Vec::new()),
            req: None,
            refuse_awaitables: false,
        }
    }

    pub(crate) fn rcontext(&self, py: Python<'py>) -> &Bound<'py, PyDict> {
        self.rcontext.get_or_init(|| PyDict::new(py))
    }

    /// The render-wide state without the GIL lifetime, for a render that suspends (see
    /// [`SavedRender`]).
    pub(crate) fn save(self) -> SavedRender {
        SavedRender {
            marker: self.marker.unbind(),
            partials: self.partials.save(),
            defaults: self.defaults.map(Bound::unbind),
            model: self.model.map(|m| (m.initial, m.added.map(Bound::unbind))),
            builtins: self.builtins.unbind(),
            rcontext: self.rcontext.into_inner().map(Bound::unbind),
            nested: self.nested.get(),
            namespaces: self.namespaces.into_inner().into_iter().map(|(k, ns)| (k, ns.unbind())).collect(),
            scope_exposed: self.scope_exposed.get(),
            simple_wrapper: self.simple_wrapper.get(),
            awaits: self.awaits,
            concurrent: self.concurrent,
            fanned_out: self.fanned_out,
            deferred: self.deferred.into_inner(),
            nonce: self.nonce.get(),
            req: self.req.map(Bound::unbind),
        }
    }

    /// The render's placeholder nonce, drawn when its first placeholder is written: most
    /// renders write none and never ask the operating system for it.
    pub(crate) fn nonce(&self) -> u128 {
        let mut nonce = self.nonce.get();
        if nonce == 0 {
            nonce = crate::deferred::nonce();
            self.nonce.set(nonce);
        }
        nonce
    }

    /// The state [`RenderCtx::save`] kept, bound again.
    pub(crate) fn restore(saved: SavedRender, py: Python<'py>) -> Self {
        Self {
            marker: saved.marker.into_bound(py),
            partials: crate::partials::Partials::restore(saved.partials, py),
            defaults: saved.defaults.map(|d| d.into_bound(py)),
            model: saved.model.map(|(initial, added)| Model { initial, added: added.map(|a| a.into_bound(py)) }),
            builtins: saved.builtins.into_bound(py),
            rcontext: saved.rcontext.map(|r| r.into_bound(py)).map_or_else(OnceCell::new, OnceCell::from),
            nested: Cell::new(saved.nested),
            namespaces: RefCell::new(saved.namespaces.into_iter().map(|(k, ns)| (k, ns.into_bound(py))).collect()),
            scope_exposed: Cell::new(saved.scope_exposed),
            simple_wrapper: Cell::new(saved.simple_wrapper),
            awaits: saved.awaits,
            concurrent: saved.concurrent,
            fanned_out: saved.fanned_out,
            defer_next: Cell::new(false),
            deferred: RefCell::new(saved.deferred),
            nonce: Cell::new(saved.nonce),
            await_types: RefCell::new(Vec::new()),
            req: saved.req.map(|r| r.into_bound(py)),
            refuse_awaitables: false,
        }
    }
}

/// [`RenderCtx`] without the GIL lifetime: what a suspended render keeps between the calls that
/// drive it (each has its own `Python` token). Converting is a move of references, done once
/// per suspension.
#[allow(clippy::struct_excessive_bools)] // the render's independent flags, as `RenderCtx` has them
pub(crate) struct SavedRender {
    marker: Py<PyAny>,
    partials: crate::partials::SavedPartials,
    defaults: Option<Py<PyDict>>,
    model: Option<(usize, Option<Py<PyAny>>)>,
    builtins: Py<PyDict>,
    rcontext: Option<Py<PyDict>>,
    nested: (u32, u32),
    namespaces: Vec<(u64, Py<PyDict>)>,
    scope_exposed: bool,
    simple_wrapper: (usize, bool),
    awaits: bool,
    concurrent: bool,
    fanned_out: bool,
    pub(crate) deferred: Vec<crate::deferred::Deferred>,
    nonce: u128,
    req: Option<Py<PyAny>>,
}

impl SavedRender {
    /// The placeholders' nonce.
    pub(crate) fn nonce(&self) -> u128 {
        self.nonce
    }

    /// Sets the render's request (see [`RenderCtx::req`]).
    pub(crate) fn set_req(&mut self, req: Option<Py<PyAny>>) {
        self.req = req;
    }

    /// Visits every Python object held (a suspended render's `__traverse__`).
    pub(crate) fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.marker)?;
        self.partials.traverse(visit)?;
        if let Some(d) = &self.defaults {
            visit.call(d)?;
        }
        if let Some((_, Some(added))) = &self.model {
            visit.call(added)?;
        }
        visit.call(&self.builtins)?;
        if let Some(r) = &self.rcontext {
            visit.call(r)?;
        }
        if let Some(r) = &self.req {
            visit.call(r)?;
        }
        for (_, ns) in &self.namespaces {
            visit.call(ns)?;
        }
        for d in &self.deferred {
            d.traverse(visit)?;
        }
        Ok(())
    }
}

/// Evaluation context: the active frame's scope and state, plus render-wide state.
pub(crate) struct Cx<'a, 'py> {
    pub(crate) scope: &'a Bound<'py, Scope>,
    pub(crate) render: &'a RenderCtx<'py>,
    pub(crate) frame: &'a FrameCx<'py>,
}

impl<'py> Cx<'_, 'py> {
    /// A scope entry, falling back to the template defaults (for `__translate` and friends).
    pub(crate) fn scope_or_default(&self, key: &Bound<'py, PyString>) -> PyResult<Option<Bound<'py, PyAny>>> {
        if let Some(v) = Scope::lookup(self.scope, key.as_any())? {
            return Ok(Some(v));
        }
        match self.defaults() {
            Some(defaults) => defaults.get_item(key),
            None => Ok(None),
        }
    }

    /// The render defaults of the active frame's render (a native partial's own).
    pub(crate) fn defaults(&self) -> Option<&Bound<'py, PyDict>> {
        match &self.frame.target {
            Some(target) => Some(&target.defaults),
            None => self.render.defaults.as_ref(),
        }
    }

    /// The object `default` evaluates to: the render's template's (a native partial's own).
    pub(crate) fn marker(&self) -> &Bound<'py, PyAny> {
        &self.frame.marker
    }

    /// The active frame's template builtins.
    pub(crate) fn builtins(&self) -> &Bound<'py, PyDict> {
        match (&self.frame.builtins, &self.frame.target) {
            (Some(builtins), _) => builtins,
            (None, Some(target)) => &target.builtins,
            (None, None) => &self.render.builtins,
        }
    }

    /// `rcontext` of the active frame's render (a native partial has its own).
    pub(crate) fn rcontext(&self) -> Bound<'py, PyDict> {
        if self.frame.unit == 0 {
            self.render.rcontext(self.scope.py()).clone()
        } else {
            self.render.partials.rcontext(self.scope.py())
        }
    }

    /// `rcontext` if it was created.
    pub(crate) fn rcontext_made(&self) -> Option<Bound<'py, PyDict>> {
        if self.frame.unit == 0 { self.render.rcontext.get().cloned() } else { self.render.partials.rcontext_made() }
    }

    fn builtin(&self, name: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
        self.builtins().get_item(name)?.ok_or_else(|| PyNameError::new_err(name.clone().unbind()))
    }

    /// `getname('target_language')` (what Chameleon's rewritten expression code reads, as
    /// opposed to the render function's `target_language` local).
    pub(crate) fn scope_target_language(&self) -> PyResult<Bound<'py, PyAny>> {
        let py = self.scope.py();
        let key = intern!(py, "target_language");
        self.scope_or_default(key)?.ok_or_else(|| PyNameError::new_err((key.clone().unbind(),)))
    }
}

/// Evaluates an expression whose value is emitted: may return a native frame call.
pub(crate) fn eval_emitted(e: &Expr, cx: &Cx<'_, '_>) -> PyResult<Step<Py<PyAny>>> {
    if let Expr::Partial { path, kwargs, call } = e {
        return crate::partials::partial_step(e, path, kwargs, call, cx);
    }
    Ok(Step::Ready(eval(e, cx)?.unbind()))
}

/// The exceptions a TALES pipe falls through on (`TalesExpr.exceptions`).
fn pipe_catches(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyNameError>(py)
        || e.is_instance_of::<PyLookupError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyValueError>(py)
}

/// The exceptions `exists:` turns into `0` (`ExistsExpr.exceptions`; not `ValueError`).
fn exists_catches(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyLookupError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyNameError>(py)
}

static MARKUP: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static RESOLVE_DOTTED: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EXPRESSION_ERROR: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

static THEN: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// In an asynchronous render, a `structure:` or `markdown:` value that is awaitable: a
/// coroutine that awaits it and then converts the result. As the expression's final value the
/// render awaits it (D9), where wrapping the awaitable itself would write its `repr` and never
/// run it. `None` otherwise (a synchronous render converts what it gets, as Chameleon does).
fn convert_later<'py>(
    cx: &Cx<'_, 'py>,
    value: &Bound<'py, PyAny>,
    convert: impl FnOnce() -> PyResult<Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    if !cx.render.awaits || !crate::awaitable::is_awaitable_with(value, Some(&cx.render.await_types))? {
        return Ok(None);
    }
    let then = utils_attr(value.py(), &THEN, "chameleon_rs._async", "_then")?;
    Ok(Some(then.call1((value, convert()?))?))
}

fn utils_attr<'py>(
    py: Python<'py>,
    cell: &'static PyOnceLock<Py<PyAny>>,
    module: &str,
    name: &str,
) -> PyResult<Bound<'py, PyAny>> {
    Ok(cell.get_or_try_init(py, || Ok::<_, PyErr>(py.import(module)?.getattr(name)?.unbind()))?.bind(py).clone())
}

/// Evaluates an expression. The kinds the census ranks first (names, attributes, constants,
/// calls with up to two positional arguments, `not`, subscripts) are handled here; the rest
/// go through [`eval_more`], so this function's stack frame and prologue, which every
/// recursive call pays, stay small (912 bytes when every kind was inline).
pub(crate) fn eval<'py>(e: &Expr, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.scope.py();
    match e {
        Expr::Name(name) => {
            let name = name.bind(py);
            Scope::lookup(cx.scope, name.as_any())?.ok_or_else(|| PyNameError::new_err(name.clone().unbind()))
        }
        Expr::Builtin(name, builtin) => {
            Ok(Scope::lookup(cx.scope, name.bind(py).as_any())?.unwrap_or_else(|| builtin.bind(py).clone()))
        }
        Expr::Const(v) | Expr::Folded(v) => Ok(v.bind(py).clone()),
        Expr::Attr(obj, name) => lookup_attr(&eval(obj, cx)?, name.bind(py)),
        // `obj.name()` / `obj.name(constant, ...)`: a method call without a bound method.
        Expr::Call { func, args, kwargs }
            if kwargs.is_empty()
                && args.len() <= 2
                && matches!(**func, Expr::Attr(..))
                && args.iter().all(is_const) =>
        {
            let Expr::Attr(obj, name) = &**func else { return eval_more(e, cx) };
            call_method(&eval(obj, cx)?, name.bind(py), args)
        }
        // Fixed arities go through vectorcall without building a tuple first.
        Expr::Call { func, args, kwargs } if kwargs.is_empty() && args.len() <= 2 => {
            let mut held = None;
            let func = callee(func, cx, &mut held)?;
            match args.as_slice() {
                [] => func.call0(),
                [a] => func.call1((eval(a, cx)?,)),
                [a, b, ..] => {
                    let a = eval(a, cx)?;
                    func.call1((a, eval(b, cx)?))
                }
            }
        }
        Expr::Not(v) => Ok(PyBool::new(py, !eval(v, cx)?.is_truthy()?).to_owned().into_any()),
        Expr::Subscript(obj, key) => {
            let obj = eval(obj, cx)?;
            obj.get_item(eval(key, cx)?)
        }
        // `[]` is common (`' '.join(classes or [])`): no intermediate vector.
        Expr::List(items) if items.is_empty() => Ok(PyList::empty(py).into_any()),
        Expr::Econtext => {
            cx.render.scope_exposed.set(true);
            Ok(cx.scope.clone().into_any())
        }
        Expr::Partial { call, .. } => eval(call, cx),
        Expr::Fallback(f) => {
            // The rewritten code only reads names through `econtext` unless it uses it as a
            // value (then its free variables are unknown).
            if matches!(f.free, FreeVars::Dynamic) {
                cx.render.scope_exposed.set(true);
            }
            f.func.bind(py).call1((cx.scope, cx.rcontext(), cx.marker(), cx.builtins()))
        }
        _ => eval_more(e, cx),
    }
}

/// A call's function. A builtin the scope does not override is called through the program's
/// own reference: builtin functions such as `len` are not immortal, and on free-threaded Python
/// a new reference to one is an atomic operation every rendering thread contends on (CPython's
/// `LOAD_GLOBAL` takes none either).
fn callee<'a, 'py>(
    func: &'a Expr,
    cx: &Cx<'_, 'py>,
    held: &'a mut Option<Bound<'py, PyAny>>,
) -> PyResult<&'a Bound<'py, PyAny>> {
    let py = cx.scope.py();
    if let Expr::Builtin(name, builtin) = func {
        return Ok(match Scope::lookup(cx.scope, name.bind(py).as_any())? {
            Some(value) => held.insert(value),
            None => builtin.bind(py),
        });
    }
    Ok(held.insert(eval(func, cx)?))
}

/// The other common kinds (comparisons, boolean and conditional expressions, arithmetic,
/// displays, pipes, general calls, names that are not plain scope lookups).
#[inline(never)]
#[allow(clippy::too_many_lines)] // one arm per node type
fn eval_more<'py>(e: &Expr, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.scope.py();
    match e {
        Expr::TemplateBuiltin(name) => {
            let name = name.bind(py);
            match Scope::lookup(cx.scope, name.as_any())? {
                Some(v) => Ok(v),
                None => cx.builtin(name),
            }
        }
        Expr::RenderBuiltin(name) => cx.builtin(name.bind(py)),
        Expr::Rcontext => Ok(cx.rcontext().clone().into_any()),
        Expr::ScopeKey(key) => {
            let key = key.bind(py);
            cx.scope_or_default(key)?.ok_or_else(|| PyKeyError::new_err((key.clone().unbind(),)))
        }
        Expr::Call { func, args, kwargs } => {
            let mut held = None;
            let func = callee(func, cx, &mut held)?;
            let args = PyTuple::new(py, eval_all(args, cx)?)?;
            if kwargs.is_empty() {
                return func.call1(args);
            }
            let kw = PyDict::new(py);
            for (k, v) in kwargs {
                kw.set_item(k.bind(py), eval(v, cx)?)?;
            }
            func.call(args, Some(&kw))
        }
        Expr::Unary(op, v) => {
            let v = eval(v, cx)?;
            match op {
                UnaryOp::Neg => v.neg(),
                UnaryOp::Pos => v.pos(),
                UnaryOp::Invert => v.bitnot(),
            }
        }
        Expr::Binary(op, a, b) => {
            let a = eval(a, cx)?;
            let b = eval(b, cx)?;
            match op {
                BinaryOp::Add => a.add(b),
                BinaryOp::Sub => a.sub(b),
                BinaryOp::Mul => a.mul(b),
                BinaryOp::MatMul => a.matmul(b),
                BinaryOp::Div => a.div(b),
                BinaryOp::FloorDiv => a.floor_div(b),
                BinaryOp::Mod => a.rem(b),
                BinaryOp::Pow => a.pow(b, py.None()),
                BinaryOp::LShift => a.lshift(b),
                BinaryOp::RShift => a.rshift(b),
                BinaryOp::BitOr => a.bitor(b),
                BinaryOp::BitXor => a.bitxor(b),
                BinaryOp::BitAnd => a.bitand(b),
            }
        }
        // The last operand is the result as it is, never tested: `fallback or report` with a
        // `report` whose `__bool__` raises (or is slow) is `report`.
        Expr::And(values) => {
            let (last, rest) = values.split_last().ok_or_else(|| PyValueError::new_err("empty BoolOp"))?;
            for v in rest {
                let value = eval(v, cx)?;
                if !value.is_truthy()? {
                    return Ok(value);
                }
            }
            eval(last, cx)
        }
        Expr::Or(values) => {
            let (last, rest) = values.split_last().ok_or_else(|| PyValueError::new_err("empty BoolOp"))?;
            for v in rest {
                let value = eval(v, cx)?;
                if value.is_truthy()? {
                    return Ok(value);
                }
            }
            eval(last, cx)
        }
        Expr::Compare(left, ops) => Ok(compare_chain(left, ops, cx)?.0),
        Expr::IfExp(test, body, orelse) => {
            if truth(test, cx)? {
                eval(body, cx)
            } else {
                eval(orelse, cx)
            }
        }
        Expr::Tuple(items) => Ok(PyTuple::new(py, eval_all(items, cx)?)?.into_any()),
        Expr::Dict(items) => {
            // CPython evaluates the keys and values of a small display before it builds the
            // dict from them: in `{[]: 1, 'c': missing}` the `NameError` comes before the
            // unhashable key's `TypeError`. A larger one adds each pair as it is evaluated,
            // `DICT_CHUNK` at a time, and what is left over is a display of its own.
            // Each chunk after the first is a dict of its own, merged once it is complete:
            // a key that collides with an earlier chunk's is compared only then.
            let d = PyDict::new(py);
            let mut pairs = Vec::new();
            for (i, chunk) in items.chunks(DICT_CHUNK).enumerate() {
                let part = if i == 0 { d.clone() } else { PyDict::new(py) };
                if chunk.len() > DICT_SMALL {
                    for (k, v) in chunk {
                        let k = eval(k, cx)?;
                        part.set_item(k, eval(v, cx)?)?;
                    }
                } else {
                    for (k, v) in chunk {
                        let k = eval(k, cx)?;
                        pairs.push((k, eval(v, cx)?));
                    }
                    for (k, v) in pairs.drain(..) {
                        part.set_item(k, v)?;
                    }
                }
                if i > 0 {
                    d.update(part.as_mapping())?;
                }
            }
            Ok(d.into_any())
        }
        Expr::Pipe(alternatives) => {
            let (last, rest) = alternatives.split_last().ok_or_else(|| PyValueError::new_err("empty pipe"))?;
            for alt in rest {
                match eval(alt, cx) {
                    Ok(v) => return Ok(v),
                    Err(err) if pipe_catches(py, &err) => {}
                    Err(err) => return Err(err),
                }
            }
            eval(last, cx)
        }
        Expr::List(items) => Ok(PyList::new(py, eval_all(items, cx)?)?.into_any()),
        Expr::Token(site, token, inner) => {
            cx.render.nested.set((*site, *token));
            eval(inner, cx)
        }
        Expr::Slice(_)
        | Expr::Exists(_)
        | Expr::Structure(_)
        | Expr::Markdown(..)
        | Expr::Import(_)
        | Expr::Interp(_)
        | Expr::Custom(_)
        | Expr::Raise(_)
        | Expr::Ns(_) => eval_rare(e, cx),
        _ => eval(e, cx),
    }
}

/// The TALES types and rare node kinds, out of line, so `eval`'s stack frame and prologue
/// (paid by every recursive call on the hot path) stay what the census types need.
#[cold]
#[inline(never)]
fn eval_rare<'py>(e: &Expr, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.scope.py();
    match e {
        Expr::Slice(parts) => {
            let mut values = [py.None().into_bound(py), py.None().into_bound(py), py.None().into_bound(py)];
            for (value, part) in values.iter_mut().zip(parts.iter()) {
                if let Some(e) = part {
                    *value = eval(e, cx)?;
                }
            }
            let [lower, upper, step] = values;
            py.get_type::<PySlice>().call1((lower, upper, step))
        }
        Expr::Exists(inner) => {
            let found = match eval(inner, cx) {
                Ok(_) => 1,
                Err(err) if exists_catches(py, &err) => 0,
                Err(err) => return Err(err),
            };
            Ok(PyInt::new(py, found).into_any())
        }
        Expr::Structure(inner) => {
            let value = eval(inner, cx)?;
            let markup = utils_attr(py, &MARKUP, "chameleon_rs.utils", "Markup")?;
            if let Some(later) = convert_later(cx, &value, || Ok(markup.clone()))? {
                return Ok(later);
            }
            markup.call1((value,))
        }
        Expr::Markdown(profile, inner) => {
            let value = eval(inner, cx)?;
            if let Some(later) = convert_later(cx, &value, || profile.bind(py).getattr(intern!(py, "convert")))? {
                return Ok(later);
            }
            crate::markdown::to_markup(profile.get(), &value, Some(cx.marker()))
        }
        Expr::Import(name) => utils_attr(py, &RESOLVE_DOTTED, "chameleon_rs.utils", "resolve_dotted")?.call1((name,)),
        Expr::Interp(s) => eval_interp(s, cx),
        Expr::Custom(c) => {
            cx.render.scope_exposed.set(true);
            c.eval(cx)
        }
        Expr::Raise(args) => {
            let exc = utils_attr(py, &EXPRESSION_ERROR, "chameleon_rs.exc", "ExpressionError")?.call1(args.bind(py))?;
            Err(PyErr::from_value(exc))
        }
        Expr::Ns(code) => eval_ns(code, cx),
        _ => eval(e, cx),
    }
}

static NAMESPACE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EXEC: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EVAL: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// Runs code in the render's namespace for its program, after binding what Chameleon's render
/// function has in scope: `econtext`, `rcontext`, the default marker, the template builtins
/// and the `attrs` alias.
fn eval_ns<'py>(code: &NsCode, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    cx.render.scope_exposed.set(true);
    let py = cx.scope.py();
    let key = cx.frame.serial;
    let existing = cx.render.namespaces.borrow().iter().rev().find(|(k, _)| *k == key).map(|(_, ns)| ns.clone());
    let ns = if let Some(ns) = existing {
        ns
    } else {
        let defaults = PyDict::new(py);
        for key in [intern!(py, "__translate"), intern!(py, "__decode"), intern!(py, "__on_error_handler")] {
            if let Some(v) = cx.scope_or_default(key)? {
                defaults.set_item(key, v)?;
            }
        }
        let lookup = wrap_pyfunction!(py_lookup_attr, py)?;
        let ns = utils_attr(py, &NAMESPACE, "chameleon_rs._rewrite", "namespace")?.call1((lookup, defaults))?;
        let ns = ns.cast_into::<PyDict>()?;
        // The template builtins are globals of Chameleon's generated module: a name a code
        // block made a plain one (`def f(template)`) reads them there afterwards.
        for (name, value) in cx.builtins().iter() {
            if !ns.contains(&name)? {
                ns.set_item(name, value)?;
            }
        }
        cx.render.namespaces.borrow_mut().push((key, ns.clone()));
        ns
    };
    ns.set_item(intern!(py, "econtext"), cx.scope)?;
    // Again under a name of ours, for a block that binds `econtext` (`_rewrite.ECONTEXT`).
    ns.set_item(intern!(py, "__rs_econtext__"), cx.scope)?;
    ns.set_item(intern!(py, "rcontext"), cx.rcontext())?;
    ns.set_item(intern!(py, "__rs_default"), cx.marker())?;
    ns.set_item(intern!(py, "__rs_tpl"), cx.builtins())?;
    ns.set_item(intern!(py, "__rs_attrs"), code.attrs.as_ref().map(|a| a.bind(py)))?;
    let result = if code.exec {
        utils_attr(py, &EXEC, "builtins", "exec")?.call1((code.code.bind(py), &ns))
    } else {
        utils_attr(py, &EVAL, "builtins", "eval")?.call1((code.code.bind(py), &ns))
    };
    result.map_err(|e| unbound_local(py, e, &ns, code.bound.bind(py)))
}

/// A `NameError` for a name the render function binds (but has not bound yet) is, in
/// Chameleon's generated function, an `UnboundLocalError`.
fn unbound_local(py: Python<'_>, e: PyErr, ns: &Bound<'_, PyDict>, bound: &Bound<'_, PySet>) -> PyErr {
    if !e.is_instance_of::<PyNameError>(py) || e.is_instance_of::<PyUnboundLocalError>(py) {
        return e;
    }
    let Ok(name) = e.value(py).getattr(intern!(py, "name")) else { return e };
    if !bound.contains(&name).unwrap_or(false) || ns.contains(&name).unwrap_or(true) {
        return e;
    }
    PyUnboundLocalError::new_err(format!(
        "cannot access local variable '{name}' where it is not associated with a value"
    ))
}

/// Chameleon's `Interpolator` result: one node is the value itself (a sub-expression's may be
/// `None` or not a `str`); otherwise `'%s' * n % (...)`, with `None` as `''`.
fn eval_interp<'py>(s: &StrInterp, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.scope.py();
    if let [only] = s.parts.as_slice() {
        return match only {
            StrPart::Text(t) => Ok(t.bind(py).clone().into_any()),
            StrPart::Expr(e) => crate::convert::convert_text(cx, &eval(e, cx)?, &s.conv),
        };
    }
    // Joined by Python, so strings with lone surrogates work as they do in Chameleon.
    let pieces = PyList::empty(py);
    for part in &s.parts {
        match part {
            StrPart::Text(t) => pieces.append(t.bind(py))?,
            StrPart::Expr(e) => {
                let value = crate::convert::convert_text(cx, &eval(e, cx)?, &s.conv)?;
                if !value.is_none() {
                    pieces.append(value.str()?)?;
                }
            }
        }
    }
    intern!(py, "").call_method1(intern!(py, "join"), (pieces,))
}

/// `a < b < c`: the result of the last comparison made, and whether an earlier one was false
/// (tested already, which ended the chain).
fn compare_chain<'py>(left: &Expr, ops: &[(CmpOp, Expr)], cx: &Cx<'_, 'py>) -> PyResult<(Bound<'py, PyAny>, bool)> {
    let py = cx.scope.py();
    let mut left = eval(left, cx)?;
    let mut result = None;
    for (i, (op, right)) in ops.iter().enumerate() {
        let right = eval(right, cx)?;
        let r = compare(py, &left, *op, &right)?;
        if i + 1 < ops.len() && !r.is_truthy()? {
            return Ok((r, true));
        }
        result = Some(r);
        left = right;
    }
    result.map(|r| (r, false)).ok_or_else(|| PyValueError::new_err("empty Compare"))
}

/// The truth of `e` as a condition (the test of `a if e else b`), as CPython compiles one: it
/// jumps on each operand of `and` / `or` / `not`, so every operand is tested once. As a value,
/// `f and 1` is `f` when `f` is false, and testing that value asked `f.__bool__` again.
fn truth(e: &Expr, cx: &Cx<'_, '_>) -> PyResult<bool> {
    match e {
        Expr::Not(v) => Ok(!truth(v, cx)?),
        Expr::And(values) => {
            for v in values {
                if !truth(v, cx)? {
                    return Ok(false);
                }
            }
            Ok(true)
        }
        Expr::Or(values) => {
            for v in values {
                if truth(v, cx)? {
                    return Ok(true);
                }
            }
            Ok(false)
        }
        Expr::IfExp(test, body, orelse) => truth(if truth(test, cx)? { body } else { orelse }, cx),
        Expr::Compare(left, ops) => {
            let (result, decided) = compare_chain(left, ops, cx)?;
            Ok(!decided && result.is_truthy()?)
        }
        _ => eval(e, cx)?.is_truthy(),
    }
}

pub(crate) fn eval_all<'py>(items: &[Expr], cx: &Cx<'_, 'py>) -> PyResult<Vec<Bound<'py, PyAny>>> {
    items.iter().map(|e| eval(e, cx)).collect()
}

fn compare<'py>(
    py: Python<'py>,
    a: &Bound<'py, PyAny>,
    op: CmpOp,
    b: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let truth = |v: bool| Ok(PyBool::new(py, v).to_owned().into_any());
    match op {
        CmpOp::Rich(op) => a.rich_compare(b, op),
        CmpOp::Is => truth(a.is(b)),
        CmpOp::IsNot => truth(!a.is(b)),
        CmpOp::In => truth(b.contains(a)?),
        CmpOp::NotIn => truth(!b.contains(a)?),
    }
}

fn is_const(e: &Expr) -> bool {
    matches!(e, Expr::Const(_))
}

/// `lookup_attr(obj, name)(*args)` for constant arguments. For an exact builtin receiver it
/// goes through `PyObject_VectorcallMethod` (no bound method object): the arguments cannot
/// fail or have effects, so looking the method up after them changes nothing; an
/// `AttributeError` with no attribute `name` on `obj` means the lookup failed, and
/// `lookup_attr`'s `__getitem__` fallback is taken; with the attribute there, the error came
/// from the call and propagates. Any other receiver (where `__getattr__` or a property could
/// run twice) is looked up once with `lookup_attr`, as Chameleon does.
#[inline(never)]
fn call_method<'py>(
    obj: &Bound<'py, PyAny>,
    name: &Bound<'py, PyString>,
    args: &[Expr],
) -> PyResult<Bound<'py, PyAny>> {
    let py = obj.py();
    let call = |func: Bound<'py, PyAny>| match args {
        [] => func.call0(),
        [Expr::Const(a)] => func.call1((a.bind(py),)),
        [Expr::Const(a), Expr::Const(b)] => func.call1((a.bind(py), b.bind(py))),
        _ => Err(PyValueError::new_err("method call arity")),
    };
    // Builtin receivers only: no `__getattr__`, no properties, reads without effects.
    let builtin = obj.is_exact_instance_of::<PyString>()
        || obj.is_exact_instance_of::<PyDict>()
        || obj.is_exact_instance_of::<PyList>()
        || obj.is_exact_instance_of::<PyTuple>()
        || obj.is_exact_instance_of::<PyInt>()
        || obj.is_exact_instance_of::<PyFloat>()
        || obj.is_exact_instance_of::<PyBytes>()
        || obj.is_exact_instance_of::<PySet>()
        || obj.is_exact_instance_of::<PyFrozenSet>();
    if !builtin {
        // Looked up once, as Chameleon does, then called (vectorcall).
        return call(lookup_attr(obj, name)?);
    }
    let result = match args {
        [] => obj.call_method0(name),
        [Expr::Const(a)] => obj.call_method1(name, (a.bind(py),)),
        [Expr::Const(a), Expr::Const(b)] => obj.call_method1(name, (a.bind(py), b.bind(py))),
        _ => return Err(PyValueError::new_err("method call arity")),
    };
    match result {
        Err(err) if err.is_instance_of::<PyAttributeError>(py) && obj.getattr_opt(name)?.is_none() => {
            call(lookup_attr(obj, name)?)
        }
        other => other,
    }
}

/// Chameleon's `lookup_attr` (utils.py:515), exactly: `getattr`; on `AttributeError` look up
/// `__getitem__` as an attribute and call it; a `KeyError` from that re-raises the original
/// `AttributeError`; any other error propagates.
pub(crate) fn lookup_attr<'py>(obj: &Bound<'py, PyAny>, name: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
    let py = obj.py();
    if let Some(value) = crate::repeat::attr(obj, name)? {
        return Ok(value);
    }
    match obj.getattr(name) {
        Ok(value) => Ok(value),
        Err(original) if original.is_instance_of::<PyAttributeError>(py) => {
            let get = match obj.getattr(intern!(py, "__getitem__")) {
                Ok(get) => get,
                Err(e) if e.is_instance_of::<PyAttributeError>(py) => return Err(original),
                Err(e) => return Err(e),
            };
            match get.call1((name,)) {
                Ok(value) => Ok(value),
                Err(e) if e.is_instance_of::<PyKeyError>(py) => Err(original),
                Err(e) => Err(e),
            }
        }
        Err(e) => Err(e),
    }
}

/// `lookup_attr` for Python callers (the fallback expressions).
#[pyfunction]
#[pyo3(name = "lookup_attr")]
pub(crate) fn py_lookup_attr<'py>(obj: &Bound<'py, PyAny>, name: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
    lookup_attr(obj, name)
}

#[cfg(test)]
mod size_tests {
    #[test]
    fn expr_stays_small() {
        // The hot loop walks these trees; keep the node at Phase 4's size.
        assert_eq!(std::mem::size_of::<super::Expr>(), 56);
    }
}
