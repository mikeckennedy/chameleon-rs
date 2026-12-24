//! `render_async`: a render that suspends on awaitable values.
//!
//! [`RenderAwaitable`] is what `PageTemplate.render_async` awaits (through an `async def`, since
//! `asyncio.create_task` takes only coroutines). When an expression's final value is awaitable,
//! the VM suspends and the render delegates to the value's `__await__()` iterator as
//! `yield from` does, then resumes with its result, or raises its error at the suspended
//! instruction (so `tal:on-error` sees it; cancellation is not an `Exception` and passes
//! through). This file is the coroutine protocol; [`Running`] is the render it drives.

use pyo3::exceptions::{PyBaseException, PyRuntimeError, PyStopIteration, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple, PyType};
use pyo3::{PyTraverseError, PyVisit};

use crate::awaiting::{Input, is_stop_iteration};
use crate::errors::catch_panics;
use crate::program::Program;
use crate::render::{Model, RenderCtx};
use crate::running::{Outcome, Running};
use crate::scope::Scope;
use crate::view::View;

/// An awaitable render (see the module docs). Not frozen: PyO3's borrow flag makes a second
/// call while one runs (from the render's own expressions, or another thread) the error a
/// running coroutine raises.
#[pyclass(module = "chameleon_rs._native")]
pub(crate) struct RenderAwaitable {
    running: Option<Box<Running>>,
}

impl RenderAwaitable {
    /// A render of `program` in `scope`, not started. `concurrent`: native partials called
    /// with an awaitable argument render concurrently (`crate::deferred`).
    pub(crate) fn start<'py>(
        program: &Bound<'py, Program>,
        scope: &Bound<'py, Scope>,
        defaults: Option<Bound<'py, PyDict>>,
        builtins: Option<Bound<'py, PyDict>>,
        model: Option<Model<'py>>,
        concurrent: bool,
        owns_args: bool,
    ) -> PyResult<Self> {
        let py = program.py();
        let p = program.get();
        let builtins = builtins.unwrap_or_else(|| PyDict::new(py));
        let mut render = RenderCtx::new(p.marker.bind(py).clone(), defaults, builtins);
        render.model = model;
        render.awaits = true;
        render.concurrent = concurrent;
        render.fanned_out = owns_args;
        Ok(Self { running: Some(Box::new(Running::new(program, scope, render, owns_args)?)) })
    }

    /// Drops a render that did not end (abandoned while suspended, say). The `finally` blocks of
    /// what it was awaiting run then, whatever render is running on this thread, so its own
    /// request is made current.
    fn drop_running(&mut self) {
        if let Some(running) = self.running.take() {
            // Not attached only while the interpreter shuts down.
            let guard = Python::try_attach(|py| running.request_guard(py));
            drop(running);
            Python::try_attach(|_| drop(guard));
        }
    }

    /// The render for a web framework (`render_view`): its request and its output's type.
    pub(crate) fn with_view(mut self, view: &View<'_>) -> Self {
        if let Some(running) = self.running.as_mut() {
            running.set_view(view);
        }
        self
    }
}

#[pymethods]
impl RenderAwaitable {
    /// Itself, as a coroutine's: awaited by a second awaiter while the first is suspended in it
    /// is the error CPython raises (the two would otherwise drive one render by turns).
    fn __await__(slf: &Bound<'_, Self>) -> PyResult<Py<Self>> {
        if let Ok(this) = slf.try_borrow()
            && this.running.as_ref().is_some_and(|r| r.is_awaiting())
        {
            return Err(PyRuntimeError::new_err("coroutine is being awaited already"));
        }
        Ok(slf.clone().unbind())
    }

    fn __iter__(slf: Py<Self>) -> Py<Self> {
        slf
    }

    fn __next__(slf: &Bound<'_, Self>) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        step(slf, Input::Send(py.None()))
    }

    fn send(slf: &Bound<'_, Self>, value: Py<PyAny>) -> PyResult<Py<PyAny>> {
        step(slf, Input::Send(value))
    }

    /// `throw(exc)`, or the deprecated `throw(type, value=None, traceback=None)`.
    #[pyo3(signature = (typ, val = None, tb = None))]
    fn throw(
        slf: &Bound<'_, Self>,
        typ: &Bound<'_, PyAny>,
        val: Option<&Bound<'_, PyAny>>,
        tb: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        let error = if typ.is_instance_of::<PyBaseException>() {
            if val.is_some_and(|v| !v.is_none()) {
                return Err(PyTypeError::new_err("instance exception may not have a separate value"));
            }
            PyErr::from_value(typ.clone())
        } else if let Ok(class) = typ.cast::<PyType>()
            && class.is_subclass_of::<PyBaseException>()?
        {
            let exc = match val {
                Some(v) if v.is_instance(class)? => v.clone(),
                Some(v) if v.is_none() => class.call0()?,
                Some(v) if v.is_instance_of::<PyTuple>() => class.call1(v.cast::<PyTuple>()?)?,
                Some(v) => class.call1((v,))?,
                None => class.call0()?,
            };
            PyErr::from_value(exc)
        } else {
            return Err(PyTypeError::new_err("exceptions must be classes or instances deriving from BaseException"));
        };
        if let Some(tb) = tb.filter(|t| !t.is_none()) {
            error.value(py).setattr(intern!(py, "__traceback__"), tb)?;
        }
        step(slf, Input::Throw(error))
    }

    /// Ends the render: closes the value being awaited, drops the render's state.
    fn close(slf: &Bound<'_, Self>) -> PyResult<()> {
        let py = slf.py();
        let mut this = slf.try_borrow_mut().map_err(|_| PyValueError::new_err("coroutine already executing"))?;
        let Some(running) = this.running.take() else { return Ok(()) };
        drop(this);
        let _guard = running.request_guard(py);
        running.close(py)
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        self.running.as_ref().map_or(Ok(()), |running| running.traverse(&visit))
    }

    fn __clear__(&mut self) {
        self.drop_running();
    }
}

impl Drop for RenderAwaitable {
    fn drop(&mut self) {
        self.drop_running();
    }
}

/// One step of the render, as a coroutine's `send` / `throw` answers: the value to yield, or
/// `StopIteration(result)`, or the render's error.
fn step(slf: &Bound<'_, RenderAwaitable>, input: Input) -> PyResult<Py<PyAny>> {
    let py = slf.py();
    let mut this = slf.try_borrow_mut().map_err(|_| PyValueError::new_err("coroutine already executing"))?;
    let Some(running) = this.running.as_mut() else {
        return match input {
            Input::Throw(e) => Err(e),
            Input::Send(_) => Err(PyRuntimeError::new_err("cannot reuse already awaited coroutine")),
        };
    };
    // As a coroutine: the error, and the render can still be started.
    if !running.has_started()
        && let Input::Send(v) = &input
        && !v.is_none(py)
    {
        return Err(PyTypeError::new_err("can't send non-None value to a just-started coroutine"));
    }
    // (The fill and join steps run outside `drive`'s own `catch_panics`.)
    let outcome = catch_panics(py, || Ok(running.step(py, input))).unwrap_or_else(Outcome::Raise);
    let end = match outcome {
        Outcome::Yield(y) => return Ok(y),
        Outcome::Return(value) => PyStopIteration::new_err((value,)),
        Outcome::Raise(e) => stop_iteration_raised(py, e),
    };
    // Dropped once the borrow is released: dropping it may run Python code (the values it
    // held, closing the coroutines it was given), which may use this awaitable.
    let running = this.running.take();
    drop(this);
    let guard = running.as_ref().map(|running| running.request_guard(py));
    drop(running);
    drop(guard);
    Err(end)
}

/// PEP 479, as a coroutine: a `StopIteration` raised by the render (an expression calling
/// `next()` on an exhausted iterator) becomes a `RuntimeError` caused by it. Unchanged, it
/// would leave `__next__` and the awaiting coroutine would take it for the render's result.
fn stop_iteration_raised(py: Python<'_>, e: PyErr) -> PyErr {
    if !is_stop_iteration(py, &e) {
        return e;
    }
    let error = PyRuntimeError::new_err("coroutine raised StopIteration");
    error.set_cause(py, Some(e));
    error
}
