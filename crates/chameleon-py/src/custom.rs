// The engine interface is ported from Chameleon's src/chameleon/compiler.py
// (`ExpressionEngine.parse`, `ExpressionCompiler.assign_value` / `assign_text` /
// `assign_bool`, `emit_bool`), modified: a custom expression type's sub-expressions are
// compiled natively and called from its Python code through `SubEval`.

//! Custom expression types: a user's `expression_types` entry runs at compile time and
//! returns Python AST statements, which `chameleon_rs._bridge` turns into a function. The
//! sub-expressions it asked the engine for (`engine.parse(s).assign_value(target)`) are
//! compiled here, natively, and its code evaluates them through a [`SubEval`] handle.

use std::sync::Arc;

use pyo3::exceptions::PyIndexError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PySet, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit};

use crate::convert::convert_text;
use crate::eval::{eval, frame_namespace, unbound_local};
use crate::expr::{Expr, TextConv};
use crate::render::{Cx, Namespace, RenderCtx, SavedFrame};
use crate::scope::Scope;

/// What the custom code asked for a sub-expression.
#[derive(Debug)]
pub(crate) enum SubKind {
    /// `assign_value`: the value.
    Value,
    /// `assign_text`: converted like the engine converts text.
    Text(TextConv),
    /// `assign_bool(target, s)` (`emit_bool`): the marker becomes `default` (when the engine
    /// has the marker), a true value `s`, anything else `None`.
    Bool { s: Py<PyAny>, marker: bool, default: Option<Py<PyString>> },
}

#[derive(Debug)]
pub(crate) struct Sub {
    pub(crate) expr: Expr,
    pub(crate) kind: SubKind,
}

/// Without recursing, as `Site`'s `Drop`: the sub-expressions are shared, so their last owner
/// may be a [`SubEval`], and then no site's drop takes them apart.
impl Drop for Sub {
    fn drop(&mut self) {
        self.expr.dismantle();
    }
}

/// A compiled custom expression.
#[derive(Debug)]
pub(crate) struct Custom {
    pub(crate) code: CustomCode,
    pub(crate) subs: Arc<[Sub]>,
}

/// What the type's statements became: `f(econtext, rcontext, default_marker, template_builtins,
/// sub)` (see `chameleon_rs._bridge.build`).
#[derive(Debug)]
pub(crate) enum CustomCode {
    Function(Py<PyAny>),
    /// It reads a name a code block defined: made for each evaluation, with the frame's
    /// namespace as its globals.
    Namespace {
        code: Py<PyAny>,
        /// Of the function's other parameters.
        defaults: Py<PyTuple>,
        /// The `attrs` alias where the expression appears.
        attrs: Option<Py<PyDict>>,
        /// See [`NsCode::bound`](crate::expr::NsCode).
        bound: Py<PySet>,
    },
}

impl CustomCode {
    fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        match self {
            Self::Function(func) => visit.call(func),
            Self::Namespace { code, defaults, attrs, bound } => {
                visit.call(code)?;
                visit.call(defaults)?;
                visit.call(bound)?;
                attrs.as_ref().map_or(Ok(()), |a| visit.call(a))
            }
        }
    }
}

static FUNCTION_TYPE: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

impl Custom {
    /// Its own references: the code's and each sub-expression's conversion settings (the
    /// sub-expressions are visited as such, see `Expr::traverse`).
    pub(crate) fn traverse_own(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        self.code.traverse(visit)?;
        for sub in self.subs.iter() {
            match &sub.kind {
                SubKind::Value => {}
                SubKind::Text(conv) => {
                    if let Some(d) = &conv.default {
                        visit.call(d)?;
                    }
                }
                SubKind::Bool { s, default, .. } => {
                    visit.call(s)?;
                    if let Some(d) = default {
                        visit.call(d)?;
                    }
                }
            }
        }
        Ok(())
    }

    pub(crate) fn eval<'py>(&self, cx: &Cx<'_, 'py>) -> PyResult<Bound<'py, PyAny>> {
        let py = cx.scope.py();
        let call = |func: &Bound<'py, PyAny>| {
            func.call1((cx.scope, cx.rcontext(), cx.marker(), cx.builtins(), self.sub_eval(cx)))
        };
        match &self.code {
            CustomCode::Function(func) => call(func.bind(py)),
            CustomCode::Namespace { code, defaults, attrs, bound } => {
                let bound = bound.bind(py);
                // Before `sub_eval`: the sub-expressions share it.
                let ns = frame_namespace(bound, attrs.as_ref(), cx)?;
                let function = FUNCTION_TYPE.import(py, "types", "FunctionType")?;
                let func = function.call1((code, &ns, intern!(py, "__rs_custom"), defaults))?;
                call(&func).map_err(|e| unbound_local(py, e, &ns, bound))
            }
        }
    }

    fn sub_eval(&self, cx: &Cx<'_, '_>) -> SubEval {
        let rcontext = cx.rcontext();
        let namespace = cx.render.namespace(cx.frame.serial).map(|ns| ns.map(Bound::unbind));
        SubEval {
            subs: Arc::clone(&self.subs),
            scope: cx.scope.clone().unbind(),
            rcontext: rcontext.clone().unbind(),
            defaults: cx.defaults().map(|d| d.clone().unbind()),
            builtins: cx.builtins().clone().unbind(),
            namespace,
            frame: cx.frame.save(),
        }
    }
}

/// Evaluates a custom expression's native sub-expressions in the render that called it.
#[pyclass(frozen, module = "chameleon_rs._native")]
pub(crate) struct SubEval {
    subs: Arc<[Sub]>,
    scope: Py<Scope>,
    rcontext: Py<PyDict>,
    /// The defaults and builtins of the frame's render (a native partial's own).
    defaults: Option<Py<PyDict>>,
    builtins: Py<PyDict>,
    /// The frame's code-block namespace, if it has one: a sub-expression reads the names a
    /// `<?python ?>` block defined (a `def`, an import) from it, as any other expression.
    namespace: Option<Namespace<Py<PyDict>>>,
    frame: SavedFrame,
}

#[pymethods]
impl SubEval {
    fn __call__<'py>(&self, py: Python<'py>, index: usize) -> PyResult<Bound<'py, PyAny>> {
        let sub = self.subs.get(index).ok_or_else(|| PyIndexError::new_err("sub-expression index"))?;
        let frame = self.frame.bind(py);
        let render = RenderCtx::new(
            frame.marker.clone(),
            self.defaults.as_ref().map(|d| d.bind(py).clone()),
            self.builtins.bind(py).clone(),
        );
        let _ = render.rcontext.set(self.rcontext.bind(py).clone());
        if let Some(ns) = &self.namespace {
            render.namespaces.borrow_mut().push(Namespace {
                serial: ns.serial,
                names: ns.names.bind(py).clone(),
                inherited: ns.inherited,
            });
        }
        let cx = Cx { scope: self.scope.bind(py), render: &render, frame: &frame };
        let value = eval(&sub.expr, &cx)?;
        match &sub.kind {
            SubKind::Value => Ok(value),
            SubKind::Text(conv) => convert_text(&cx, &value, conv),
            SubKind::Bool { s, marker, default } => Ok(if *marker && value.is(&render.marker) {
                default.as_ref().map_or_else(|| py.None().into_bound(py), |d| d.bind(py).clone().into_any())
            } else if value.is_truthy()? {
                s.bind(py).clone()
            } else {
                py.None().into_bound(py)
            }),
        }
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.scope)?;
        visit.call(&self.rcontext)?;
        visit.call(&self.builtins)?;
        if let Some(ns) = &self.namespace {
            visit.call(&ns.names)?;
        }
        if let Some(d) = &self.defaults {
            visit.call(d)?;
        }
        self.frame.traverse(&visit)
    }
}
