//! The `chameleon_rs._native` Python extension module.
//!
//! This crate is the only place that knows about Python: it implements the expression
//! compiler and the runtime over Python objects and exposes the native classes. Everything
//! else lives in `chameleon-core`.

mod awaitable;
mod awaiting;
mod compiler;
mod convert;
mod coroutines;
mod custom;
mod deferred;
mod elements;
mod errors;
mod eval;
mod expr;
mod lower;
mod macros;
mod markdown;
mod objects;
mod partials;
mod program;
mod render;
mod repeat;
mod running;
mod runtime;
mod scan;
mod scope;
mod strexpr;
mod testing;
mod view;

use pyo3::prelude::*;

// Deliberately declared free-threading safe (PyO3's default, made explicit): every pyclass
// is `Sync` and frozen, except `RenderAwaitable`, which PyO3's borrow flag guards, and all
// render state is per call. See "Concurrency and async" in docs/architecture.md.
#[pymodule(gil_used = false)]
mod _native {
    use pyo3::prelude::*;

    #[pymodule_export]
    use super::awaitable::RenderAwaitable;
    #[pymodule_export]
    use super::custom::SubEval;
    #[pymodule_export]
    use super::elements::{parse_elements, tokenize_ranges};
    #[pymodule_export]
    use super::eval::py_lookup_attr;
    #[pymodule_export]
    use super::macros::{Macro, MacroInclude, SlotFill};
    #[pymodule_export]
    use super::markdown::{MarkdownProfile, markdown_cache_info, markdown_cache_limits, set_markdown_cache};
    #[pymodule_export]
    use super::program::{DefaultMarker, Program, render_page, render_page_async};
    #[pymodule_export]
    use super::repeat::RepeatDict;
    #[pymodule_export]
    use super::scope::Scope;
    #[pymodule_export]
    use super::view::{current_request, render_view};

    /// Version of the Rust core, for bug reports and for checking which build is loaded.
    #[pyfunction]
    fn core_version() -> &'static str {
        chameleon_core::VERSION
    }

    /// Tokens, element trees and switches for the differential tests (see `testing.rs`).
    #[pymodule(gil_used = false)]
    mod _testing {
        #[pymodule_export]
        use crate::testing::{
            char_class, fast_path_coverage, free_variables, inventory, parse, parse_count,
            set_slot_error_sites_like_chameleon, token_count, tokenizer_pattern, tokens, tree,
        };
    }

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        // CPython names a type in messages (`unsupported operand type(s) for +: 'Scope' and
        // 'int'`) by its `tp_name`, which for a native class includes the module. Setting
        // `__name__` rewrites it to what Chameleon's classes print (its scope is the Python
        // class `Scope`, its marker an `ImportableMarker`); `__module__` and `__qualname__`
        // are unchanged.
        m.getattr("Scope")?.setattr("__name__", "Scope")?;
        m.getattr("DefaultMarker")?.setattr("__name__", "ImportableMarker")?;
        m.getattr("RepeatDict")?.setattr("__name__", "RepeatDict")?;
        m.add("DEFAULT_MARKER", super::program::marker(m.py())?)
    }
}
