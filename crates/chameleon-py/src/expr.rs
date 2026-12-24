// The TALES expression types are ported from Chameleon's src/chameleon/tales.py (`TalesExpr`,
// `ExistsExpr`, `NotExpr`, `StructureExpr`, `ImportExpr`, `StringExpr`, `ProxyExpr`) and the
// kinds of names from compiler.py (`NameTransform`), modified: nodes of a Rust expression tree
// instead of generated Python code.

//! The fast-path expression tree: its nodes, and the walks over it that compiling, dropping and
//! garbage collection make. `eval.rs` evaluates it.

use std::collections::BTreeSet;

use pyo3::prelude::*;
use pyo3::pyclass::CompareOp;
use pyo3::types::{PyDict, PySet, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit};

use chameleon_core::{Escape, FreeVars};

use crate::custom::Custom;
use crate::markdown::MarkdownProfile;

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

/// An expression: a Python expression lowered from CPython's `ast`, a TALES expression type,
/// or the exact fallback (a Python function built from the rewritten `ast`).
#[derive(Debug)]
pub(crate) enum Expr {
    /// An ordinary name: local scope, then root, else `NameError`.
    Name(Py<PyString>),
    /// A builtin name: `econtext.get(name, builtin)`, so a render keyword overrides it.
    Builtin(Py<PyString>, Py<PyAny>),
    /// A template builtin (`template`, `macros`, `nothing`, `extra_builtins`): like
    /// [`Expr::Builtin`], with the value the render supplies (the template is never stored
    /// in the program).
    TemplateBuiltin(Py<PyString>),
    /// A template builtin whose name starts with `__` (`__loader`): `NameTransform` leaves
    /// such names alone, so it is the render's value itself, never looked up in the scope.
    RenderBuiltin(Py<PyString>),
    Const(Py<PyAny>),
    /// An attribute of an original constant, resolved at compile time (one level).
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
    /// Markdown to HTML, as `Markup`.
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
    /// enclosing site's `ExprId` plus one and the token (see `RenderCtx::nested`).
    Token(u32, u32, Box<Expr>),
    /// Code run in its frame's namespace (see [`NsCode`]).
    Ns(Box<NsCode>),
}

/// A compiled expression site: the expression and its error token (index into the program's
/// token table plus one; `0` leaves the previous token in place). One table, so `eval` does a
/// single bounds check.
#[derive(Debug)]
pub(crate) struct Site {
    pub(crate) expr: Expr,
    pub(crate) token: u32,
    /// The expression contains [`Expr::Token`] nodes: evaluating it clears `RenderCtx::nested`
    /// first.
    pub(crate) nested: bool,
    /// How deeply its evaluation recurses ([`Expr::depth`]).
    pub(crate) depth: u32,
}

/// Iterative: the default drop recurses once per level, on whatever thread drops the last
/// reference to the program. That thread's stack may be far smaller than the compiling
/// thread's, and overflowing it kills the process. So each node's sub-expressions move to a
/// heap stack before it drops.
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
    /// Visits every reference the tree holds. Iterative for the reason [`Site`]'s `Drop` is:
    /// the collector runs on any thread, whose stack may be far smaller than the compiling
    /// thread's.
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

    /// Moves each direct sub-expression into `out`, leaving a leaf in its place. A custom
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
        let mut deepest = 0;
        self.for_each_child(&mut |child| deepest = deepest.max(child.depth()));
        1 + deepest
    }

    /// Whether any part runs as Python code (the fallback or a custom type).
    pub(crate) fn uses_fallback(&self) -> bool {
        let mut found = matches!(self, Self::Fallback(_) | Self::Custom(_) | Self::Ns(_));
        self.for_each_child(&mut |child| found = found || child.uses_fallback());
        found
    }

    /// The scope names this expression reads and writes.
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
            Self::Econtext | Self::Rcontext | Self::Custom(_) | Self::Ns(_) => f.dynamic = true,
            Self::Fallback(fb) => match &fb.free {
                FreeVars::Dynamic => f.dynamic = true,
                FreeVars::Known { reads, writes } => {
                    f.reads.extend(reads.iter().map(ToString::to_string));
                    f.writes.extend(writes.iter().map(ToString::to_string));
                }
            },
            Self::Interp(s) => {
                if s.parts.iter().any(|part| matches!(part, StrPart::Expr(_))) {
                    // Converting a sub-expression's value reads the template's helpers.
                    f.reads.extend(["__decode", "__translate", "target_language"].map(String::from));
                }
            }
            Self::RenderBuiltin(_)
            | Self::Const(_)
            | Self::Folded(_)
            | Self::Import(_)
            | Self::Raise(_)
            | Self::Attr(..)
            | Self::Not(_)
            | Self::Unary(..)
            | Self::Exists(_)
            | Self::Structure(_)
            | Self::Markdown(..)
            | Self::Token(..)
            | Self::Call { .. }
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
            | Self::Dict(_)
            | Self::Partial { .. } => {}
        }
        self.for_each_child(&mut |child| child.collect(f));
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

#[cfg(test)]
mod size_tests {
    #[test]
    fn expr_stays_small() {
        // The hot loop walks these trees: keep the node small.
        assert_eq!(std::mem::size_of::<super::Expr>(), 56);
    }
}
