"""Encoding sniffing (`read_bytes`, `detect_encoding`, `read_xml_encoding`) against Chameleon's."""

from __future__ import annotations

import codecs
import time
from collections.abc import Callable
from typing import Any

import chameleon.utils
import pytest
from chameleon_rs import utils
from hypothesis import given, settings
from hypothesis import strategies as st

DOCUMENTS = [
    b'',
    b'<html></html>',
    b"<?xml version='1.0' encoding='ascii'?><doc/>",
    b"<?xml\tversion='1.0' encoding='latin-1'?><doc>\xe9</doc>",
    b'<?xml version="1.0"?><doc/>',
    b'<?xml version="1.0" encoding="nope"?><doc/>',
    b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1251"/></head></html>',
    b"<META HTTP-EQUIV=content-type CONTENT='text/plain;charset=utf-8'>",
    b'<meta http-equiv="Content-Type" content="text/html; charset=bogus">',
    '<p>é</p>'.encode(),
    b'<p>\xff</p>',
]
for bom, encoding in utils.xml_prefixes:
    DOCUMENTS.append(bom + '<p>x</p>'.encode(encoding.replace('-sig', '')))
    DOCUMENTS.append("<?xml version='1.0' encoding='ascii'?><doc/>".encode(encoding))


def outcome(f: Callable[..., Any], *args: Any) -> Any:
    try:
        return f(*args)
    except Exception as e:  # noqa: BLE001 - the exception type is part of the comparison
        return (type(e).__name__, str(e))


def same(body: bytes, default: str = 'utf-8') -> None:
    assert outcome(utils.read_bytes, body, default) == outcome(chameleon.utils.read_bytes, body, default)
    assert outcome(utils.read_xml_encoding, body) == outcome(chameleon.utils.read_xml_encoding, body)
    for value in (body, body.decode('latin-1')):
        assert outcome(utils.detect_encoding, value, default) == outcome(
            chameleon.utils.detect_encoding, value, default
        )


@pytest.mark.parametrize('body', DOCUMENTS)
def test_documents(body: bytes) -> None:
    same(body)
    same(body, 'ascii')


def test_tables_match() -> None:
    assert utils.xml_prefixes == chameleon.utils.xml_prefixes
    assert utils._xml_prefixes == chameleon.utils._xml_prefixes
    assert utils.read_encoded(DOCUMENTS[6]) == chameleon.utils.read_encoded(DOCUMENTS[6])


PIECES = [
    b'<?xml',
    b' version="1.0"',
    b' encoding="',
    b"encoding='",
    b'ENCODING = "',
    b'utf-8',
    b'latin-1',
    b'cp1252',
    b'ascii',
    b'"',
    b"'",
    b'?>',
    b'<meta',
    b' http-equiv=',
    b'"Content-Type"',
    b'content-type',
    b' content="',
    b'text/html',
    b'; charset=',
    b';charset=',
    b'windows-1251',
    b'/>',
    b'>',
    b' ',
    b'\n',
    b'\xe9',
    b'\xff',
    b'\x00',
    codecs.BOM_UTF8,
    codecs.BOM_UTF16_LE,
    codecs.BOM_UTF16_BE,
    codecs.BOM_UTF32_LE,
]


@settings(max_examples=500, deadline=None, database=None)
@given(st.lists(st.sampled_from(PIECES) | st.binary(max_size=3), max_size=14).map(b''.join))
def test_generated(body: bytes) -> None:
    same(body)


META_PIECES = [' ', '\t', '\n', '\u3000', '<meta ', '<META', 'http-equiv=', '"Content-Type" ', 'content=']
META_PIECES += ['"text/html; ', 'charset=utf-8"', '>', '/', 'x', ';', '"', "'", 'charset=', 'utf-8', ' />']


@given(st.lists(st.sampled_from(META_PIECES), max_size=24).map(''.join))
@settings(max_examples=2000)
def test_meta_charset_with_whitespace_around_it(text: str) -> None:
    # `RE_META` without Chameleon's leading `\s*` (quadratic on a long run of whitespace).
    assert utils.detect_encoding(text, 'utf-8') == chameleon.utils.detect_encoding(text, 'utf-8')


@given(st.lists(st.sampled_from(META_PIECES), max_size=24).map(''.join))
@settings(max_examples=2000)
def test_meta_search_is_the_regex(text: str) -> None:
    match = utils.RE_META.search(text)
    assert utils._search_meta(text) == (match.groups() if match else None)


@pytest.mark.parametrize(
    'text',
    [
        '<meta http-equiv="Content-Type" content="a;charset=utf-8 > b"',
        '<meta http-equiv="Content-Type" content="a;charset=utf-8 > b > c',
        '<meta http-equiv="Content-Type" content="a;charset=utf-8" / >',
        '<meta http-equiv="Content-Type" content="a;charset=>',
        '<meta http-equiv="Content-Type" content="a;charset=x"<meta http-equiv=Content-Type content=b;charset=y>',
        "<META HTTP-EQUIV='content-type' CONTENT='a; charset=latin-1' ",
    ],
)
def test_meta_search_backtracks_as_the_regex(text: str) -> None:
    match = utils.RE_META.search(text)
    assert utils._search_meta(text) == (match.groups() if match else None)


@pytest.mark.parametrize('tail', [' ' * 20_000, ' x' * 10_000, ' >' * 10_000, '\n/ ' * 7_000])
def test_meta_charset_without_an_end_is_linear(tail: str) -> None:
    # A regex that backtracks the charset one character at a time and retries its end from each is
    # cubic in a run of whitespace: 2,000 spaces take seconds.
    import time

    text = '<meta http-equiv="Content-Type" content="text/html;charset=utf-8' + tail
    start = time.perf_counter()
    utils.detect_encoding(text, 'ascii')
    assert time.perf_counter() - start < 0.5


def test_the_meta_charset_search_is_linear_in_the_number_of_heads() -> None:
    from chameleon.utils import RE_META
    from chameleon_rs.utils import _search_meta

    body = '<meta http-equiv=Content-Type content=' * 50_000 + ';x'
    start = time.perf_counter()
    assert _search_meta(body) is None
    assert time.perf_counter() - start < 1  # minutes when quadratic
    for text in (
        '<meta http-equiv="Content-Type" content="text/html; charset=latin-1" />',
        '<META HTTP-EQUIV=Content-Type CONTENT="a<meta http-equiv=Content-Type content=b; charset=x>',
        "<meta http-equiv='Content-Type' content=';charset=utf-8'>",
        '<meta http-equiv=Content-Type content=a; charset=b <meta http-equiv=Content-Type content=c; charset=d>',
    ):
        match = RE_META.search(text)
        assert _search_meta(text) == (match.groups() if match else None)
