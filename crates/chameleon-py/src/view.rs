//! Renders for a web framework that hands its request to the templates
//! (`chameleon_rs.kitewing`): `render_view`, and the request that is current on a thread while
//! one runs.

use std::cell::RefCell;

use pyo3::exceptions::PyTypeError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use chameleon_core::Output;

use crate::awaitable::RenderAwaitable;
use crate::objects::output_str;
use crate::program::{Page, page, render_in};
use crate::render::Model;

/// What a render for a web framework adds to a page render: the request, the output as UTF-8
/// `bytes`, and (synchronous) the refusal of awaitable values.
#[derive(Default)]
pub(crate) struct View<'py> {
    pub(crate) req: Option<Bound<'py, PyAny>>,
    pub(crate) as_bytes: bool,
    pub(crate) refuse_awaitables: bool,
}

/// A page render for a web framework: `render_page(template, 'utf-8', model)` with `req` added
/// to the page's scope, and given to every native partial frame of the render (see
/// [`RenderCtx::req`](crate::render::RenderCtx::req)). `model` itself is never written to: the
/// scope is a copy of it, as for any page render. `run_async`: a [`RenderAwaitable`], as
/// `render_page_async` (with `concurrent`); otherwise the result, and `refuse_awaitables` makes
/// an awaitable value raise `TypeError` where the template uses it. `as_bytes`: the output as
/// UTF-8 `bytes` (lone surrogates raise `UnicodeEncodeError`), never building the `str`.
#[pyfunction]
#[pyo3(signature = (template, model, req = None, *, run_async = false, concurrent = false, as_bytes = false, refuse_awaitables = false))]
#[allow(clippy::fn_params_excessive_bools)] // the Python keyword arguments
pub(crate) fn render_view<'py>(
    template: &Bound<'py, PyAny>,
    model: &Bound<'py, PyDict>,
    req: Option<Bound<'py, PyAny>>,
    run_async: bool,
    concurrent: bool,
    as_bytes: bool,
    refuse_awaitables: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let py = template.py();
    let encoding = Some(intern!(py, "utf-8").clone().into_any());
    let view = View { req: req.filter(|r| !r.is_none()), as_bytes, refuse_awaitables: refuse_awaitables && !run_async };
    match page(template, encoding, model, view.req.as_ref())? {
        Page::Protocol(_) if run_async || view.as_bytes || view.req.is_some() => Err(PyTypeError::new_err(
            "render_view: a template with a render function of its own (Chameleon's protocol) renders as a str, \
             synchronously and without the request",
        )),
        Page::Protocol(result) => Ok(result),
        Page::Native { program, scope, defaults, builtins, model } => {
            let model = model.map(|initial| Model { initial, added: None });
            if run_async {
                let awaitable =
                    RenderAwaitable::start(&program, &scope, Some(defaults), Some(builtins), model, concurrent, false)?
                        .with_view(&view);
                Ok(Bound::new(py, awaitable)?.into_any())
            } else {
                render_in(&program, &scope, Some(defaults), Some(builtins), model, false, &view)
            }
        }
    }
}

thread_local! {
    /// The requests of the renders running on this thread, innermost last ([`RequestGuard`]).
    /// `None`: a render without one, inside a render that has one.
    static REQUESTS: RefCell<Vec<Option<Py<PyAny>>>> = const { RefCell::new(Vec::new()) };
}

/// While a render runs (a synchronous render, or one step of an asynchronous one, with what it
/// awaits), its request is the thread's current one: `render_partial(...)` called as Python from
/// its expressions (not a native frame) reads it with `current_request()`. A render without a
/// request hides an outer render's: an email rendered by a helper of a page has no `req`.
pub(crate) struct RequestGuard(bool);

impl RequestGuard {
    pub(crate) fn push(req: Option<&Bound<'_, PyAny>>) -> Self {
        REQUESTS.with(|r| {
            // Nothing to hide: what a render outside a web framework's pays is this check.
            if req.is_none() && r.borrow().is_empty() {
                return Self(false);
            }
            r.borrow_mut().push(req.map(|req| req.clone().unbind()));
            Self(true)
        })
    }
}

impl Drop for RequestGuard {
    fn drop(&mut self) {
        if self.0 {
            // Always dropped while attached (inside the render's call), so the reference is
            // released here. Renders on one thread nest, so this is the guard's own request
            // (unless a synchronous render switches greenlets: `chameleon_rs.kitewing` says so).
            let popped = REQUESTS.with(|r| r.borrow_mut().pop());
            debug_assert!(popped.is_some(), "a request guard popped an empty stack");
            drop(popped);
        }
    }
}

/// The request of the innermost render running on this thread (see [`RequestGuard`]), or `None`.
#[pyfunction]
pub(crate) fn current_request(py: Python<'_>) -> Option<Py<PyAny>> {
    REQUESTS.with(|r| r.borrow().last().and_then(|req| req.as_ref().map(|req| req.clone_ref(py))))
}

/// `render_partial(..., req=...)` in a render that has a request: every partial sees that one
/// as `req` already.
pub(crate) fn req_refused() -> PyErr {
    PyTypeError::new_err(
        "render_partial() got req=: every partial of this render already sees the request as `req`; \
         pass the value under another name",
    )
}

/// The render's output: a `str` ([`output_str`]), or with `as_bytes` the UTF-8 `bytes`
/// ([`output_bytes`]).
pub(crate) fn output<'py>(py: Python<'py>, out: &Output, as_bytes: bool) -> PyResult<Bound<'py, PyAny>> {
    if as_bytes { Ok(output_bytes(py, out)?.into_any()) } else { Ok(output_str(py, out)?.into_any()) }
}

/// The output as UTF-8 `bytes`, copied once from the buffer. A buffer with lone surrogates has
/// no UTF-8 form: `UnicodeEncodeError`, the error encoding its `str` would raise (built that
/// way, off the hot path, so the error names the surrogate's position).
fn output_bytes<'py>(py: Python<'py>, out: &Output) -> PyResult<Bound<'py, PyBytes>> {
    if out.has_surrogates() {
        let text = output_str(py, out)?;
        let encoded = text.call_method1(intern!(py, "encode"), (intern!(py, "utf-8"),))?;
        return Ok(encoded.cast_into::<PyBytes>()?);
    }
    Ok(PyBytes::new(py, out.as_bytes()))
}
