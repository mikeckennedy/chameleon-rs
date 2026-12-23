//! The coroutines among a native partial's arguments. Its caller's expressions made them for it,
//! as they would for a call: each is awaited where the partial first uses it, and one that no one
//! will await is closed, or Python would warn that it was never awaited.

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString, PyType};

use crate::deferred::is_concurrent_call;
use crate::expr::Expr;
use crate::objects::is_type;
use crate::scope::Scope;

/// Wraps each coroutine among a partial's arguments so that it is awaited where the partial
/// first uses it, and that result is its value from then on (`chameleon_rs._async._Once`).
/// One coroutine passed under two keywords (`a=v, b=v`) gets one wrapper: with one each, it
/// would be awaited twice. One the partial never uses is closed when its wrapper is collected
/// (`_Once.__del__`), not when the partial returns: a helper may have kept the wrapper to await
/// later.
pub(crate) fn await_once<'py>(
    py: Python<'py>,
    kwargs: &[(Py<PyString>, Expr)],
    locals: &Bound<'py, PyDict>,
) -> PyResult<()> {
    let mut wrapped: Vec<(Bound<'py, PyAny>, Bound<'py, PyAny>)> = Vec::new();
    for (key, _) in kwargs {
        let key = key.bind(py);
        let Some(value) = locals.get_item(key)? else { continue };
        // A `@concurrent` call's coroutine too: a partial awaits it in place.
        let value = if is_concurrent_call(&value)? && value.getattr(intern!(py, "convert"))?.is_none() {
            value.getattr(intern!(py, "awaitable"))?
        } else {
            value
        };
        if !is_coroutine(&value)? {
            continue;
        }
        let once = if let Some((_, once)) = wrapped.iter().find(|(coroutine, _)| coroutine.is(&value)) {
            once.clone()
        } else {
            let once = once_type(py)?.call1((&value,))?;
            wrapped.push((value, once.clone()));
            once
        };
        locals.set_item(key, once)?;
    }
    Ok(())
}

static ONCE: PyOnceLock<Py<PyType>> = PyOnceLock::new();

/// `chameleon_rs._async._Once`: a coroutine argument of a native partial, awaited at most once.
fn once_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    ONCE.import(py, "chameleon_rs._async", "_Once")
}

static COROUTINE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// Whether `value` is a coroutine object (`types.CoroutineType`), which can be awaited once.
pub(crate) fn is_coroutine(value: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(is_type(value, COROUTINE.import(value.py(), "types", "CoroutineType")?))
}

static CORO_STATE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// Closes each coroutine in `scope`'s own dict that never started (`inspect.getcoroutinestate`
/// is `CORO_CREATED`): the arguments of a partial that will not await them, which Python would
/// otherwise warn were never awaited. Only one that nothing else holds: a coroutine from the
/// model may be awaited by the template that passed it, or by the next partial.
pub(crate) fn close_unstarted(py: Python<'_>, scope: &Bound<'_, Scope>) {
    // The references `sys.getrefcount` counts for a value the scope alone holds: its dict, the
    // list of values, the item, the call's argument.
    const HELD: isize = 4;
    let Ok(state) = CORO_STATE.import(py, "inspect", "getcoroutinestate") else { return };
    let Ok(getrefcount) = py.import(intern!(py, "sys")).and_then(|sys| sys.getattr(intern!(py, "getrefcount"))) else {
        return;
    };
    // Not sure means held: an argument left unclosed only warns.
    let refs =
        |value: &Bound<'_, PyAny>| getrefcount.call1((value,)).and_then(|n| n.extract::<isize>()).unwrap_or(isize::MAX);
    let once = once_type(py).ok();
    // A list of the values (iterating the dict itself panics in PyO3 if it changes size).
    for value in scope.as_super().values().iter() {
        // A partial's argument wrapped to be awaited once closes its own coroutine, when the
        // last holder of the wrapper is gone (`_Once.__del__`).
        if once.as_ref().is_some_and(|once| value.is_exact_instance(once)) || refs(&value) > HELD {
            continue;
        }
        // A `@concurrent` call not wrapped yet (the partial was not found): its coroutine,
        // held by the call, this lookup and the count's argument.
        let (value, held) = if is_concurrent_call(&value).unwrap_or(false) {
            match value.getattr(intern!(py, "awaitable")) {
                Ok(inner) => (inner, 3),
                Err(_) => continue,
            }
        } else {
            (value, HELD)
        };
        if refs(&value) > held || !value.hasattr(intern!(py, "cr_frame")).unwrap_or(false) {
            continue;
        }
        let created = state.call1((&value,)).and_then(|s| s.eq(intern!(py, "CORO_CREATED"))).unwrap_or(false);
        if created {
            let _ = value.call_method0(intern!(py, "close"));
        }
    }
}
