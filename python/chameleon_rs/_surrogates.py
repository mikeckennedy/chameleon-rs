"""Lone surrogates in a template's source, which the Rust core's UTF-8 text cannot hold."""

from __future__ import annotations

import re
from typing import Optional

from chameleon_rs.exc import UnsupportedError
from chameleon_rs.tokenize import Token

_LONE_SURROGATE = re.compile('[\ud800-\udfff]')
_PRIVATE_USE = re.compile('[\ue000-\uf8ff]')
# Numeric character references as Chameleon decodes them (`&#` and `\d{1,5}`, or `&#x` and
# `\w{1,8}`, then `int()`, which takes any Unicode digit and underscores between digits).
_NUMERIC_REFERENCE = re.compile(r'&#(x?)(\w{1,8});')
_SURROGATE_TABLES: dict[int, dict[int, int]] = {}


def _map_surrogates(body: str) -> tuple[str, Optional[int]]:
    """A source's lone surrogates, which the Rust core's UTF-8 text cannot hold, mapped one
    to one onto 2,048 code points of the Private Use Area (U+E000-U+F8FF) that the source
    (its characters and its numeric character references) does not use; the native program
    maps them back wherever source text leaves it, and decodes character references to lone
    surrogates into the same block. Returns the body and the block's first code point, or the
    body unchanged and ``None`` when there is nothing to map (or no free block: compiling then
    refuses it)."""
    codes = _reference_codes(body)
    if _LONE_SURROGATE.search(body) is None and not any(0xD800 <= c < 0xE000 for c in codes):
        return body, None
    used_codes = {ord(c) for c in _PRIVATE_USE.findall(body)}
    used_codes.update(c for c in codes if 0xE000 <= c < 0xF900)
    start = 0xE000
    base = None
    for used in sorted(used_codes) + [0xF900]:
        if used - start >= 0x800:
            base = start
            break
        start = used + 1
    if base is None:
        return body, None
    table = _SURROGATE_TABLES.get(base)
    if table is None:
        table = {code: base + code - 0xD800 for code in range(0xD800, 0xE000)}
        if len(_SURROGATE_TABLES) < 64:
            _SURROGATE_TABLES[base] = table
    return body.translate(table), base


def _reference_codes(body: str) -> list[int]:
    codes = []
    if '&#' in body:
        for x, digits in _NUMERIC_REFERENCE.findall(body):
            try:
                codes.append(int(digits, 16) if x else int(digits))
            except ValueError:
                continue
    return codes


def _surrogate_error(body: str, at: int) -> UnsupportedError:
    """The refusal of a template source with lone surrogates and characters in every
    private-use block they could be mapped to."""
    code = ord(body[at])
    return UnsupportedError(
        f'A lone surrogate (U+{code:04X}) in a template source whose private-use characters leave no 2,048 '
        'code points of U+E000-U+F8FF free',
        Token(body[at], at, body),
    )
