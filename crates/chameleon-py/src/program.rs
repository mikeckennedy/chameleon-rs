//! The native `Program` (D7): a compiled template plus its expression table.

use std::sync::Arc;

use pyo3::exceptions::{PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyDict, PyList, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit, intern};

use chameleon_core::{Done, ErrorSite, Mode, Options, Output, VmError, VmState, run};

use crate::awaitable::RenderAwaitable;
use crate::compiler::{Config, PyExprCompiler, TokenSpan};
use crate::errors::{catch_panics, compile_error_mapped, internal_error, vm_error};
use crate::expr::{Model, RenderCtx, Site};
use crate::runtime::PyRuntime;
use crate::scope::Scope;

/// The object `default` evaluates to inside `tal:content` and dynamic attributes.
#[pyclass(frozen, module = "chameleon_rs._native")]
pub(crate) struct DefaultMarker;

#[pymethods]
impl DefaultMarker {
    #[allow(clippy::unused_self)] // Python's protocol method takes self
    fn __repr__(&self) -> &'static str {
        // Chameleon's `DEFAULT_MARKER` (an `ImportableMarker` named `DEFAULT`): its `str()` is
        // what a template writes when the marker is converted as an ordinary object.
        "<DEFAULT>"
    }

    /// Chameleon's marker is an `ImportableMarker` named `DEFAULT_MARKER` (it shows in a
    /// render error's arguments through `value_repr`).
    #[getter]
    #[allow(clippy::unused_self)] // a Python attribute
    fn __name__(&self) -> &'static str {
        "DEFAULT_MARKER"
    }
}

static MARKER: PyOnceLock<Py<DefaultMarker>> = PyOnceLock::new();

pub(crate) fn marker(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
    Ok(MARKER.get_or_try_init(py, || Py::new(py, DefaultMarker))?.bind(py).clone().into_any())
}

/// A fresh `chameleon_rs.tal.RepeatDict({})`, as `PageTemplate.render` provides.
pub(crate) fn new_repeat_dict(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
    crate::repeat::RepeatDict::empty(py)
}

/// An immutable compiled template. Frozen, so it is `Sync` and can be shared by threads
/// (free-threaded Python) and by partial frames.
#[pyclass(frozen, module = "chameleon_rs._native")]
pub(crate) struct Program {
    pub(crate) core: Arc<chameleon_core::Program>,
    pub(crate) exprs: Vec<Site>,
    /// The core program's names, interned, indexed by `NameId`.
    pub(crate) names: Vec<Py<PyString>>,
    /// Whether a render of this program needs the scope a Python render would give it (the
    /// render defaults and `repeat`): the program names `econtext`, `rcontext` or a default
    /// (`target_language`, `__translate`, ...), has expressions whose names are unknown, or
    /// calls macros (whose code may). Otherwise its scope holds just the model (and `repeat`,
    /// see [`Program::needs_repeat`]), the defaults are read from the render or the unit, and
    /// an error's `econtext` is completed when it is formatted. (Copying the defaults in takes
    /// the shared defaults dict's lock on free-threaded Python, once per page or partial.)
    pub(crate) full_scope: bool,
    /// Whether the scope needs a fresh `repeat`: the whole scope, a loop, or a mention of
    /// `repeat`.
    pub(crate) needs_repeat: bool,
    /// The scope key of each slot name the program uses (`__slot_<name>`), interned once.
    slot_keys: Vec<(Box<str>, Py<PyString>)>,
    pub(crate) token_table: Vec<TokenSpan>,
    /// The (normalized) source and filename, for error positions.
    source: Box<str>,
    pub(crate) filename: Py<PyString>,
    /// The object `default` evaluates to (the template's `default_marker`).
    pub(crate) marker: Py<PyAny>,
}

impl Program {
    /// An error token's text, line and column: Chameleon's `__tokens[__token]`, the source
    /// re-sliced at the token's code-point position for its length.
    /// The error token for an error the VM reports at `at` (Chameleon's `__token`): a nested
    /// token set while the last expression ran, else that expression's own token; an
    /// expression whose source has no position sets none, so then the one before counts.
    pub(crate) fn token_at(&self, at: ErrorSite, nested: (u32, u32)) -> u32 {
        for expr in [at.last, at.previous].into_iter().flatten() {
            if nested.0 == expr.0.wrapping_add(1) && nested.1 != 0 {
                return nested.1;
            }
            match self.exprs.get(expr.0 as usize) {
                Some(site) if site.token != 0 => return site.token,
                _ => {}
            }
        }
        0
    }

    /// The scope key of slot `name` (`__slot_<name>`), if the program uses that slot.
    pub(crate) fn slot_key(&self, name: &str) -> Option<&Py<PyString>> {
        self.slot_keys.iter().find(|(n, _)| **n == *name).map(|(_, key)| key)
    }

    pub(crate) fn token_info(&self, token: u32) -> Option<(&str, usize, usize)> {
        let span = self.token_table.get((token as usize).checked_sub(1)?)?;
        let text = self.source.get(span.start as usize..span.end as usize).unwrap_or_default();
        Some((text, span.line as usize, span.column as usize))
    }
}

#[pymethods]
impl Program {
    /// Compiles `source`. The keywords are Chameleon's template-level settings that change
    /// the program (see [`options`]), plus the expression configuration: `expression_types`
    /// (what `chameleon_rs.tales.native_types` returns), `default_expression`, `builtins`
    /// (the template builtins' names) and `fast_path` (`False` sends every Python expression
    /// to the fallback, for measurements).
    #[new]
    #[pyo3(signature = (
        source, filename = "<string>", *, expression_types = None, default_expression = None, builtins = None,
        fast_path = true, default_marker = None, token_lengths = None, surrogate_base = None, **options
    ))]
    #[allow(clippy::too_many_arguments)] // Python keyword arguments
    fn new(
        py: Python<'_>,
        source: &str,
        filename: &str,
        expression_types: Option<&Bound<'_, PyAny>>,
        default_expression: Option<String>,
        builtins: Option<Vec<String>>,
        fast_path: bool,
        default_marker: Option<Bound<'_, PyAny>>,
        token_lengths: Option<Vec<usize>>,
        surrogate_base: Option<u32>,
        options: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        if surrogate_base.is_some_and(|b| !chameleon_core::surrogates::is_block(b)) {
            return Err(pyo3::exceptions::PyValueError::new_err("surrogate_base is not a private-use block"));
        }
        let mut options = self::options(options)?;
        options.surrogate_base = surrogate_base;
        let mut config = Config::page_template();
        if let Some(types) = expression_types {
            config.set_types(types)?;
        }
        if let Some(default) = default_expression {
            config.default_type = default;
        }
        if let Some(builtins) = builtins {
            config.template_builtins = builtins;
        }
        config.fast_path = fast_path;
        let marker = match default_marker {
            Some(m) => m,
            None => marker(py)?,
        };
        let tokens = token_lengths.map(|lengths| crate::elements::spans_from_lengths(source, &lengths)).transpose()?;
        catch_panics(py, || {
            let mut compiler = PyExprCompiler::new(py, marker.clone(), config, source, filename)?;
            compiler.surrogate_base = surrogate_base;
            let mut core = chameleon_core::compile_tokens(source, tokens, &mut compiler, &options)
                .map_err(|e| compile_error_mapped(py, e, source, filename, surrogate_base))?;
            if let Some(base) = surrogate_base {
                core.set_surrogate_base(base);
            }
            let names = core.names().iter().map(|n| crate::convert::intern(py, n).unbind()).collect();
            let mut slot_keys: Vec<(Box<str>, Py<PyString>)> = Vec::new();
            for name in core.slot_names() {
                if !slot_keys.iter().any(|(n, _)| **n == *name) {
                    let key = crate::convert::source_str(py, &format!("__slot_{name}"), surrogate_base)?;
                    // Interned unless it holds lone surrogates (a `str` Rust cannot borrow).
                    let key = match key.to_str() {
                        Ok(text) => crate::convert::intern(py, text),
                        Err(_) => key,
                    };
                    slot_keys.push((name.into(), key.unbind()));
                }
            }
            let full_scope = compiler.mentions.scope
                || compiler.free.iter().any(|f| matches!(f, chameleon_core::FreeVars::Dynamic))
                || core.ops().iter().any(|op| matches!(op, chameleon_core::Op::UseMacro { .. }));
            let needs_repeat = full_scope
                || compiler.mentions.repeat
                || core.ops().iter().any(|op| matches!(op, chameleon_core::Op::LoopStart { .. }));
            Ok(Self {
                full_scope,
                needs_repeat,
                slot_keys,
                core: Arc::new(core),
                exprs: compiler
                    .exprs
                    .into_iter()
                    .zip(compiler.tokens)
                    .zip(compiler.has_nested)
                    .map(|((expr, token), nested)| Site { depth: expr.depth(), expr, token, nested })
                    .collect(),
                names,
                token_table: compiler.token_table,
                source: source.into(),
                filename: PyString::new(py, filename).unbind(),
                marker: marker.unbind(),
            })
        })
    }

    /// Renders with `variables` as the scope. `defaults` holds the template's
    /// `__translate`/`__decode`/... for frames whose scope lacks them; `builtins` the template
    /// builtins' values (`template`, `macros`, `nothing`, `render_partial`, ...).
    #[pyo3(signature = (variables, defaults = None, builtins = None))]
    fn render<'py>(
        slf: &Bound<'py, Self>,
        variables: &Bound<'py, PyDict>,
        defaults: Option<Bound<'py, PyDict>>,
        builtins: Option<Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyString>> {
        let py = slf.py();
        let scope = Scope::new_root(py, variables)?;
        render_in(slf, &scope, defaults, builtins, None, false, &View::default())?
            .cast_into::<PyString>()
            .map_err(Into::into)
    }

    /// Renders with `scope` itself as the scope, so names the template assigns stay in it
    /// (`ExpressionEvaluator` evaluates in the caller's scope, as Chameleon does).
    #[pyo3(signature = (scope, builtins = None))]
    fn render_scope<'py>(
        slf: &Bound<'py, Self>,
        scope: &Bound<'py, Scope>,
        builtins: Option<Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyString>> {
        render_in(slf, scope, None, builtins, None, true, &View::default())?.cast_into::<PyString>().map_err(Into::into)
    }

    /// The templates this program names by a literal path: `(kind, path)` pairs, `"partial"`
    /// for `render_partial('path', ...)` and `"load"` for `load: path`, each once, in the order
    /// of the expressions. What a framework compiles ahead of the first request
    /// (`chameleon_rs.kitewing`'s `start`); a path computed at render time is not listed.
    fn literal_paths(&self, py: Python<'_>) -> Vec<(&'static str, String)> {
        let mut out = Vec::new();
        for site in &self.exprs {
            site.expr.literal_paths(py, &mut out);
        }
        out
    }

    /// A readable listing of the bytecode.
    fn dump(&self) -> String {
        self.core.dump()
    }

    /// The macros' names as Chameleon's `Macros.names` lists them: the mangled function
    /// names (`render_<name>` without the prefix), each once, in definition order.
    #[getter]
    fn macro_names(&self) -> Vec<String> {
        let mut names: Vec<String> = Vec::new();
        for m in self.core.macros() {
            if !names.iter().any(|n| **n == *m.mangled) {
                names.push(m.mangled.to_string());
            }
        }
        names
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for site in &self.exprs {
            site.expr.traverse(&visit)?;
        }
        for n in &self.names {
            visit.call(n)?;
        }
        for (_, key) in &self.slot_keys {
            visit.call(key)?;
        }
        visit.call(&self.filename)?;
        visit.call(&self.marker)
    }
}

/// `PageTemplate.render(encoding, **kw)` (`chameleon_rs.template`) in one native call: the
/// same steps in the same order, without the Python frame's bytecode, the `setdefault` loop
/// and the intermediate dict:
///
/// ```python
/// translate = kw.get('translate')
/// if encoding is None and translate is None:
///     key = (self.translate, self.encoding, self.on_error_handler)
///     state = self._defaults_state
///     if state is None or not all(a is b for a, b in zip(key, state[0])):  # identity
///         state = self._defaults_state = (key, self._render_defaults(None, None))
///     defaults = state[1]
/// else:
///     defaults = self._encoded_defaults(encoding, translate)
/// self.cook_check()
/// if '_render' in self.__dict__:
///     return self._render_protocol(kw, defaults)
/// program, builtins = self._compiled
/// scope = Scope(kw); scope.setdefault(...) for each default; scope['repeat'] = RepeatDict({})
/// return program.render(...)
/// ```
#[pyfunction]
pub(crate) fn render_page<'py>(
    template: &Bound<'py, PyAny>,
    encoding: Option<Bound<'py, PyAny>>,
    kw: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyAny>> {
    match page(template, encoding, kw, None)? {
        Page::Protocol(result) => Ok(result),
        Page::Native { program, scope, defaults, builtins, model } => {
            let model = model.map(|initial| Model { initial, added: None });
            render_in(&program, &scope, Some(defaults), Some(builtins), model, false, &View::default())
        }
    }
}

/// What a render for a web framework adds to a page render (`render_view`): the request, the
/// output as UTF-8 `bytes`, and (synchronous) the refusal of awaitable values.
#[derive(Default)]
pub(crate) struct View<'py> {
    pub(crate) req: Option<Bound<'py, PyAny>>,
    pub(crate) as_bytes: bool,
    pub(crate) refuse_awaitables: bool,
}

/// A page render for a web framework (`chameleon_rs.kitewing`): `render_page(template, 'utf-8',
/// model)` with `req` added to the page's scope (and given to every native partial frame of
/// the render, see [`RenderCtx::req`]); `model` itself is never written to (the scope is a copy
/// of it, as for any page render). `run_async`: a [`RenderAwaitable`], as `render_page_async`
/// (with `concurrent`); otherwise the result, and `refuse_awaitables` makes an awaitable value
/// raise `TypeError` where the template uses it. `as_bytes`: the output as UTF-8 `bytes`
/// (lone surrogates raise `UnicodeEncodeError`), never building the `str`.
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
    let req = req.filter(|r| !r.is_none());
    let encoding = Some(intern!(py, "utf-8").clone().into_any());
    let view = View { req, as_bytes, refuse_awaitables: refuse_awaitables && !run_async };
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
    static REQUESTS: std::cell::RefCell<Vec<Py<PyAny>>> = const { std::cell::RefCell::new(Vec::new()) };
}

/// While a render with a request runs (a synchronous render, or one step of an asynchronous
/// one), its request is the thread's current one: `render_partial(...)` called as Python from
/// its expressions (not a native frame) reads it with `current_request()`.
pub(crate) struct RequestGuard(bool);

impl RequestGuard {
    pub(crate) fn push(req: Option<&Bound<'_, PyAny>>) -> Self {
        match req {
            Some(req) => {
                REQUESTS.with(|r| r.borrow_mut().push(req.clone().unbind()));
                Self(true)
            }
            None => Self(false),
        }
    }
}

impl Drop for RequestGuard {
    fn drop(&mut self) {
        if self.0 {
            // Always dropped while attached (inside the render's call), so the reference is
            // released here. Renders on one thread nest, so this is the guard's own request.
            let popped = REQUESTS.with(|r| r.borrow_mut().pop());
            debug_assert!(popped.is_some(), "a request guard popped an empty stack");
            drop(popped);
        }
    }
}

/// The request of the innermost render with one running on this thread (see
/// [`RequestGuard`]), or `None`.
#[pyfunction]
pub(crate) fn current_request(py: Python<'_>) -> Option<Py<PyAny>> {
    REQUESTS.with(|r| r.borrow().last().map(|req| req.clone_ref(py)))
}

/// `render_page`'s asynchronous counterpart (`PageTemplate.render_async`, D9): the same setup,
/// then a [`RenderAwaitable`] instead of the render, or, for an instance with a render
/// function of its own (Chameleon's protocol, synchronous), the rendered `str`.
/// `concurrent`: native partials called with an awaitable argument render concurrently
/// (`crate::deferred`).
#[pyfunction]
#[pyo3(signature = (template, encoding, kw, concurrent = false))]
pub(crate) fn render_page_async<'py>(
    template: &Bound<'py, PyAny>,
    encoding: Option<Bound<'py, PyAny>>,
    kw: &Bound<'py, PyDict>,
    concurrent: bool,
) -> PyResult<Bound<'py, PyAny>> {
    match page(template, encoding, kw, None)? {
        Page::Protocol(result) => Ok(result),
        Page::Native { program, scope, defaults, builtins, model } => {
            let model = model.map(|initial| Model { initial, added: None });
            let awaitable =
                RenderAwaitable::start(&program, &scope, Some(defaults), Some(builtins), model, concurrent, false)?;
            Ok(Bound::new(template.py(), awaitable)?.into_any())
        }
    }
}

/// A page render, set up ([`page`]).
enum Page<'py> {
    /// Rendered by `_render_protocol`.
    Protocol(Bound<'py, PyAny>),
    Native {
        program: Bound<'py, Program>,
        scope: Bound<'py, Scope>,
        defaults: Bound<'py, PyDict>,
        builtins: Bound<'py, PyDict>,
        /// The scope was not given the defaults: the number of keys of the model.
        model: Option<usize>,
    },
}

/// The steps of `render_page` before the render itself. `req`: added to the scope as `req`,
/// after the model (`render_view`).
fn page<'py>(
    template: &Bound<'py, PyAny>,
    encoding: Option<Bound<'py, PyAny>>,
    kw: &Bound<'py, PyDict>,
    req: Option<&Bound<'py, PyAny>>,
) -> PyResult<Page<'py>> {
    let py = template.py();
    let translate = kw.get_item(intern!(py, "translate"))?.filter(|t| !t.is_none());
    let encoding = encoding.filter(|e| !e.is_none());
    let defaults = if encoding.is_none() && translate.is_none() {
        let key = PyTuple::new(
            py,
            [
                template.getattr(intern!(py, "translate"))?,
                template.getattr(intern!(py, "encoding"))?,
                template.getattr(intern!(py, "on_error_handler"))?,
            ],
        )?;
        // One attribute, `(key, defaults)`: threads rendering at once never pair one's key with
        // another's defaults. By identity: equal but distinct translators (one per language)
        // are different.
        let state = template.getattr(intern!(py, "_defaults_state"))?;
        let cached = state.cast::<PyTuple>().ok().filter(|state| state.len() == 2).and_then(|state| {
            let old = state.get_item(0).ok()?;
            let old = old.cast::<PyTuple>().ok()?;
            let same = old.len() == key.len() && old.iter().zip(key.iter()).all(|(a, b)| a.is(&b));
            if same { state.get_item(1).ok() } else { None }
        });
        if let Some(defaults) = cached {
            defaults
        } else {
            let defaults = template.call_method1(intern!(py, "_render_defaults"), (py.None(), py.None()))?;
            template.setattr(intern!(py, "_defaults_state"), (key, &defaults))?;
            defaults
        }
    } else {
        template.call_method1(intern!(py, "_encoded_defaults"), (encoding, translate))?
    };
    let defaults = defaults.cast_into::<PyDict>()?;
    template.call_method0(intern!(py, "cook_check"))?;
    if template.getattr(intern!(py, "__dict__"))?.contains(intern!(py, "_render"))? {
        // A render function set on the instance: Chameleon's protocol, in Python.
        return Ok(Page::Protocol(template.call_method1(intern!(py, "_render_protocol"), (kw, defaults))?));
    }
    let compiled = template.getattr(intern!(py, "_compiled"))?;
    let (program, builtins): (Bound<'py, Program>, Bound<'py, PyDict>) = compiled.extract()?;
    let scope = Scope::new_root(py, kw)?;
    let locals = scope.as_super();
    if let Some(req) = req {
        let name = intern!(py, "req");
        if locals.contains(name)? {
            return Err(PyValueError::new_err(
                "the model has a key named `req`, the name the request has in every template; rename it",
            ));
        }
        locals.set_item(name, req)?;
    }
    let p = program.get();
    let model = if p.full_scope {
        // The defaults it lacks (`PyDict_Merge` without override: no PyO3 iterator to panic if
        // the dict changes size).
        locals.update_if_missing(defaults.as_mapping())?;
        None
    } else {
        Some(locals.len())
    };
    let repeat = intern!(py, "repeat");
    if p.needs_repeat && !locals.contains(repeat)? {
        locals.set_item(repeat, new_repeat_dict(py)?)?;
    }
    Ok(Page::Native { program, scope, defaults, builtins, model })
}

/// A render of `program` in `scope` (see [`Program::render`]).
fn render_in<'py>(
    slf: &Bound<'py, Program>,
    scope: &Bound<'py, Scope>,
    defaults: Option<Bound<'py, PyDict>>,
    builtins: Option<Bound<'py, PyDict>>,
    model: Option<Model<'py>>,
    exposed: bool,
    view: &View<'py>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = slf.py();
    crate::errors::render_room()?;
    catch_panics(py, || {
        let program = slf.get();
        let builtins = builtins.unwrap_or_else(|| PyDict::new(py));
        let mut render = RenderCtx::new(program.marker.bind(py).clone(), defaults, builtins);
        render.model = model;
        render.req.clone_from(&view.req);
        render.refuse_awaitables = view.refuse_awaitables;
        let guard = RequestGuard::push(view.req.as_ref());
        // A scope given by the caller (`render_scope`) is already in user code's hands.
        render.scope_exposed.set(exposed);
        // `render(..., target_language=__kw.get("target_language"))`.
        // (`None` stays the VM's "no value", so frames without i18n settings stay plain.)
        let target_language =
            Scope::lookup(scope, intern!(py, "target_language").as_any())?.filter(|t| !t.is_none()).map(Bound::unbind);
        let mut st = VmState::new(
            Arc::clone(&program.core),
            slf.clone().into_any().unbind(),
            scope.clone().into_any().unbind(),
            target_language,
        );
        let mut rt = PyRuntime::<false>::new(&render, slf.clone(), scope.clone());
        let done = run(&mut st, &mut rt);
        drop(guard);
        match done {
            Ok(Done::Finished) => {}
            Ok(Done::Suspended(_)) => return Err(internal_error(py, "a synchronous render suspended")),
            Err(VmError::Runtime(e)) => return Err(render_error(py, e, scope, &render)),
            Err(e) => return Err(vm_error(py, e)),
        }
        program.core.record_size(st.out.len());
        output(py, &st.out, view.as_bytes)
    })
}

/// The render's output: a `str` ([`output_str`]), or with `as_bytes` the UTF-8 `bytes`
/// ([`output_bytes`]).
pub(crate) fn output<'py>(py: Python<'py>, out: &Output, as_bytes: bool) -> PyResult<Bound<'py, PyAny>> {
    if as_bytes { Ok(output_bytes(py, out)?.into_any()) } else { Ok(output_str(py, out)?.into_any()) }
}

/// The output as UTF-8 `bytes`, copied once from the buffer. A buffer with lone surrogates
/// (D6) has no UTF-8 form: `UnicodeEncodeError`, the error encoding its `str` would raise
/// (built that way, off the hot path, so the error names the surrogate's position).
pub(crate) fn output_bytes<'py>(py: Python<'py>, out: &Output) -> PyResult<Bound<'py, PyBytes>> {
    if out.has_surrogates() {
        let text = output_str(py, out)?;
        let encoded = text.call_method1(intern!(py, "encode"), (intern!(py, "utf-8"),))?;
        return Ok(encoded.cast_into::<PyBytes>()?);
    }
    Ok(PyBytes::new(py, out.as_bytes()))
}

static RENDER_ERROR: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// An error that ended the render (`BaseTemplate.render`'s handler, D8): a `RecursionError`
/// passes through; otherwise, if the frames recorded where it happened in
/// `rcontext['__error__']`, Chameleon's formatted `RenderError` subclass of its type is
/// raised instead (built in Python, `chameleon_rs.exc.render_error`, off the hot path).
pub(crate) fn render_error(py: Python<'_>, error: PyErr, econtext: &Bound<'_, Scope>, render: &RenderCtx<'_>) -> PyErr {
    if error.is_instance_of::<PyRecursionError>(py) {
        return error;
    }
    let Some(rcontext) = render.rcontext.get() else { return error };
    let errors = match rcontext.get_item(intern!(py, "__error__")) {
        Ok(Some(errors)) if errors.is_truthy().unwrap_or(false) => errors,
        _ => return error,
    };
    let econtext = match (&render.model, &render.defaults) {
        (Some(model), Some(defaults)) => {
            match completed_econtext(econtext.as_super(), model.initial, model.added.as_ref(), defaults) {
                Ok(full) => full.into_any(),
                // Formatting is best effort: the render's own error is what is raised.
                Err(_) => return error,
            }
        }
        _ => econtext.clone().into_any(),
    };
    let formatted = RENDER_ERROR
        .get_or_try_init(py, || {
            Ok::<_, PyErr>(py.import(intern!(py, "chameleon_rs.exc"))?.getattr(intern!(py, "render_error"))?.unbind())
        })
        .and_then(|f| f.bind(py).call1((error.value(py), errors, econtext, rcontext, &render.builtins)));
    match formatted {
        Ok(exc) => PyErr::from_value(exc),
        // The formatter could not run (its module failed to import): the error unformatted,
        // not the formatter's own, which would hide what went wrong in the template.
        Err(_) => error,
    }
}

/// The `econtext` of a render whose scope was not given the render defaults (see
/// [`Program::full_scope`]), as a Python render would have it: the model (the first `initial`
/// keys of `locals`), then `added` as `render_partial` if it lacks one, then the defaults and
/// `repeat` it lacks, then what the template defined.
pub(crate) fn completed_econtext<'py>(
    locals: &Bound<'py, PyDict>,
    initial: usize,
    added: Option<&Bound<'py, PyAny>>,
    defaults: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = locals.py();
    let out = PyDict::new(py);
    let mut rest = Vec::new();
    // (A snapshot of the items: user code may have keys that change the scope.)
    for (i, item) in locals.items().iter().enumerate() {
        let (key, value): (Bound<'py, PyAny>, Bound<'py, PyAny>) = item.extract()?;
        if i < initial {
            out.set_item(key, value)?;
        } else {
            rest.push((key, value));
        }
    }
    let name = intern!(py, "render_partial");
    if let Some(added) = added
        && !out.contains(name)?
    {
        out.set_item(name, added)?;
    }
    for item in defaults.items().iter() {
        let (key, value): (Bound<'py, PyAny>, Bound<'py, PyAny>) = item.extract()?;
        if !locals.contains(&key)? {
            out.set_item(key, value)?;
        }
    }
    let repeat = intern!(py, "repeat");
    if !locals.contains(repeat)? {
        out.set_item(repeat, new_repeat_dict(py)?)?;
    }
    for (key, value) in rest {
        if !out.contains(&key)? {
            out.set_item(key, value)?;
        }
    }
    Ok(out)
}

/// `rcontext.setdefault('__error__', []).append((token, line, column, filename, exc))`.
pub(crate) fn record_error(
    py: Python<'_>,
    rcontext: &Bound<'_, PyDict>,
    program: &Program,
    token: u32,
    error: &PyErr,
) -> PyResult<()> {
    let Some((text, line, column)) = program.token_info(token) else { return Ok(()) };
    let text = crate::convert::source_str(py, text, program.core.surrogate_base())?;
    let key = intern!(py, "__error__");
    let list = if let Some(list) = rcontext.get_item(key)? {
        list
    } else {
        let list = PyList::empty(py).into_any();
        rcontext.set_item(key, &list)?;
        list
    };
    list.call_method1(intern!(py, "append"), ((text, line, column, program.filename.bind(py), error.value(py)),))?;
    Ok(())
}

/// `Options` from keyword arguments: `mode` (`"xml"` or `"text"`), `escape` (default: true in
/// XML mode), `boolean_attributes`, `implicit_i18n_translate`, `implicit_i18n_attributes`,
/// `trim_attribute_space`, `enable_data_attributes`, `enable_comment_interpolation`,
/// `restricted_namespace`, `strict`, `strict_tags`. `None` values mean the default, like Chameleon's
/// `_pop_defaults`.
pub(crate) fn options(kwargs: Option<&Bound<'_, PyDict>>) -> PyResult<Options> {
    let mut o = Options::default();
    let mut escape = None;
    let Some(kwargs) = kwargs else { return Ok(o) };
    // (A snapshot of the items: PyO3's dict iterator panics if the dict changes size.)
    for item in kwargs.items().iter() {
        let (key, value): (Bound<'_, PyAny>, Bound<'_, PyAny>) = item.extract()?;
        if value.is_none() {
            continue;
        }
        let key: String = key.extract()?;
        match key.as_str() {
            "mode" => {
                o.mode = match value.extract::<String>()?.as_str() {
                    "xml" => Mode::Xml,
                    "text" => Mode::Text,
                    other => return Err(PyValueError::new_err(format!("unknown mode {other:?}"))),
                }
            }
            "escape" => escape = Some(value.is_truthy()?),
            "boolean_attributes" => o.boolean_attributes = strings(&value)?,
            "implicit_i18n_translate" => o.implicit_i18n_translate = value.is_truthy()?,
            "implicit_i18n_attributes" => o.implicit_i18n_attributes = strings(&value)?,
            "trim_attribute_space" => o.trim_attribute_space = value.is_truthy()?,
            "enable_data_attributes" => o.enable_data_attributes = value.is_truthy()?,
            "enable_comment_interpolation" => o.enable_comment_interpolation = value.is_truthy()?,
            "restricted_namespace" => o.restricted_namespace = value.is_truthy()?,
            "strict" => o.strict = value.is_truthy()?,
            "strict_tags" => o.strict_tags = value.is_truthy()?,
            other => return Err(PyTypeError::new_err(format!("unexpected template option {other:?}"))),
        }
    }
    o.escape = escape.unwrap_or(o.mode == Mode::Xml);
    Ok(o)
}

/// The strings of any iterable (a set's order does not matter: only membership is used).
fn strings(value: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    value.try_iter()?.map(|v| v?.extract::<String>()).collect()
}

/// Builds the final `str` once: a plain UTF-8 decode, or `surrogatepass` if some value had
/// lone surrogates (D6).
pub(crate) fn output_str<'py>(py: Python<'py>, out: &Output) -> PyResult<Bound<'py, PyString>> {
    if out.has_surrogates() {
        let bytes = PyBytes::new(py, out.as_bytes());
        return PyString::from_encoded_object(&bytes, Some(c"utf-8"), Some(c"surrogatepass"));
    }
    PyString::from_bytes(py, out.as_bytes())
}
