// `lookup_attr` and the name rules are ported from Chameleon's src/chameleon/utils.py
// (`lookup_attr`) and compiler.py (`NameTransform`); the TALES expression types from
// tales.py (`TalesExpr`, `ExistsExpr`, `NotExpr`, `StructureExpr`, `ImportExpr`, `StringExpr`,
// `ProxyExpr`); modified: evaluated natively over a Rust expression tree instead of generated
// Python code.

//! Evaluating the fast-path expression tree (`expr.rs`).

use pyo3::exceptions::{
    PyAttributeError, PyKeyError, PyLookupError, PyNameError, PyTypeError, PyUnboundLocalError, PyValueError,
};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PySlice, PyString, PyTuple};

use chameleon_core::{FreeVars, Step};

use crate::expr::{BinaryOp, CmpOp, Expr, NsCode, StrInterp, StrPart, UnaryOp};
use crate::render::{Cx, Namespace};
use crate::scope::Scope;

/// CPython's compiler (3.12 to 3.15, from its `STACK_USE_GUIDELINE` of 30): a dict display of
/// up to `DICT_SMALL` pairs has them all on the stack before `BUILD_MAP`; a larger one is
/// built `DICT_CHUNK` pairs at a time, each added as it is evaluated.
const DICT_SMALL: usize = 15;
const DICT_CHUNK: usize = 17;

/// Evaluates an expression whose value is emitted: may return a native frame call.
pub(crate) fn eval_emitted(e: &Expr, cx: &Cx<'_, '_>) -> PyResult<Step<Py<PyAny>>> {
    if let Expr::Partial { path, kwargs, call } = e {
        return crate::partials::partial_step(e, path, kwargs, call, cx);
    }
    Ok(Step::Ready(eval(e, cx)?.unbind()))
}

/// Evaluates an expression. The most common kinds (names, attributes, constants, calls with up
/// to two positional arguments, `not`, subscripts) are handled here; the rest go through
/// [`eval_more`], so this function's stack frame and prologue, which every recursive call
/// pays, stay small.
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

fn is_const(e: &Expr) -> bool {
    matches!(e, Expr::Const(_))
}

/// `lookup_attr(obj, name)(*args)` for constant arguments. An exact builtin receiver goes
/// through `PyObject_VectorcallMethod`, which makes no bound method object. The method is then
/// looked up after the arguments, which is why they must be constants: evaluating one cannot
/// fail or have effects. If it raises `AttributeError` and `obj` has no attribute `name`, the
/// lookup failed and `lookup_attr`'s `__getitem__` fallback is taken; with the attribute there,
/// the error came from the call and propagates. Any other receiver is looked up once, as
/// Chameleon does: its `__getattr__` or a property must not run twice.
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
        // The last operand is the result as it is, never tested: its `__bool__` may raise.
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
            // In CPython's order, which decides the error raised. A small display has every key
            // and value evaluated first: in `{[]: 1, 'c': missing}` the `NameError` comes
            // before the unhashable key's `TypeError`. A larger one adds each pair as it is
            // evaluated, `DICT_CHUNK` at a time; the last chunk goes by its own size. Each
            // chunk after the first is a dict of its own, merged once it is complete: a key
            // that collides with an earlier chunk's is compared only then.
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

fn eval_all<'py>(items: &[Expr], cx: &Cx<'_, 'py>) -> PyResult<Vec<Bound<'py, PyAny>>> {
    items.iter().map(|e| eval(e, cx)).collect()
}

/// The exceptions a TALES pipe falls through on (`TalesExpr.exceptions`).
fn pipe_catches(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyNameError>(py)
        || e.is_instance_of::<PyLookupError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyValueError>(py)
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

/// The truth of `e` as a condition (the test of `a if e else b`), as CPython compiles one: it
/// jumps on each operand of `and` / `or` / `not`, so every operand is tested once. Testing the
/// value of `f and 1`, which is `f` when `f` is false, would call `f.__bool__` twice.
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

static MARKUP: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static RESOLVE_DOTTED: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EXPRESSION_ERROR: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// The TALES types and rare node kinds, out of line for the reason [`eval_more`] is.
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
            let markup = MARKUP.import(py, "chameleon_rs.utils", "Markup")?;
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
        Expr::Import(name) => RESOLVE_DOTTED.import(py, "chameleon_rs.utils", "resolve_dotted")?.call1((name,)),
        Expr::Interp(s) => eval_interp(s, cx),
        Expr::Custom(c) => {
            cx.render.scope_exposed.set(true);
            c.eval(cx)
        }
        Expr::Raise(args) => {
            let exc = EXPRESSION_ERROR.import(py, "chameleon_rs.exc", "ExpressionError")?.call1(args.bind(py))?;
            Err(PyErr::from_value(exc))
        }
        Expr::Ns(code) => eval_ns(code, cx),
        _ => eval(e, cx),
    }
}

/// The exceptions `exists:` turns into `0` (`ExistsExpr.exceptions`; not `ValueError`).
fn exists_catches(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyLookupError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyNameError>(py)
}

static THEN: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// In an asynchronous render, a `structure:` or `markdown:` value that is awaitable: another
/// awaitable, which awaits it and then converts the result. As the expression's final value the
/// render awaits it; converting the awaitable itself would write its `repr` and never run it.
/// `None` otherwise (a synchronous render converts what it gets, as Chameleon does).
fn convert_later<'py>(
    cx: &Cx<'_, 'py>,
    value: &Bound<'py, PyAny>,
    convert: impl FnOnce() -> PyResult<Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    if !cx.render.awaits || !crate::awaiting::is_awaitable_with(value, Some(&cx.render.await_types))? {
        return Ok(None);
    }
    let then = THEN.import(value.py(), "chameleon_rs._async", "then")?;
    Ok(Some(then.call1((value, convert()?))?))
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

static NAMESPACE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EXEC: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static EVAL: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// Runs code in the active frame's namespace.
fn eval_ns<'py>(code: &NsCode, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.scope.py();
    let bound = code.bound.bind(py);
    let ns = frame_namespace(bound, code.attrs.as_ref(), cx)?;
    let result = if code.exec {
        EXEC.import(py, "builtins", "exec")?.call1((code.code.bind(py), &ns))
    } else {
        EVAL.import(py, "builtins", "eval")?.call1((code.code.bind(py), &ns))
    };
    result.map_err(|e| unbound_local(py, e, &ns, bound))
}

/// The active frame's namespace, made on first use, for code that appears where the `attrs`
/// alias is `attrs`: with what Chameleon's render function has in scope, `econtext`, `rcontext`,
/// the default marker, the template builtins and `attrs`. `bound`: see [`NsCode::bound`].
pub(crate) fn frame_namespace<'py>(
    bound: &Bound<'py, PySet>,
    attrs: Option<&Py<PyDict>>,
    cx: &Cx<'_, 'py>,
) -> PyResult<Bound<'py, PyDict>> {
    cx.render.scope_exposed.set(true);
    let py = cx.scope.py();
    let serial = cx.frame.serial;
    let ns = if let Some(ns) = cx.render.own_namespace(serial, bound)? {
        ns
    } else {
        let defaults = PyDict::new(py);
        for key in [intern!(py, "__translate"), intern!(py, "__decode"), intern!(py, "__on_error_handler")] {
            if let Some(v) = cx.scope_or_default(key)? {
                defaults.set_item(key, v)?;
            }
        }
        let lookup = wrap_pyfunction!(py_lookup_attr, py)?;
        let ns = NAMESPACE.import(py, "chameleon_rs._rewrite", "namespace")?.call1((lookup, defaults))?;
        let ns = ns.cast_into::<PyDict>()?;
        // The template builtins are globals of Chameleon's generated module: a name a code
        // block made a plain one (`def f(template)`) reads them there afterwards.
        for (name, value) in cx.builtins().iter() {
            if !ns.contains(&name)? {
                ns.set_item(name, value)?;
            }
        }
        cx.render.namespaces.borrow_mut().push(Namespace { serial, names: ns.clone(), inherited: false });
        ns
    };
    ns.set_item(intern!(py, "econtext"), cx.scope)?;
    // Again under a name of ours, for a block that binds `econtext` (`_rewrite.ECONTEXT`).
    ns.set_item(intern!(py, "__rs_econtext__"), cx.scope)?;
    ns.set_item(intern!(py, "rcontext"), cx.rcontext())?;
    ns.set_item(intern!(py, "__rs_default"), cx.marker())?;
    ns.set_item(intern!(py, "__rs_tpl"), cx.builtins())?;
    ns.set_item(intern!(py, "__rs_attrs"), attrs.map(|a| a.bind(py)))?;
    Ok(ns)
}

/// A `NameError` for a name the render function binds (but has not bound yet) is, in
/// Chameleon's generated function, an `UnboundLocalError`.
pub(crate) fn unbound_local(py: Python<'_>, e: PyErr, ns: &Bound<'_, PyDict>, bound: &Bound<'_, PySet>) -> PyErr {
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

/// Chameleon's `lookup_attr`, exactly: `getattr`; on `AttributeError` look up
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
