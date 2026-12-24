//! An asynchronous render in progress: the VM runs until it suspends on an awaitable value, and
//! once it has finished, the tasks started for placeholders (`deferred.rs`) are awaited.
//!
//! Between the calls that drive it, everything the render holds is kept without the GIL
//! lifetime: the VM state (`Py` values), and the render-wide state ([`SavedRender`]: `rcontext`,
//! the partial units, code-block namespaces, ...). Each step binds it again, runs, and saves it.

use std::sync::Arc;

use pyo3::exceptions::{PyBaseException, PyException, PyGeneratorExit, PyRuntimeError, PyTypeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::{PyTraverseError, PyVisit};

use chameleon_core::{Done, Output, VmError, VmState, run, throw};

use crate::awaiting::{Input, await_iter, delegate};
use crate::coroutines::close_unstarted;
use crate::deferred::{DeferKind, Deferred};
use crate::errors::{catch_panics, vm_error};
use crate::program::{Program, record_error, render_error};
use crate::render::{Cx, RenderCtx, SavedRender};
use crate::runtime::PyRuntime;
use crate::scope::Scope;
use crate::view::{RequestGuard, View, output};

/// A render in progress.
#[allow(clippy::struct_excessive_bools)] // independent flags of the render's progress
pub(crate) struct Running {
    /// The VM's state, moved to `drive`'s stack frame while the VM runs (`None` meanwhile).
    /// Running the VM on it here in the box is slower: its distance from the VM's own stack
    /// variables then depends on the caller's stack depth and on ASLR, and in many layouts
    /// stores to it and loads from the stack falsely alias (the VM loop took about 28% longer
    /// on Linux arm64).
    st: Option<VmState<Py<PyAny>>>,
    render: Option<SavedRender>,
    program: Py<Program>,
    /// The render's `econtext`, for its error message.
    scope: Py<Scope>,
    /// The iterator of the value being awaited.
    inner: Option<Py<PyAny>>,
    started: bool,
    phase: Phase,
    /// A native partial's render started for a concurrent placeholder. Its caller's expressions
    /// made the coroutines in its scope for it, so a render that does not end with its result
    /// closes those never started (see [`close_unstarted`]).
    owns_args: bool,
    /// The render returned its result.
    returned: bool,
    /// The result is UTF-8 `bytes`, not a `str` (`render_view`).
    as_bytes: bool,
}

/// What the awaited value is for.
enum Phase {
    /// The value the VM suspended on.
    Vm,
    /// The VM finished; the tasks started for placeholders (`crate::deferred`) are awaited
    /// until each is done or one fails or is cancelled. A failure ends the render at once, not
    /// once the tasks before it in the document are done. `filled` holds the text of each entry
    /// done.
    Fill { entries: Vec<Deferred>, filled: Vec<Option<(Vec<u8>, bool)>> },
    /// The render failed (or was cancelled) with `error` while tasks it started were running:
    /// they were cancelled and are awaited, so their `finally` blocks have run when the error
    /// is raised, as a `TaskGroup` does. `error` is the exception object, not a `PyErr`, so that
    /// `__traverse__` can visit it: its traceback's frames may refer back to this render.
    Joining { error: Option<Py<PyBaseException>> },
}

/// What happened since the last step: the render starts, or the awaited value returned or
/// raised.
enum Event {
    Start,
    Awaited(Result<Py<PyAny>, PyErr>),
}

/// The error of a render whose state is gone (not expected: `drive` always puts it back).
fn state_missing() -> PyErr {
    PyRuntimeError::new_err("render state missing")
}

/// What a step ended with: a value to yield to the event loop, or the render's end (its
/// result or error).
pub(crate) enum Outcome {
    Yield(Py<PyAny>),
    Return(Py<PyAny>),
    Raise(PyErr),
}

impl Running {
    /// The render of `program` in `scope`, not started.
    pub(crate) fn new<'py>(
        program: &Bound<'py, Program>,
        scope: &Bound<'py, Scope>,
        render: RenderCtx<'py>,
        owns_args: bool,
    ) -> PyResult<Self> {
        let py = program.py();
        let target_language =
            Scope::lookup(scope, intern!(py, "target_language").as_any())?.filter(|t| !t.is_none()).map(Bound::unbind);
        let st = VmState::new(
            Arc::clone(&program.get().core),
            program.clone().into_any().unbind(),
            scope.clone().into_any().unbind(),
            target_language,
        );
        Ok(Self {
            st: Some(st),
            render: Some(render.save()),
            program: program.clone().unbind(),
            scope: scope.clone().unbind(),
            inner: None,
            started: false,
            phase: Phase::Vm,
            owns_args,
            returned: false,
            as_bytes: false,
        })
    }

    /// The request and the output's type of a render for a web framework.
    pub(crate) fn set_view(&mut self, view: &View<'_>) {
        self.as_bytes = view.as_bytes;
        if let Some(render) = self.render.as_mut() {
            render.set_req(view.req.clone().map(Bound::unbind));
        }
    }

    pub(crate) fn has_started(&self) -> bool {
        self.started
    }

    /// Whether it is suspended on a value being awaited.
    pub(crate) fn is_awaiting(&self) -> bool {
        self.inner.is_some()
    }

    /// Makes the render's request the thread's current one.
    fn request_guard(&self, py: Python<'_>) -> RequestGuard {
        RequestGuard::push(self.render.as_ref().and_then(SavedRender::req).map(|req| req.bind(py)))
    }

    /// Drives the render until it yields to the event loop or ends.
    pub(crate) fn step(&mut self, py: Python<'_>, input: Input) -> Outcome {
        // For the whole step: the values it awaits are the page's helpers, which may render
        // partials too.
        let _guard = self.request_guard(py);
        // Whether the first event is what `throw()` raised (in the awaited value, or here).
        let mut thrown = matches!(input, Input::Throw(_));
        let mut event = if let Some(inner) = self.inner.take() {
            match delegate(py, inner.bind(py), input) {
                Ok(y) => {
                    self.inner = Some(inner);
                    return Outcome::Yield(y);
                }
                Err(result) => Event::Awaited(result),
            }
        } else {
            match input {
                Input::Send(v) if !self.started && !v.is_none(py) => {
                    return Outcome::Raise(PyTypeError::new_err(
                        "can't send non-None value to a just-started coroutine",
                    ));
                }
                // Thrown in before it started: the render never runs.
                Input::Throw(e) if !self.started => return Outcome::Raise(e),
                Input::Throw(e) => Event::Awaited(Err(e)),
                Input::Send(_) => Event::Start,
            }
        };
        loop {
            self.started = true;
            let next = match &mut self.phase {
                Phase::Vm => self.vm_event(py, event),
                Phase::Fill { .. } => self.fill_event(py, event),
                Phase::Joining { error } => Err(Outcome::Raise(joined(py, error.take(), event, thrown))),
            };
            thrown = false;
            let awaitable = match next {
                Ok(awaitable) => awaitable,
                // Closed (`GeneratorExit` thrown in): a closing coroutine may not yield, so the
                // tasks are cancelled without waiting for them, as `close()` does.
                Err(Outcome::Raise(error)) if error.is_instance_of::<PyGeneratorExit>(py) => {
                    self.cancel_deferred(py);
                    return Outcome::Raise(error);
                }
                Err(Outcome::Raise(error)) if self.has_deferred() => match self.begin_join(py, error) {
                    Ok(awaitable) => awaitable,
                    Err(outcome) => return outcome,
                },
                Err(outcome) => return outcome,
            };
            // `await awaitable`: delegate to its iterator (`__await__()` failing is an error
            // of the awaited value; a value already done returns at once).
            let iter = match await_iter(awaitable.bind(py)) {
                Ok(iter) => iter,
                Err(e) => {
                    event = Event::Awaited(Err(e));
                    continue;
                }
            };
            match delegate(py, &iter, Input::Send(py.None())) {
                Ok(y) => {
                    self.inner = Some(iter.unbind());
                    return Outcome::Yield(y);
                }
                Err(result) => event = Event::Awaited(result),
            }
        }
    }

    /// Runs the VM on an event: the next value to await, or the end.
    fn vm_event(&mut self, py: Python<'_>, event: Event) -> Result<Py<PyAny>, Outcome> {
        let result = match event {
            Event::Start => self.drive(py, None),
            Event::Awaited(Ok(value)) => match self.st.as_mut().map(|st| st.resume_with::<PyErr>(value)) {
                Some(Ok(())) => self.drive(py, None),
                Some(Err(e)) => Err(vm_error(py, e)),
                None => Err(state_missing()),
            },
            Event::Awaited(Err(error)) => self.drive(py, Some(error)),
        };
        match result {
            Ok(Some(value)) => Ok(value),
            Ok(None) => self.begin_fill(py),
            Err(e) => Err(Outcome::Raise(e)),
        }
    }

    /// The VM finished: what to await for the placeholders' tasks, or the result.
    fn begin_fill(&mut self, py: Python<'_>) -> Result<Py<PyAny>, Outcome> {
        let entries = self.render.as_mut().map(|r| std::mem::take(&mut r.deferred)).unwrap_or_default();
        if entries.is_empty() {
            return Err(self.finish(py));
        }
        let filled = entries.iter().map(|_| None).collect();
        self.phase = Phase::Fill { entries, filled };
        self.fill_done(py)
    }

    /// What was awaited for the placeholders' tasks ended: what to await next, or the result.
    fn fill_event(&mut self, py: Python<'_>, event: Event) -> Result<Py<PyAny>, Outcome> {
        match event {
            Event::Start => Err(Outcome::Raise(PyRuntimeError::new_err("render restarted"))),
            // A task's own error, however it arrived (an event loop's task throws the error of
            // the task it waited for into the render; a task already failed raises it when
            // awaited): read from the task, so it is reported with its expression.
            Event::Awaited(Err(error)) if self.is_task_error(py, &error) => self.fill_done(py),
            // The wait itself interrupted (the render's task cancelled), an exception thrown
            // in, or the wait failing with every task still pending (a driver that resumed the
            // render before its task was done: awaiting the task again would fail the same
            // way, forever). Raised as it is; the tasks are then cancelled and joined.
            Event::Awaited(Err(error)) => Err(Outcome::Raise(error)),
            Event::Awaited(Ok(_)) => self.fill_done(py),
        }
    }

    /// Whether `error` is the error a placeholder's task ended with (the exception object
    /// itself, as asyncio hands it on), for a task whose result is not taken yet.
    fn is_task_error(&self, py: Python<'_>, error: &PyErr) -> bool {
        let Phase::Fill { entries, filled } = &self.phase else { return false };
        if !error.is_instance_of::<PyException>(py) {
            return false;
        }
        entries.iter().zip(filled).filter(|(_, text)| text.is_none()).any(|(entry, _)| {
            let task = entry.task.bind(py);
            let failed = || -> PyResult<bool> {
                if !task.call_method0(intern!(py, "done"))?.is_truthy()?
                    || task.call_method0(intern!(py, "cancelled"))?.is_truthy()?
                {
                    return Ok(false);
                }
                Ok(task.call_method0(intern!(py, "exception"))?.is(error.value(py)))
            };
            failed().unwrap_or(false)
        })
    }

    /// Takes the text of each task done, in document order (the first failed one's error ends
    /// the render), then returns what to await for the rest: the one task left, or
    /// `wait_first_failure(rest)`. Once all are done, the result.
    fn fill_done(&mut self, py: Python<'_>) -> Result<Py<PyAny>, Outcome> {
        let count = match &self.phase {
            Phase::Fill { entries, .. } => entries.len(),
            _ => return Err(Outcome::Raise(PyRuntimeError::new_err("not filling placeholders"))),
        };
        let mut pending = Vec::new();
        for index in 0..count {
            let Phase::Fill { entries, filled } = &self.phase else { break };
            if filled[index].is_some() {
                continue;
            }
            let task = entries[index].task.bind(py).clone();
            let done = task.call_method0(intern!(py, "done")).and_then(|d| d.is_truthy());
            let text = match done {
                Ok(false) => {
                    pending.push(task);
                    continue;
                }
                Ok(true) => match task.call_method0(intern!(py, "result")) {
                    Ok(value) => self.convert(py, index, &value),
                    Err(error) => Err(error),
                },
                Err(error) => Err(error),
            };
            match text {
                Ok(text) => {
                    if let Phase::Fill { filled, .. } = &mut self.phase {
                        filled[index] = Some(text);
                    }
                }
                Err(error) => return Err(Outcome::Raise(self.fill_error(py, index, error))),
            }
        }
        match pending.len() {
            0 => {}
            1 => return Ok(pending.swap_remove(0).unbind()),
            _ => {
                return crate::deferred::wait_first_failure(py, pending).map(Bound::unbind).map_err(Outcome::Raise);
            }
        }
        let Phase::Fill { entries, filled } = &mut self.phase else {
            return Err(Outcome::Raise(PyRuntimeError::new_err("not filling placeholders")));
        };
        let mut filled: Vec<(u64, Vec<u8>, bool)> = entries
            .iter()
            .zip(std::mem::take(filled))
            .filter_map(|(entry, text)| text.map(|(bytes, surrogates)| (entry.id, bytes, surrogates)))
            .collect();
        let nonce = self.render.as_ref().map_or(0, SavedRender::nonce);
        let Some(st) = self.st.as_mut() else { return Err(Outcome::Raise(state_missing())) };
        if let Err(message) = crate::deferred::fill(&mut st.out, nonce, &mut filled) {
            return Err(Outcome::Raise(crate::errors::internal_error(py, message)));
        }
        self.phase = Phase::Vm;
        Err(self.finish(py))
    }

    /// A placeholder's text: a partial's output as it is, a value converted for its position
    /// in the frame context it was deferred from.
    fn convert(&mut self, py: Python<'_>, index: usize, value: &Bound<'_, PyAny>) -> PyResult<(Vec<u8>, bool)> {
        let Phase::Fill { entries, .. } = &self.phase else { return Err(PyRuntimeError::new_err("not filling")) };
        let Some(entry) = entries.get(index) else { return Err(PyRuntimeError::new_err("placeholder out of range")) };
        let site = match &entry.kind {
            DeferKind::Partial => return crate::deferred::text_bytes(value),
            DeferKind::Value(site) => site,
        };
        // `structure:` / `markdown:` of the call: its conversion first.
        let converted = match &site.convert {
            Some(convert) => Some(convert.bind(py).call1((value,))?),
            None => None,
        };
        let value = converted.as_ref().unwrap_or(value);
        let saved = self.render.take().ok_or_else(state_missing)?;
        let render = RenderCtx::restore(saved, py);
        let frame = site.frame.bind(py);
        let scope = site.scope.bind(py).clone();
        let mut out = Output::default();
        let result = crate::convert::emit(
            &Cx { scope: &scope, render: &render, frame: &frame },
            value,
            site.esc,
            site.stage,
            &mut out,
        );
        drop(frame);
        self.render = Some(render.save());
        result?;
        let surrogates = out.has_surrogates();
        Ok((out.as_bytes().to_vec(), surrogates))
    }

    /// The error a placeholder's task (or its conversion) raised, as the render raises it: a
    /// partial's is already its render's; a value's is recorded where the value was written.
    fn fill_error(&mut self, py: Python<'_>, index: usize, error: PyErr) -> PyErr {
        let Phase::Fill { entries, .. } = &self.phase else { return error };
        let Some(DeferKind::Value(site)) = entries.get(index).map(|e| &e.kind) else { return error };
        if !error.is_instance_of::<PyException>(py) {
            return error;
        }
        let Some(saved) = self.render.take() else { return error };
        let render = RenderCtx::restore(saved, py);
        let _ = record_error(py, render.rcontext(py), site.program.get(), site.token, &error);
        let error = render_error(error, self.scope.bind(py), &render);
        self.render = Some(render.save());
        error
    }

    /// The tasks started for placeholders and not yet awaited.
    fn take_deferred(&mut self) -> Vec<Deferred> {
        let mut entries = self.render.as_mut().map(|r| std::mem::take(&mut r.deferred)).unwrap_or_default();
        if let Phase::Fill { entries: fill, filled } = &mut self.phase {
            let rest = std::mem::take(fill);
            let done = std::mem::take(filled);
            entries.extend(rest.into_iter().zip(done).filter(|(_, text)| text.is_none()).map(|(entry, _)| entry));
        }
        entries
    }

    /// Cancels the tasks started for placeholders (the render was closed or dropped: nothing
    /// can be awaited any more).
    fn cancel_deferred(&mut self, py: Python<'_>) {
        crate::deferred::cancel_all(py, &self.take_deferred());
    }

    /// The render failed with `error`: cancels the tasks it started and returns what awaits
    /// them, after which `error` is raised (or, if they cannot be awaited, `error` at once).
    fn begin_join(&mut self, py: Python<'_>, error: PyErr) -> Result<Py<PyAny>, Outcome> {
        let entries = self.take_deferred();
        crate::deferred::cancel_all(py, &entries);
        match crate::deferred::join(py, &entries) {
            Ok(gather) => {
                self.phase = Phase::Joining { error: Some(error.into_value(py)) };
                Ok(gather.unbind())
            }
            Err(_) => Err(Outcome::Raise(error)),
        }
    }

    fn has_deferred(&self) -> bool {
        self.render.as_ref().is_some_and(|r| !r.deferred.is_empty())
            || matches!(&self.phase, Phase::Fill { entries, .. } if !entries.is_empty())
    }

    /// Runs the VM (or raises `error` at the suspended instruction): `Some(value)` suspended
    /// on `value`, `None` finished.
    fn drive(&mut self, py: Python<'_>, error: Option<PyErr>) -> PyResult<Option<Py<PyAny>>> {
        crate::errors::render_room()?;
        let saved = self.render.take().ok_or_else(state_missing)?;
        let mut st = self.st.take().ok_or_else(state_missing)?;
        let render = RenderCtx::restore(saved, py);
        let program = self.program.bind(py).clone();
        let scope = self.scope.bind(py).clone();
        let result = catch_panics(py, || {
            let mut rt = PyRuntime::<true>::new(&render, program.clone(), scope.clone());
            let done = match error {
                Some(e) => throw(&mut st, &mut rt, e),
                None => run(&mut st, &mut rt),
            };
            match done {
                Ok(Done::Finished) => Ok(None),
                Ok(Done::Suspended(v)) => Ok(Some(v)),
                // Cancellation and other non-`Exception`s pass through unformatted.
                Err(VmError::Runtime(e)) if !e.is_instance_of::<PyException>(py) => Err(e),
                Err(VmError::Runtime(e)) => Err(render_error(e, &scope, &render)),
                Err(e) => Err(vm_error(py, e)),
            }
        });
        self.st = Some(st);
        self.render = Some(render.save());
        result
    }

    fn finish(&mut self, py: Python<'_>) -> Outcome {
        let Some(st) = self.st.as_ref() else { return Outcome::Raise(state_missing()) };
        self.program.get().core.record_size(st.out.len());
        match output(py, &st.out, self.as_bytes) {
            Ok(text) => {
                self.returned = true;
                Outcome::Return(text.unbind())
            }
            Err(e) => Outcome::Raise(e),
        }
    }

    /// Ends the render: closes the value being awaited. (Dropping it drops the rest.)
    pub(crate) fn close(mut self: Box<Self>, py: Python<'_>) -> PyResult<()> {
        let _guard = self.request_guard(py);
        self.cancel_deferred(py);
        if let Some(inner) = &self.inner
            && let Ok(close) = inner.bind(py).getattr(intern!(py, "close"))
        {
            close.call0()?;
        }
        Ok(())
    }

    pub(crate) fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        // `st` is `None` only while `drive` runs the VM, and PyO3 skips `__traverse__` then (the
        // object is mutably borrowed).
        if let Some(st) = &self.st {
            let mut result = Ok(());
            st.for_each_value(|v| {
                if result.is_ok() {
                    result = visit.call(v);
                }
            });
            result?;
        }
        if let Some(render) = &self.render {
            render.traverse(visit)?;
        }
        visit.call(&self.program)?;
        visit.call(&self.scope)?;
        if let Some(inner) = &self.inner {
            visit.call(inner)?;
        }
        match &self.phase {
            Phase::Fill { entries, .. } => {
                for entry in entries {
                    entry.traverse(visit)?;
                }
            }
            Phase::Joining { error: Some(error) } => visit.call(error)?,
            Phase::Vm | Phase::Joining { error: None } => {}
        }
        Ok(())
    }
}

impl Drop for Running {
    /// A render dropped before it ended leaves no task running (not attempted while the
    /// interpreter shuts down).
    fn drop(&mut self) {
        let close_args = self.owns_args && !self.returned;
        if self.has_deferred() || close_args {
            Python::try_attach(|py| {
                self.cancel_deferred(py);
                if close_args {
                    close_unstarted(py, self.scope.bind(py));
                }
            });
        }
    }
}

/// The error a render raises once the tasks it cancelled are done: its own, unless the join
/// itself was interrupted by something that is not an `Exception` (the render's task
/// cancelled, a `KeyboardInterrupt`) or by any exception thrown in (`throw()`). That passes
/// through, with the render's error as its context: `asyncio.timeout`, `TaskGroup` and a
/// client disconnect rely on the `CancelledError` coming back, and a coroutine raises a thrown
/// exception where it waits.
fn joined(py: Python<'_>, error: Option<Py<PyBaseException>>, event: Event, thrown: bool) -> PyErr {
    let error = error.map(|e| PyErr::from_value(e.into_bound(py).into_any()));
    if let Event::Awaited(Err(interrupt)) = event
        && (thrown || !interrupt.is_instance_of::<PyException>(py))
    {
        if let Some(error) = error
            && interrupt.value(py).getattr(intern!(py, "__context__")).is_ok_and(|c| c.is_none())
        {
            interrupt.set_context(py, Some(error));
        }
        return interrupt;
    }
    error.unwrap_or_else(|| PyRuntimeError::new_err("render error missing"))
}
