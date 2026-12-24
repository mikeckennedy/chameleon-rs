// The scope reads of `Cx` follow Chameleon's src/chameleon/compiler.py (`NameTransform`, and the
// `getname` its generated code calls), modified: lookups in native objects.

//! The state of a render as expressions and conversions see it, through a [`Cx`]: the scope,
//! [`RenderCtx`] (what every frame shares) and [`FrameCx`] (the active frame's). [`SavedRender`]
//! and [`SavedFrame`] are the last two without the GIL lifetime.

use std::cell::{Cell, OnceCell, RefCell};

use pyo3::exceptions::PyNameError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyString};
use pyo3::{PyTraverseError, PyVisit};

use crate::scope::Scope;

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

    pub(crate) fn builtin(&self, name: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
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
    /// The last nested error token set (see [`Expr::Token`](crate::expr::Expr::Token)): the site
    /// it belongs to (its `ExprId` plus one) and the token. Read for the site the VM reports
    /// (`chameleon_core::ErrorSite`), when an expression fails or its value is deferred.
    pub(crate) nested: Cell<(u32, u32)>,
    /// Each frame's namespace for code blocks, by frame serial, created on first use (see
    /// [`NsCode`](crate::expr::NsCode)). Only those of frames on the stack: serials grow up the
    /// stack, so when a frame becomes active those above it have returned and their namespaces are
    /// dropped (`PyRuntime::activate`). If they were kept, a macro with a code block called in a
    /// long `tal:repeat` would make each lookup search one namespace per call so far.
    pub(crate) namespaces: RefCell<Vec<Namespace<Bound<'py, PyDict>>>>,
    /// A scope object of this render was handed to user code (`econtext` as a value, a code
    /// block, a custom expression type, a dynamic fallback, a call from outside): from then
    /// on no function shares its caller's scope (`chameleon_core::Macros::may_share_scope`).
    pub(crate) scope_exposed: Cell<bool>,
    /// The last translation function `convert` checked for being `simple_translate` in
    /// disguise (its address, and the answer); the defaults keep it alive for the render.
    pub(crate) simple_wrapper: Cell<(usize, bool)>,
    /// An asynchronous render (`render_async`): an expression whose final value is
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
    /// Tasks started for placeholders, in document order.
    pub(crate) deferred: RefCell<Vec<crate::deferred::Deferred>>,
    /// The placeholders' nonce (`0`: none drawn yet), see [`RenderCtx::nonce`].
    pub(crate) nonce: Cell<u128>,
    /// The render's answers to "is this type awaitable".
    pub(crate) await_types: crate::awaiting::AwaitTypes<'py>,
    /// The request of a render for a web framework (`crate::view`): every native partial frame
    /// of the render gets it as its variable `req`, besides its arguments, and a partial called
    /// with `req=` is refused.
    pub(crate) req: Option<Bound<'py, PyAny>>,
    /// Whether a web framework renders, with a request or without (`crate::view::View::web`).
    pub(crate) web: bool,
    /// A synchronous render that raises `TypeError` where an expression's final value is
    /// awaitable (the values an asynchronous render would await), instead of writing it.
    pub(crate) refuse_awaitables: bool,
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
            web: false,
            refuse_awaitables: false,
        }
    }

    pub(crate) fn rcontext(&self, py: Python<'py>) -> &Bound<'py, PyDict> {
        self.rcontext.get_or_init(|| PyDict::new(py))
    }

    /// The code-block namespace frame `serial` has or inherited, if any.
    pub(crate) fn namespace(&self, serial: u64) -> Option<Namespace<Bound<'py, PyDict>>> {
        self.namespaces.borrow().iter().rev().find(|ns| ns.serial == serial).cloned()
    }

    /// The namespace frame `serial` runs code in, if it has or inherited one. An inherited one
    /// becomes the frame's own here, before its first use: a copy without the names in `bound`,
    /// which the fill's own code blocks bind. They are locals of the fill, unset until then.
    pub(crate) fn own_namespace(&self, serial: u64, bound: &Bound<'py, PySet>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let Some(ns) = self.namespace(serial) else { return Ok(None) };
        if !ns.inherited {
            return Ok(Some(ns.names));
        }
        let names = ns.names.copy()?;
        for name in bound {
            if names.contains(&name)? {
                names.del_item(&name)?;
            }
        }
        if let Some(ns) = self.namespaces.borrow_mut().iter_mut().rev().find(|ns| ns.serial == serial) {
            *ns = Namespace { serial, names: names.clone(), inherited: false };
        }
        Ok(Some(names))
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
            namespaces: self.namespaces.into_inner().into_iter().map(|ns| ns.map(Bound::unbind)).collect(),
            scope_exposed: self.scope_exposed.get(),
            simple_wrapper: self.simple_wrapper.get(),
            awaits: self.awaits,
            concurrent: self.concurrent,
            fanned_out: self.fanned_out,
            deferred: self.deferred.into_inner(),
            nonce: self.nonce.get(),
            req: self.req.map(Bound::unbind),
            web: self.web,
        }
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
            namespaces: RefCell::new(
                saved.namespaces.into_iter().map(|ns| ns.map(|names| names.into_bound(py))).collect(),
            ),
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
            web: saved.web,
            refuse_awaitables: false,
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

/// A frame's namespace for code blocks (see [`RenderCtx::namespaces`]).
#[derive(Clone)]
pub(crate) struct Namespace<D> {
    /// The frame's serial.
    pub(crate) serial: u64,
    pub(crate) names: D,
    /// A slot body that has run no code yet: `names` is still that of the function that
    /// defines its fill (see [`RenderCtx::own_namespace`]).
    pub(crate) inherited: bool,
}

impl<D> Namespace<D> {
    pub(crate) fn map<E>(self, f: impl FnOnce(D) -> E) -> Namespace<E> {
        Namespace { serial: self.serial, names: f(self.names), inherited: self.inherited }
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
    namespaces: Vec<Namespace<Py<PyDict>>>,
    scope_exposed: bool,
    simple_wrapper: (usize, bool),
    awaits: bool,
    concurrent: bool,
    fanned_out: bool,
    pub(crate) deferred: Vec<crate::deferred::Deferred>,
    nonce: u128,
    req: Option<Py<PyAny>>,
    web: bool,
}

impl SavedRender {
    /// Sets the render's request (see [`RenderCtx::req`]), and whether it is a web framework's.
    pub(crate) fn set_req(&mut self, req: Option<Py<PyAny>>, web: bool) {
        self.req = req;
        self.web = web;
    }

    /// The render's request, if any.
    pub(crate) fn req(&self) -> Option<&Py<PyAny>> {
        self.req.as_ref()
    }

    /// The placeholders' nonce.
    pub(crate) fn nonce(&self) -> u128 {
        self.nonce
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
        for ns in &self.namespaces {
            visit.call(&ns.names)?;
        }
        for d in &self.deferred {
            d.traverse(visit)?;
        }
        Ok(())
    }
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
    pub(crate) helpers: Option<Box<FrameI18n<'py>>>,
}

/// A frame's i18n settings, held apart from it: for a slot body, those Chameleon's conversion
/// helpers (`__convert`, `__quote`) see, which are the render function's they are closures of.
#[derive(Clone)]
pub(crate) struct FrameI18n<'py> {
    pub(crate) domain: Option<Bound<'py, PyString>>,
    pub(crate) context: Option<Bound<'py, PyString>>,
    pub(crate) target_language: Bound<'py, PyAny>,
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

    /// The frame without the GIL lifetime (see [`SavedFrame`]).
    pub(crate) fn save(&self) -> SavedFrame {
        SavedFrame {
            builtins: self.builtins.clone().map(Bound::unbind),
            marker: self.marker.clone().unbind(),
            serial: self.serial,
            i18n: SavedI18n::new(self.domain.as_ref(), self.context.as_ref(), &self.target_language),
            helpers: self
                .helpers
                .as_ref()
                .map(|h| SavedI18n::new(h.domain.as_ref(), h.context.as_ref(), &h.target_language)),
        }
    }
}

/// [`FrameCx`] kept beyond the render step (a deferred value's site, a custom expression's
/// sub-expressions). It does not keep the native partial the frame belongs to: bound again, the
/// frame is one of the render it is used with.
pub(crate) struct SavedFrame {
    builtins: Option<Py<PyDict>>,
    marker: Py<PyAny>,
    serial: u64,
    i18n: SavedI18n,
    helpers: Option<SavedI18n>,
}

impl SavedFrame {
    pub(crate) fn bind<'py>(&self, py: Python<'py>) -> FrameCx<'py> {
        let FrameI18n { domain, context, target_language } = self.i18n.bind(py);
        FrameCx {
            builtins: self.builtins.as_ref().map(|b| b.bind(py).clone()),
            unit: 0,
            target: None,
            marker: self.marker.bind(py).clone(),
            serial: self.serial,
            domain,
            context,
            target_language,
            helpers: self.helpers.as_ref().map(|h| Box::new(h.bind(py))),
        }
    }

    pub(crate) fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Some(b) = &self.builtins {
            visit.call(b)?;
        }
        visit.call(&self.marker)?;
        self.i18n.traverse(visit)?;
        self.helpers.as_ref().map_or(Ok(()), |h| h.traverse(visit))
    }
}

/// [`FrameI18n`] kept with a [`SavedFrame`].
struct SavedI18n {
    domain: Option<Py<PyString>>,
    context: Option<Py<PyString>>,
    target_language: Py<PyAny>,
}

impl SavedI18n {
    fn new<'py>(
        domain: Option<&Bound<'py, PyString>>,
        context: Option<&Bound<'py, PyString>>,
        target_language: &Bound<'py, PyAny>,
    ) -> Self {
        Self {
            domain: domain.cloned().map(Bound::unbind),
            context: context.cloned().map(Bound::unbind),
            target_language: target_language.clone().unbind(),
        }
    }

    fn bind<'py>(&self, py: Python<'py>) -> FrameI18n<'py> {
        FrameI18n {
            domain: self.domain.as_ref().map(|d| d.bind(py).clone()),
            context: self.context.as_ref().map(|c| c.bind(py).clone()),
            target_language: self.target_language.bind(py).clone(),
        }
    }

    fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Some(d) = &self.domain {
            visit.call(d)?;
        }
        if let Some(c) = &self.context {
            visit.call(c)?;
        }
        visit.call(&self.target_language)
    }
}
