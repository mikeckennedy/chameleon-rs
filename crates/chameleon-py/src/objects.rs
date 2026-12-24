//! Python objects where PyO3's own call does not fit: a type check that takes no reference to the
//! type, `str`s that may hold lone surrogates (UTF-8 can't: as bytes they are WTF-8, Python's
//! `surrogatepass`), and interning that is not forever.

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyString};

use chameleon_core::Output;
use chameleon_core::surrogates::{Wtf8Buf, to_wtf8};

/// Whether `value`'s type is exactly `ty`, without taking a reference to the type (PyO3's
/// `get_type()` does). Types of user objects are shared by every thread, so on free-threaded
/// Python that reference is an atomic operation that contends, on every attribute lookup.
pub(crate) fn is_type(value: &Bound<'_, PyAny>, ty: &Bound<'_, PyAny>) -> bool {
    std::ptr::eq(value.get_type_ptr().cast::<pyo3::ffi::PyObject>(), ty.as_ptr())
}

static SYS_INTERN: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

/// `sys.intern(text)`: a name read from a template, interned as Python code's identifiers
/// are, so scope lookups compare by identity. Not PyO3's `PyString::intern`: that makes the
/// string immortal (`PyUnicode_InternFromString`), so templates built per request with
/// generated names would grow the process without bound. `sys.intern` makes it mortal where
/// CPython can (3.13 and later with the GIL; 3.12 and free-threaded builds intern only
/// immortally), so it goes with the last template using it.
pub(crate) fn intern<'py>(py: Python<'py>, text: &str) -> Bound<'py, PyString> {
    let fresh = PyString::new(py, text);
    let Ok(sys_intern) = SYS_INTERN.import(py, "sys", "intern") else { return fresh };
    match sys_intern.call1((&fresh,)).map(Bound::cast_into::<PyString>) {
        Ok(Ok(interned)) => interned,
        _ => fresh,
    }
}

/// A `str` for a piece of template source: with lone surrogates mapped to the private-use
/// block at `base` (`chameleon_core::surrogates`), mapped back.
pub(crate) fn source_str<'py>(py: Python<'py>, text: &str, base: Option<u32>) -> PyResult<Bound<'py, PyString>> {
    if let Some(base) = base
        && let Some(bytes) = to_wtf8(text, base)
    {
        return decode_wtf8(py, &bytes);
    }
    Ok(PyString::new(py, text))
}

/// A `str` for text taken from the output (WTF-8: lone surrogates as `surrogatepass` bytes).
pub(crate) fn wtf8_str<'py>(py: Python<'py>, text: &Wtf8Buf) -> PyResult<Bound<'py, PyString>> {
    if let Some(s) = text.as_str() {
        return Ok(PyString::new(py, s));
    }
    decode_wtf8(py, text.as_bytes())
}

/// Builds the final `str` once: a plain UTF-8 decode, or `surrogatepass` if some value had
/// lone surrogates.
pub(crate) fn output_str<'py>(py: Python<'py>, out: &Output) -> PyResult<Bound<'py, PyString>> {
    if out.has_surrogates() {
        return decode_wtf8(py, out.as_bytes());
    }
    PyString::from_bytes(py, out.as_bytes())
}

fn decode_wtf8<'py>(py: Python<'py>, bytes: &[u8]) -> PyResult<Bound<'py, PyString>> {
    let bytes = PyBytes::new(py, bytes);
    PyString::from_encoded_object(&bytes, Some(c"utf-8"), Some(c"surrogatepass"))
}

/// The WTF-8 of a `str` with lone surrogates.
pub(crate) fn encode_wtf8<'py>(s: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyBytes>> {
    let py = s.py();
    let encoded = s.call_method1(intern!(py, "encode"), (intern!(py, "utf-8"), intern!(py, "surrogatepass")))?;
    Ok(encoded.cast_into::<PyBytes>()?)
}
