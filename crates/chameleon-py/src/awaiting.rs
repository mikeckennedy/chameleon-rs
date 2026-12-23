//! What `await value` does, as CPython does it: whether `await` accepts the value, the iterator it
//! delegates to, and one call delegated to that iterator (`yield from`'s part, PEP 380).

use std::cell::RefCell;

use pyo3::exceptions::{PyAttributeError, PyGeneratorExit, PyStopIteration, PyTypeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

use crate::objects::is_type;

/// `CO_ITERABLE_COROUTINE`: a generator made awaitable by `@types.coroutine`.
const CO_ITERABLE_COROUTINE: u32 = 0x100;

static GENERATOR_TYPE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// Whether `await value` accepts `value`: its type defines `__await__` (the type's slot, not
/// an instance attribute), or it is a generator flagged as an iterable coroutine
/// (`@types.coroutine`). The common value types answer without a lookup.
pub(crate) fn is_awaitable(value: &Bound<'_, PyAny>) -> PyResult<bool> {
    is_awaitable_with(value, None)
}

/// Types checked in a render, with whether they define `__await__` (a render asks for every
/// value). Not kept across a suspension.
pub(crate) type AwaitTypes<'py> = RefCell<Vec<(Bound<'py, PyType>, bool)>>;

/// How many types [`AwaitTypes`] remembers.
const AWAIT_TYPES: usize = 16;

/// Whether `value` is `None` or an exact `str`, `int`, `bool`, `float`, `list`, `tuple`,
/// `dict` or `bytes`, none of which `await` accepts. Anything else gets the full check.
#[allow(clippy::inline_always)] // the point: a call per value is the cost
#[inline(always)]
pub(crate) fn plainly_not_awaitable(value: &Bound<'_, PyAny>) -> bool {
    value.is_exact_instance_of::<PyString>()
        || value.is_none()
        || value.is_exact_instance_of::<PyInt>()
        || value.is_exact_instance_of::<PyBool>()
        || value.is_exact_instance_of::<PyFloat>()
        || value.is_exact_instance_of::<PyList>()
        || value.is_exact_instance_of::<PyTuple>()
        || value.is_exact_instance_of::<PyDict>()
        || value.is_exact_instance_of::<PyBytes>()
}

/// [`is_awaitable`], remembering the answer per type in `cache`.
#[allow(clippy::inline_always)] // as `plainly_not_awaitable`
#[inline(always)]
pub(crate) fn is_awaitable_with<'py>(value: &Bound<'py, PyAny>, cache: Option<&AwaitTypes<'py>>) -> PyResult<bool> {
    if plainly_not_awaitable(value) {
        return Ok(false);
    }
    is_awaitable_slow(value, cache)
}

/// [`is_awaitable_with`] for a value that is not one of the common types.
#[inline(never)]
fn is_awaitable_slow<'py>(value: &Bound<'py, PyAny>, cache: Option<&AwaitTypes<'py>>) -> PyResult<bool> {
    let py = value.py();
    // Compared by pointer: `get_type()` would take a reference to a type every thread shares.
    let known = cache.and_then(|c| c.borrow().iter().find(|(t, _)| is_type(value, t.as_any())).map(|(_, a)| *a));
    let awaits = if let Some(a) = known {
        a
    } else {
        let ty = value.get_type();
        let a = defines_await(&ty)?;
        if let Some(cache) = cache {
            let mut cache = cache.borrow_mut();
            if cache.len() < AWAIT_TYPES {
                cache.push((ty.clone(), a));
            }
        }
        a
    };
    if awaits {
        return Ok(true);
    }
    if is_type(value, GENERATOR_TYPE.import(py, "types", "GeneratorType")?) {
        let flags: u32 = value.getattr(intern!(py, "gi_code"))?.getattr(intern!(py, "co_flags"))?.extract()?;
        return Ok(flags & CO_ITERABLE_COROUTINE != 0);
    }
    Ok(false)
}

/// Whether a class of the type's MRO defines `__await__` in its own namespace (what fills the
/// `am_await` slot `await` uses; `hasattr` on the type would also find a metaclass's).
fn defines_await(ty: &Bound<'_, PyType>) -> PyResult<bool> {
    let py = ty.py();
    for class in ty.getattr(intern!(py, "__mro__"))?.cast_into::<PyTuple>()?.iter() {
        if class.getattr(intern!(py, "__dict__"))?.contains(intern!(py, "__await__"))? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// The iterator `await value` delegates to: `type(value).__await__(value)`, or an iterable
/// coroutine itself.
pub(crate) fn await_iter<'py>(value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = value.py();
    let ty = value.get_type();
    let Ok(method) = ty.getattr(intern!(py, "__await__")) else { return Ok(value.clone()) };
    let iter = method.call1((value,))?;
    if !iter.hasattr(intern!(py, "__next__"))? {
        let name = iter.get_type().name()?;
        return Err(PyTypeError::new_err(format!("__await__() returned non-iterator of type '{name}'")));
    }
    Ok(iter)
}

/// How a step is driven.
pub(crate) enum Input {
    Send(Py<PyAny>),
    Throw(PyErr),
}

/// One delegated call on the awaited iterator: `Ok(y)` it yielded `y`, `Err(Ok(v))` it
/// returned `v`, `Err(Err(e))` it raised `e`.
pub(crate) fn delegate(
    py: Python<'_>,
    inner: &Bound<'_, PyAny>,
    input: Input,
) -> Result<Py<PyAny>, Result<Py<PyAny>, PyErr>> {
    let result = match input {
        Input::Send(v) if v.is_none(py) => inner.call_method0(intern!(py, "__next__")),
        Input::Send(v) => inner.call_method1(intern!(py, "send"), (v,)),
        Input::Throw(e) => {
            // PEP 380: `GeneratorExit` closes the delegate and is raised here; an iterator
            // without `throw` gets nothing.
            if e.is_instance_of::<PyGeneratorExit>(py) {
                if let Ok(close) = inner.getattr(intern!(py, "close")) {
                    close.call0().map_err(Err)?;
                }
                return Err(Err(e));
            }
            match inner.getattr(intern!(py, "throw")) {
                Ok(t) => t.call1((e.value(py),)),
                Err(missing) if missing.is_instance_of::<PyAttributeError>(py) => {
                    return Err(Err(e));
                }
                // As CPython: looking `throw` up failing otherwise is the error raised.
                Err(lookup) => return Err(Err(lookup)),
            }
        }
    };
    match result {
        Ok(y) => Ok(y.unbind()),
        Err(e) if is_stop_iteration(py, &e) => {
            let value = e.value(py).getattr(intern!(py, "value")).map_or_else(|_| py.None(), Bound::unbind);
            Err(Ok(value))
        }
        Err(e) => Err(Err(e)),
    }
}

pub(crate) fn is_stop_iteration(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyStopIteration>(py)
}
