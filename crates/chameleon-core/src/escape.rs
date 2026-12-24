// Ported from Chameleon's src/chameleon/compiler.py (`emit_func_convert_and_escape`, the
// `__quote` helper, and `ExpressionEngine._convert_text`), modified: escaping rewritten as a
// table-driven pass over bytes.

//! Output escaping contexts and Chameleon's exact escaping rule.

use crate::output::{Mark, Output};

/// The quote character around an attribute value in the output.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Quote {
    /// `"`, replaced by `&quot;`.
    Double,
    /// `'`, replaced by `&#39;` (Python's HTML 4 entity table has no `apos`).
    Single,
    /// None: an unquoted attribute of a tag in a `<script>` or `<style>`. Both quotes are
    /// replaced, since the tag is usually in a string of the script. (Elsewhere a computed
    /// value is always written in quotes.)
    Unquoted,
    /// None, in a `<script>` or `<style>` in an `<svg>`: the tag may be one to the browser, or be
    /// in a string of the script. Escaped as `Unquoted`, and then [`encode_unquoted`] replaces
    /// what could end either.
    Encoded,
}

impl Quote {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Double => "\"",
            Self::Single => "'",
            Self::Unquoted | Self::Encoded => "",
        }
    }
}

/// How a converted value is written to the output.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Escape {
    /// `${...}` in text or comments: `&`, `<`, `>`, and the text "quote" NUL as `&#0;`.
    Text,
    /// `tal:content` / `tal:replace` text: `&`, `<`, `>` (Chameleon passes no quote).
    Content,
    /// `structure`: no escaping.
    Structure,
    /// An attribute value: `&`, `<`, `>` and the attribute's quote character.
    Attr(Quote),
}

impl Escape {
    /// In attribute substitutions the `default` marker converts to the (absent) default,
    /// which drops the attribute.
    #[must_use]
    pub fn drops_default(self) -> bool {
        matches!(self, Self::Attr(_))
    }

    #[must_use]
    pub fn escapes(self) -> bool {
        !matches!(self, Self::Structure)
    }
}

/// Chameleon's gate (`re.compile(r'[&<>"\']').search`): a string is only escaped at all if
/// it contains one of these. NUL is not in the gate.
const GATE: [bool; 256] = {
    let mut gate = [false; 256];
    gate[b'&' as usize] = true;
    gate[b'<' as usize] = true;
    gate[b'>' as usize] = true;
    gate[b'"' as usize] = true;
    gate[b'\'' as usize] = true;
    gate
};

/// Classes: 1 `&amp;`, 2 `&lt;`, 3 `&gt;`, 4 `&quot;`, 5 `&#39;`, 6 `&#0;` (see `replace`).
const NUL_CLASS: u8 = 6;

const fn table(quote: Option<u8>) -> [u8; 256] {
    let mut t = [0u8; 256];
    t[b'&' as usize] = 1;
    t[b'<' as usize] = 2;
    t[b'>' as usize] = 3;
    match quote {
        Some(b'"') => t[b'"' as usize] = 4,
        Some(b'\'') => t[b'\'' as usize] = 5,
        Some(b'\0') => t[0] = NUL_CLASS,
        _ => {}
    }
    t
}

const TEXT_TABLE: [u8; 256] = table(Some(b'\0'));
const PLAIN_TABLE: [u8; 256] = table(None);
const DOUBLE_TABLE: [u8; 256] = table(Some(b'"'));
const SINGLE_TABLE: [u8; 256] = table(Some(b'\''));

const ONES: u64 = 0x0101_0101_0101_0101;
const HIGHS: u64 = 0x8080_8080_8080_8080;

/// The high bit of each byte of `word` that equals `b`, exact for the lowest matching byte
/// (a borrow can only mark bytes above a real match): enough to find the first one.
#[inline]
const fn eq_bytes(word: u64, b: u8) -> u64 {
    let x = word ^ (ONES * b as u64);
    x.wrapping_sub(ONES) & !x & HIGHS
}

/// Bytes of `word` in Chameleon's gate (`&<>"'`), marked as [`eq_bytes`] marks them.
#[inline]
const fn gate_bytes(word: u64) -> u64 {
    eq_bytes(word, b'&') | eq_bytes(word, b'<') | eq_bytes(word, b'>') | eq_bytes(word, b'"') | eq_bytes(word, b'\'')
}

/// The position of the first gate character.
#[inline]
fn find_gate(s: &[u8]) -> Option<usize> {
    find_byte(s, 0, gate_bytes, |b| GATE[b as usize])
}

/// The first position at or after `from` of a byte `marks` finds in a word (marked as
/// [`eq_bytes`] marks it), eight bytes at a time, or `matches` in the bytes left over.
#[inline]
fn find_byte(s: &[u8], from: usize, marks: impl Fn(u64) -> u64, matches: impl Fn(u8) -> bool) -> Option<usize> {
    let (words, rest) = s.get(from..)?.as_chunks::<8>();
    let mut at = from;
    for word in words {
        let found = marks(u64::from_le_bytes(*word));
        if found != 0 {
            return Some(at + (found.trailing_zeros() / 8) as usize);
        }
        at += 8;
    }
    rest.iter().position(|&b| matches(b)).map(|i| at + i)
}

/// Whether Chameleon would escape this string at all.
#[inline]
#[must_use]
pub fn needs_escape(s: &[u8]) -> bool {
    find_gate(s).is_some()
}

/// Writes `s` (UTF-8, or `surrogatepass` bytes: escaping only touches ASCII) with Chameleon's
/// escaping for `esc`. A string without a gate character is copied as is, so `'a\0b'` stays
/// raw in text while `'a&\0b'` becomes `a&amp;&#0;b`.
pub fn escape_into(s: &[u8], esc: Escape, out: &mut Output) {
    let (table, extra) = match esc {
        Escape::Structure => {
            out.push(s);
            return;
        }
        Escape::Text => (&TEXT_TABLE, Some(b'\0')),
        Escape::Content => (&PLAIN_TABLE, None),
        Escape::Attr(Quote::Double) => (&DOUBLE_TABLE, Some(b'"')),
        Escape::Attr(Quote::Single) => (&SINGLE_TABLE, Some(b'\'')),
        Escape::Attr(Quote::Unquoted | Quote::Encoded) => {
            escape_both_quotes(s, out);
            return;
        }
    };
    let Some(first) = find_gate(s) else {
        out.push(s);
        return;
    };
    // The replaced characters are gate characters, so none comes before the first one,
    // except a NUL in text (replaced anywhere once the gate matched).
    let from = if extra == Some(b'\0') { 0 } else { first };
    out.push(&s[..from]);
    replace(s, from, table, extra, out);
}

/// Every gate character replaced.
fn escape_both_quotes(mut s: &[u8], out: &mut Output) {
    while let Some(i) = find_gate(s) {
        out.push(&s[..i]);
        out.push(match s[i] {
            b'&' => b"&amp;",
            b'<' => b"&lt;",
            b'>' => b"&gt;",
            b'"' => b"&quot;",
            _ => b"&#39;".as_slice(),
        });
        s = &s[i + 1..];
    }
    out.push(s);
}

/// Replaces the characters written since `mark` that could end an unquoted attribute value or a
/// string of a script with character references. An `&` stays: the value is already escaped,
/// or is markup. So doing it twice changes nothing.
pub fn encode_unquoted(out: &mut Output, mark: Mark) {
    let value = out.take_since(mark);
    let mut last = 0;
    for (i, b) in value.iter().enumerate() {
        let reference: &[u8] = match b {
            b'\t' => b"&#9;",
            b'\n' => b"&#10;",
            b'\x0c' => b"&#12;",
            b'\r' => b"&#13;",
            b' ' => b"&#32;",
            b'"' => b"&#34;",
            b'$' => b"&#36;",
            b'\'' => b"&#39;",
            b'/' => b"&#47;",
            b'<' => b"&#60;",
            b'=' => b"&#61;",
            b'>' => b"&#62;",
            b'\\' => b"&#92;",
            b'`' => b"&#96;",
            _ => continue,
        };
        out.push(&value[last..i]);
        out.push(reference);
        last = i + 1;
    }
    out.push(&value[last..]);
}

/// Bytes of `word` that `table` replaces: `&<>` and the context's `extra` character.
#[inline]
fn replaced_bytes(word: u64, extra: Option<u8>) -> u64 {
    let base = eq_bytes(word, b'&') | eq_bytes(word, b'<') | eq_bytes(word, b'>');
    match extra {
        Some(b) => base | eq_bytes(word, b),
        None => base,
    }
}

/// The next position at or after `from` whose byte `table` replaces.
#[inline]
fn find_replaced(s: &[u8], from: usize, table: &[u8; 256], extra: Option<u8>) -> Option<usize> {
    find_byte(s, from, |word| replaced_bytes(word, extra), |b| table[b as usize] != 0)
}

/// Copies `s` from `from` on, replacing the bytes `table` classifies (`extra` is the one
/// beyond `&<>` it replaces, if any), finding them eight bytes at a time. Each entity is
/// written as a constant-length copy and the buffer is reserved once (the caller wrote the
/// part before `from`).
fn replace(s: &[u8], from: usize, table: &[u8; 256], extra: Option<u8>, out: &mut Output) {
    // Most escaped strings hold a few entities; `push` still grows the buffer if needed.
    out.reserve(s.len() - from + 24);
    let mut last = from;
    while let Some(i) = find_replaced(s, last, table, extra) {
        if last < i {
            out.push(&s[last..i]);
        }
        match table[s[i] as usize] {
            1 => out.push(b"&amp;"),
            2 => out.push(b"&lt;"),
            3 => out.push(b"&gt;"),
            4 => out.push(b"&quot;"),
            5 => out.push(b"&#39;"),
            _ => out.push(b"&#0;"),
        }
        last = i + 1;
    }
    if last < s.len() {
        out.push(&s[last..]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn esc(s: &str, e: Escape) -> String {
        let mut out = Output::default();
        escape_into(s.as_bytes(), e, &mut out);
        String::from_utf8(out.as_bytes().to_vec()).unwrap()
    }

    #[test]
    fn gate_decides_whether_anything_is_escaped() {
        assert_eq!(esc("a\0b", Escape::Text), "a\0b");
        assert_eq!(esc("a&\0b", Escape::Text), "a&amp;&#0;b");
        assert_eq!(esc("a&\0b", Escape::Content), "a&amp;\0b");
        assert_eq!(esc("<'\">", Escape::Content), "&lt;'\"&gt;");
        assert_eq!(esc("<'\">", Escape::Structure), "<'\">");
    }

    /// The rule written plainly (Chameleon's gate, then `str.replace` calls), against which
    /// the word-at-a-time scan is checked.
    fn reference(s: &[u8], e: Escape) -> Vec<u8> {
        if e == Escape::Structure || !s.iter().any(|&b| GATE[b as usize]) {
            return s.to_vec();
        }
        let table = match e {
            Escape::Text => &TEXT_TABLE,
            Escape::Attr(Quote::Double) => &DOUBLE_TABLE,
            Escape::Attr(Quote::Single) => &SINGLE_TABLE,
            _ => &PLAIN_TABLE,
        };
        let mut out = Vec::new();
        for &b in s {
            let class = match b {
                b'"' if e == Escape::Attr(Quote::Unquoted) => 4,
                b'\'' if e == Escape::Attr(Quote::Unquoted) => 5,
                _ => table[b as usize],
            };
            match class {
                0 => out.push(b),
                1 => out.extend_from_slice(b"&amp;"),
                2 => out.extend_from_slice(b"&lt;"),
                3 => out.extend_from_slice(b"&gt;"),
                4 => out.extend_from_slice(b"&quot;"),
                5 => out.extend_from_slice(b"&#39;"),
                _ => out.extend_from_slice(b"&#0;"),
            }
        }
        out
    }

    proptest::proptest! {
        #![proptest_config(proptest::prelude::ProptestConfig::with_cases(4096))]
        #[test]
        fn word_scan_matches_the_plain_rule(
            s in proptest::collection::vec(
                proptest::prop_oneof![
                    proptest::sample::select(b"&<>\"'\0a \xc3\xa9\x80\xff".to_vec()),
                    proptest::num::u8::ANY,
                ],
                0..80,
            ),
        ) {
            for e in [
                Escape::Text,
                Escape::Content,
                Escape::Attr(Quote::Double),
                Escape::Attr(Quote::Single),
                Escape::Attr(Quote::Unquoted),
                Escape::Structure,
            ] {
                let mut out = Output::default();
                escape_into(&s, e, &mut out);
                let want = reference(&s, e);
                proptest::prop_assert_eq!(out.as_bytes(), want.as_slice());
            }
            proptest::prop_assert_eq!(needs_escape(&s), s.iter().any(|&b| GATE[b as usize]));
        }
    }

    #[test]
    fn attribute_quotes() {
        assert_eq!(esc("a&'\"b\0", Escape::Attr(Quote::Double)), "a&amp;'&quot;b\0");
        assert_eq!(esc("a&'\"b", Escape::Attr(Quote::Single)), "a&amp;&#39;\"b");
        assert_eq!(esc("<a&'\"b\0>", Escape::Attr(Quote::Unquoted)), "&lt;a&amp;&#39;&quot;b\0&gt;");
        assert_eq!(esc("a b", Escape::Attr(Quote::Unquoted)), "a b");
    }

    #[test]
    fn an_encoded_value_cannot_end_a_value_or_a_string() {
        let mut out = Output::default();
        out.push(b"title= ");
        let mark = out.mark();
        escape_into("a \t\n\x0c\r\"'`=<>&\\$/\u{e9}".as_bytes(), Escape::Attr(Quote::Encoded), &mut out);
        encode_unquoted(&mut out, mark);
        let once = "title= a&#32;&#9;&#10;&#12;&#13;&quot;&#39;&#96;&#61;&lt;&gt;&amp;&#92;&#36;&#47;\u{e9}";
        assert_eq!(std::str::from_utf8(out.as_bytes()).unwrap(), once);
        encode_unquoted(&mut out, mark);
        assert_eq!(std::str::from_utf8(out.as_bytes()).unwrap(), once);
    }
}
