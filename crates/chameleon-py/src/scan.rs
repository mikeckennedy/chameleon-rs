// `match_prefix`, `split_pipe` and `continuation_to_spaces` are ported from Chameleon's
// src/chameleon/tales.py (`match_prefix`, `split_parts`, `re_continuation`), modified: the
// regular expressions searched by hand.

//! Reading an expression's source text before anything is parsed: its type prefix and
//! alternatives, and what can be told of a Python expression without CPython's parser.

use chameleon_core::{Tok, is_python_space};

/// `match_prefix`: `^\s*([a-z][a-z0-9\-_]*):`. Returns the prefix and the text after `:`.
pub(crate) fn match_prefix(s: &str) -> Option<(&str, &str)> {
    let t = s.trim_start_matches(is_python_space);
    let first = t.chars().next()?;
    if !first.is_ascii_lowercase() {
        return None;
    }
    let len = t.find(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' || c == '_'))?;
    let rest = t.get(len..)?.strip_prefix(':')?;
    Some((t.get(..len)?, rest))
}

/// `Token.strip()` with Python's whitespace (the position moves past the leading part).
pub(crate) fn strip_tok(t: &Tok) -> Tok {
    let lead = t.text.len() - t.text.trim_start_matches(is_python_space).len();
    let chars = t.text[..lead].chars().count();
    Tok { text: t.text.trim_matches(is_python_space).to_owned(), pos: t.pos.map(|p| p.plus(chars)) }
}

/// Splits at the first `|` not preceded by a backslash (`(?<!\\)\|`).
pub(crate) fn split_pipe(s: &str) -> (&str, &str) {
    let bytes = s.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'|' && (i == 0 || bytes[i - 1] != b'\\') {
            return (s.get(..i).unwrap_or_default(), s.get(i + 1..).unwrap_or_default());
        }
    }
    (s, "")
}

/// `re_continuation.sub('\n', s)` with `\\\s*$` (MULTILINE), then newlines to spaces.
pub(crate) fn continuation_to_spaces(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(i) = rest.find('\\') {
        out.push_str(rest.get(..i).unwrap_or_default());
        let after = rest.get(i + 1..).unwrap_or_default();
        let ws = after.find(|c: char| !is_python_space(c)).unwrap_or(after.len());
        let run = after.get(..ws).unwrap_or_default();
        // Greedy `\s*`, backtracking to the last position where `$` matches: the end of the
        // string if the run reaches it, else just before the run's last newline.
        let matched = if ws == after.len() { Some(ws) } else { run.rfind('\n') };
        if let Some(m) = matched {
            out.push('\n');
            rest = after.get(m..).unwrap_or_default();
        } else {
            out.push('\\');
            rest = after;
        }
    }
    out.push_str(rest);
    out.replace('\n', " ")
}

/// The most attributes [`plain_path`] takes. A longer path goes through the parser and the
/// lowering, whose recursion is guarded (`chameleon_core::stack`): unguarded, a path thousands
/// of attributes long would make a tree of `Expr::Attr`s deep enough to overflow the stack.
const PLAIN_PATH_MAX: usize = 16;

/// `text` as a name and the attributes read from it (`a.b.c`), if that is all it is: what
/// parses as `Attribute(Attribute(Name('a'), 'b'), 'c')`.
pub(crate) fn plain_path(text: &str) -> Option<(&str, std::str::Split<'_, char>)> {
    if text.bytes().filter(|&b| b == b'.').count() > PLAIN_PATH_MAX || !text.split('.').all(is_plain_name) {
        return None;
    }
    let mut parts = text.split('.');
    let first = parts.next()?;
    Some((first, parts))
}

/// Python's hard keywords (`keyword.kwlist`, the same in 3.12 to 3.15): not names.
const KEYWORDS: &[&str] = &[
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del",
    "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
    "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
];

/// Whether `name` is a name to Python's parser: an ASCII identifier that is not a keyword (a
/// non-ASCII one is left to the parser, which normalizes it to NFKC).
fn is_plain_name(name: &str) -> bool {
    let mut chars = name.bytes();
    chars.next().is_some_and(|c| c.is_ascii_alphabetic() || c == b'_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == b'_')
        && !KEYWORDS.contains(&name)
}

/// Whether `text` (an interpolated text, whole) is one `PyExprCompiler::python_bound` can bound
/// the candidates of: with no lone surrogate (mapped to the private-use block, given
/// `surrogate_base`), no backslash or `#` (which [`obviously_invalid`] leaves to the parser)
/// and no `&` (a character reference: a candidate is decoded before it is compiled). Other
/// non-ASCII text is fine: the scan is of ASCII bytes, which UTF-8 never has inside a
/// character.
pub(crate) fn plain_text(text: &str, surrogate_base: Option<u32>) -> bool {
    !text.bytes().any(|b| matches!(b, b'\\' | b'#' | b'&'))
        && (text.is_ascii()
            || surrogate_base.is_none_or(|base| chameleon_core::surrogates::to_wtf8(text, base).is_none()))
}

/// A cheap structural check for Interpolator candidates: unbalanced brackets or an
/// unterminated string are always syntax errors. Anything it cannot judge exactly (string
/// prefixes, backslashes, comments) is left to `ast.parse`.
pub(crate) fn obviously_invalid(s: &str) -> bool {
    if s.contains('\\') || s.contains('#') {
        return false;
    }
    let bytes = s.as_bytes();
    let mut stack = Vec::new();
    let mut i = 0;
    while let Some(&c) = bytes.get(i) {
        match c {
            b'\'' | b'"' => {
                if s.get(..i).is_some_and(|before| before.ends_with(char::is_alphanumeric)) {
                    return false; // a string prefix (f"", rb'') or worse: let the parser decide
                }
                let Some(end) = string_end(bytes, i) else { return true };
                i = end;
                continue;
            }
            b'(' | b'[' | b'{' => stack.push(c),
            b')' | b']' | b'}' => {
                let open = opening(c);
                if stack.pop() != Some(open) {
                    return true;
                }
            }
            _ => {}
        }
        i += 1;
    }
    !stack.is_empty()
}

/// [`obviously_invalid`]'s scan, for the first closing bracket that closes nothing: its offset in
/// `s`. `None` if there is none before the first `|` or before something the scan can't judge (a
/// string prefix, a string that doesn't end).
pub(crate) fn first_unmatched_close(s: &str) -> Option<usize> {
    let bytes = s.as_bytes();
    let mut stack = Vec::new();
    let mut i = 0;
    while let Some(&c) = bytes.get(i) {
        match c {
            b'|' => return None,
            b'\'' | b'"' => {
                // (After a non-ASCII character, which may be alphanumeric: not judged.)
                if i > 0 && (bytes[i - 1].is_ascii_alphanumeric() || !bytes[i - 1].is_ascii()) {
                    return None;
                }
                i = string_end(bytes, i)?;
                continue;
            }
            b'(' | b'[' | b'{' => stack.push(c),
            b')' | b']' | b'}' => {
                let open = opening(c);
                if stack.pop() != Some(open) {
                    return Some(i);
                }
            }
            _ => {}
        }
        i += 1;
    }
    None
}

/// Where the string literal whose opening quote is at `start` ends (just past its closing quote
/// or triple quote), if it does. The text has no backslashes.
fn string_end(bytes: &[u8], start: usize) -> Option<usize> {
    let quote = *bytes.get(start)?;
    let triple = bytes.get(start + 1) == Some(&quote) && bytes.get(start + 2) == Some(&quote);
    let width = if triple { 3 } else { 1 };
    let body = bytes.get(start + width..)?;
    let length = body.windows(width).position(|w| w.iter().all(|&b| b == quote))?;
    Some(start + width + length + width)
}

/// The bracket that `close` closes.
fn opening(close: u8) -> u8 {
    match close {
        b')' => b'(',
        b']' => b'[',
        _ => b'{',
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefixes() {
        assert_eq!(match_prefix(" python: 1"), Some(("python", " 1")));
        assert_eq!(match_prefix("a-b_1:x"), Some(("a-b_1", "x")));
        assert_eq!(match_prefix("{'a': 1}"), None);
        assert_eq!(match_prefix("A:1"), None);
    }

    #[test]
    fn pipes() {
        assert_eq!(split_pipe("a | b | c"), ("a ", " b | c"));
        assert_eq!(split_pipe(r#""a\|b""#), (r#""a\|b""#, ""));
    }

    #[test]
    fn continuations() {
        assert_eq!(continuation_to_spaces("a \\\n b"), "a    b");
        assert_eq!(continuation_to_spaces("a \\ b"), "a \\ b");
        assert_eq!(continuation_to_spaces("a\nb"), "a b");
    }

    #[test]
    fn structural_prefilter() {
        for bad in ["x} b ${y", "a(", "'abc", "(]"] {
            assert!(obviously_invalid(bad), "{bad}");
        }
        for unsure in ["x", "{'}': 1}", "f'{x}'", "'''a'''", "a # }", "'a\\'b'"] {
            assert!(!obviously_invalid(unsure), "{unsure}");
        }
    }
}
