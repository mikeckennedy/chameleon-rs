"""A computed or translated value of an unquoted attribute (`<a href=${x}>`) is written in double
quotes, so it stays one attribute whatever it contains.

This differs from Chameleon on purpose. Chameleon writes the value unquoted: a space in it
starts a new attribute, and any of `&<>"'` puts `&#0;` around every character.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any, Optional

import chameleon
import chameleon_rs
import pytest

VALUES = {
    'plain': 'ab',
    'empty': '',
    'handler': 'x onmouseover=alert(1)',
    'space': 'a b',
    'leading-space': ' a',
    'trailing-space': 'a ',
    'tab': 'a\tb',
    'newline': 'a\nb',
    'form-feed': 'a\x0cb',
    'greater': 'a>b',
    'less': 'a<b',
    'ampersand': 'a&b',
    'entity': 'a&quot;b',
    'double-quote': 'a"b',
    'double-quote-handler': 'a" onmouseover="alert(1)',
    'single-quote': "a'b",
    'both-quotes': """a"b'c""",
    'backtick': 'a`b',
    'equals': 'a=b',
    'slash': 'a/',
    'non-ascii': 'é & ü',
}

# The template, and the value its `href` must have (`{}` is the model's value).
TEMPLATES = {
    'lone': ('<a href=${v}>x</a>', '{}'),
    'self-closing': ('<a href=${v}/>', '{}'),
    'text-before': ('<a href=x${v}>x</a>', 'x{}'),
    'entity-before': ('<a href=x&amp;${v}>x</a>', 'x&{}'),
    'twice': ('<a href=${v}${v}>x</a>', '{0}{0}'),
    'spaces-around-equals': ('<a href = ${v}>x</a>', '{}'),
    'tal-attributes': ('<a href=old tal:attributes="href v">x</a>', '{}'),
    'tal-attributes-first': ('<a tal:attributes="href v" href=old>x</a>', '{}'),
    'in-a-loop': ('<a tal:repeat="i [1]" href=${v}>x</a>', '{}'),
    'filtered': ('<a href=${v} tal:attributes="{}">x</a>', '{}'),
    'macro': ('<b tal:omit-tag="" metal:define-macro="m"><a href=${v}>x</a></b>', '{}'),
    # The parser's unquoted value ends at `/` or a quote; a browser's doesn't.
    'path-after': ('<a href=${v}/about>x</a>', '{}/about'),
    'path-after-self-closing': ('<a href=${v}/about/>', '{}/about'),
    'quote-after': ('<a href=${v}"y>x</a>', '{}"y'),
    'path-after-tal-attributes': ('<a tal:attributes="href v" href=old/about>x</a>', '{}/about'),
}


class Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.attributes: list[list[tuple[str, Optional[str]]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        self.attributes.append(attrs)


def attributes_of(html: str) -> list[list[tuple[str, Optional[str]]]]:
    tags = Tags()
    tags.feed(html)
    tags.close()
    return tags.attributes


def finish(awaitable: Any) -> Any:
    """Runs a coroutine that never waits for anything."""
    with pytest.raises(StopIteration) as stop:
        awaitable.__await__().send(None)
    return stop.value.value


@pytest.mark.parametrize('value', VALUES.values(), ids=VALUES)
@pytest.mark.parametrize(('source', 'expected'), TEMPLATES.values(), ids=TEMPLATES)
def test_value_stays_one_attribute(source: str, expected: str, value: str) -> None:
    template = chameleon_rs.PageTemplate(source)
    got = template(v=value)
    assert attributes_of(got) == [[('href', expected.format(value))]], got
    assert finish(template.render_async(v=value)) == got


@pytest.mark.parametrize('value', VALUES.values(), ids=VALUES)
def test_awaited_value_stays_one_attribute(value: str) -> None:
    async def load() -> str:
        return value

    got = finish(chameleon_rs.PageTemplate('<a href=${v}>x</a>').render_async(v=load()))
    assert attributes_of(got) == [[('href', value)]], got


@pytest.mark.parametrize('value', VALUES.values(), ids=VALUES)
def test_macro_from_another_template(value: str) -> None:
    library = chameleon_rs.PageTemplate('<a metal:define-macro="m" href=${v}><b metal:define-slot="s"/></a>')
    page = chameleon_rs.PageTemplate('<p metal:use-macro="lib.macros[\'m\']"><i metal:fill-slot="s" id=${v}/></p>')
    got = page(lib=library, v=value)
    assert attributes_of(got) == [[('href', value)], [('id', value)]], got


@pytest.mark.parametrize(
    ('source', 'variables', 'expected'),
    [
        ('<a href=${v}>x</a>', {'v': 'ab'}, '<a href="ab">x</a>'),
        ('<a href=${v}>x</a>', {'v': 'a&b'}, '<a href="a&amp;b">x</a>'),
        ('<a href=${v} id=${v}>x</a>', {'v': 'a b'}, '<a href="a b" id="a b">x</a>'),
        ('<a href=${v}>x</a>', {'v': '\ud800"'}, '<a href="\ud800&quot;">x</a>'),
        ('<a href=${v}/about>x</a>', {'v': 'b'}, '<a href="b/about">x</a>'),
        ('<a href=${v}"y>x</a>', {'v': 'b'}, '<a href="b&quot;y">x</a>'),
        # `None` drops the attribute, alone or before text the parser left out of it.
        ('<a href=${v}>x</a>', {'v': None}, '<a>x</a>'),
        ('<a href=${v}/about>x</a>', {'v': None}, '<a>x</a>'),
        ('<a href=old tal:attributes="href v">x</a>', {'v': None}, '<a>x</a>'),
        # Boolean attributes.
        ('<input checked=${v}>', {'v': True}, '<input checked="checked">'),
        ('<input checked=${v}>', {'v': False}, '<input>'),
        ('<input checked=checked tal:attributes="checked v">', {'v': True}, '<input checked="checked">'),
        ('<input checked=checked tal:attributes="checked v">', {'v': False}, '<input>'),
        # `default` writes the static attribute as it is in the source.
        ('<a href=old tal:attributes="href default">x</a>', {}, '<a href=old>x</a>'),
        ('<a tal:attributes="href default" href=old/about>x</a>', {}, '<a href=old/about>x</a>'),
        ('<input checked=on tal:attributes="checked default">', {}, '<input checked=on>'),
        ('<a href=${default}>x</a>', {}, '<a>x</a>'),
        # A dictionary replaces the attribute, or leaves it.
        ('<a href=${v} tal:attributes="d">x</a>', {'v': 'a b', 'd': {'href': 'n m'}}, '<a href="n m">x</a>'),
        ('<a href=${v} tal:attributes="d">x</a>', {'v': 'a b', 'd': {'id': 'n'}}, '<a href="a b" id="n">x</a>'),
        # `structure` isn't escaped in any attribute.
        ('<a href=${structure:v}>x</a>', {'v': '&amp; b'}, '<a href="&amp; b">x</a>'),
    ],
)
def test_output(source: str, variables: dict[str, Any], expected: str) -> None:
    template = chameleon_rs.PageTemplate(source, boolean_attributes={'checked'})
    assert template(**variables) == expected
    assert finish(template.render_async(**variables)) == expected


@pytest.mark.parametrize(
    'source',
    [
        '<a href=static>x</a>',
        '<a href=static/about>x</a>',
        '<a href=static/>',
        '<a href = static id=b"c>x</a>',
        '<a href=/p/${v}>x</a>',
        '<a href=static id="${v}">x</a>',
        '<a href=static tal:attributes="id v">x</a>',
        '<a href=static/about tal:content="v">x</a>',
        "<a href='${v}' id=static>x</a>",
    ],
)
def test_static_attributes_are_chameleons(source: str) -> None:
    assert chameleon_rs.PageTemplate(source)(v='a&b') == chameleon.PageTemplate(source)(v='a&b')


@pytest.mark.parametrize(
    ('source', 'options', 'expected'),
    [
        ('<a title=hi i18n:attributes="title">x</a>', {}, 'T hi'),
        ('<a title=hi i18n:attributes="title other">x</a>', {}, 'T other'),
        ('<a title=${v} i18n:attributes="title">x</a>', {}, 'T a b'),
        ('<a title=hi tal:attributes="title v" i18n:attributes="title">x</a>', {}, 'T a b'),
        ('<a title=hi tal:attributes="title default" i18n:attributes="title">x</a>', {}, 'T hi'),
        ('<a title=hi>x</a>', {'implicit_i18n_attributes': {'title'}}, 'T hi'),
        ('<a title=x${v}>x</a>', {'implicit_i18n_attributes': {'title'}}, 'T xa b'),
    ],
)
def test_translated_value_is_quoted(source: str, options: dict[str, Any], expected: str) -> None:
    def translate(msgid: Any, mapping: Any = None, **kwargs: Any) -> str:
        text = str(msgid)
        for key, value in (mapping or {}).items():
            text = text.replace('${' + key + '}', str(value))
        return f'T {text}'

    got = chameleon_rs.PageTemplate(source, translate=translate, **options)(v='a b')
    assert attributes_of(got) == [[('title', expected)]], got
