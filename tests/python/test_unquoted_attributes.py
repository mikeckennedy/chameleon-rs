"""A computed or translated value of an unquoted attribute (`<a href=${x}>`) is written in double
quotes, so it stays one attribute whatever it contains.

This differs from Chameleon on purpose. Chameleon writes the value unquoted: a space in it
starts a new attribute, and any of `&<>"'` puts `&#0;` around every character.

Inside a `<script>` or `<style>` the value stays unquoted, since the tag is usually in a string that
quotes would end. In an SVG's it may be a real tag as well, so there each character that could end
the value or a string is written as a character reference.
"""

from __future__ import annotations

import asyncio
from html import unescape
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
    # Not a script to a browser: these tags aren't written.
    'in-a-metal-style': ('<metal:style define-slot="style"><a href=${v}>x</a></metal:style>', '{}'),
    'in-a-tal-script': ('<tal:script condition="True"><a href=${v}>x</a></tal:script>', '{}'),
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


@pytest.mark.parametrize(
    ('after', 'expected'),
    [
        (' \t\n\x0c', 'href= \t\n\x0c"a b"'),
        ('\xa0', 'href="\xa0a b"'),
        (' \u2003 ', 'href= "\u2003 a b"'),
        ('\x0b', 'href="\x0ba b"'),
        ('\x1f', 'href="\x1fa b"'),
    ],
)
def test_quote_opens_where_a_browser_starts_the_value(after: str, expected: str) -> None:
    """The parser's whitespace is Python's. To a browser, a no-break space after the `=` is the value."""
    assert chameleon_rs.PageTemplate(f'<a href={after}${{v}}>x</a>')(v='a b') == f'<a {expected}>x</a>'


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


SCRIPT_TEMPLATES = {
    'double-quoted': '<script>var s = "<a href=${v}>x</a>";</script>',
    'single-quoted': "<script>var s = '<a href=${v}>x</a>';</script>",
    'attribute-after': '<script>add("<li id=${v} class=row>");</script>',
    'self-closing': '<script>add("<img src=${v}/>");</script>',
    'path-after': '<script>add("<a href=${v}/about>x</a>");</script>',
    'nested': '<script>add("<ul><li id=${v}>x</li></ul>");</script>',
    'tal-attributes': """<script>add('<a href=old tal:attributes="href v">x</a>');</script>""",
    'uppercase': '<SCRIPT>add("<a href=${v}>x</a>");</SCRIPT>',
    'style': '<style>/* "<a href=${v}>" */</style>',
}


@pytest.mark.parametrize('value', ['ab', '/x', '', '+(P=1)+', 'a b', 5, None])
@pytest.mark.parametrize('source', SCRIPT_TEMPLATES.values(), ids=SCRIPT_TEMPLATES)
def test_in_a_script_as_chameleon(source: str, value: Any) -> None:
    template = chameleon_rs.PageTemplate(source)
    assert template(v=value) == chameleon.PageTemplate(source)(v=value)
    assert finish(template.render_async(v=value)) == template(v=value)


@pytest.mark.parametrize('value', VALUES.values(), ids=VALUES)
@pytest.mark.parametrize('source', SCRIPT_TEMPLATES.values(), ids=SCRIPT_TEMPLATES)
def test_value_adds_no_quote_to_a_script(source: str, value: str) -> None:
    """A quote would end the script's string. Chameleon writes those of the value."""
    template = chameleon_rs.PageTemplate(source)
    got, harmless = template(v=value), template(v='ab')
    assert [got.count(quote) for quote in '"\''] == [harmless.count(quote) for quote in '"\''], got


def test_script_escaping() -> None:
    template = chameleon_rs.PageTemplate('<script>"<a href=${v}>"</script>')
    assert template(v='<a&\'"b>') == '<script>"<a href=&lt;a&amp;&#39;&quot;b&gt;>"</script>'
    assert template(v='\ud800"\'') == '<script>"<a href=\ud800&quot;&#39;>"</script>'


def test_only_inside_the_script() -> None:
    source = '<p><script src=${v}>"<a href=${v}>"</script><a href=${v}>x</a><style></style><b id=${v}/></p>'
    expected = '<p><script src="ab">"<a href=ab>"</script><a href="ab">x</a><style></style><b id="ab"/></p>'
    assert chameleon_rs.PageTemplate(source)(v='ab') == expected


def test_prefixed_script_is_markup() -> None:
    source = '<svg xmlns:s="http://www.w3.org/2000/svg"><s:script><a href=${v}>x</a></s:script></svg>'
    assert '<a href="a b">' in chameleon_rs.PageTemplate(source)(v='a b')


@pytest.mark.parametrize(
    'source',
    [
        '<svg><style>{}</style></svg>',
        '<svg><script>{}</script></svg>',
        '<SVG><g><STYLE><b>{}</b></STYLE></g></SVG>',
        '<math><style>{}</style></math>',
        '<svg><metal:x><style>{}</style></metal:x></svg>',
        # HTML in it, where the tag is text until something ends that HTML, which may be anywhere.
        '<svg><title><style>{}</style></title></svg>',
        '<svg><p>x</p><style>{}</style></svg>',
        '<svg><foreignObject><svg><g><span>x</span></g><style>{}</style></svg></foreignObject></svg>',
        '<math><annotation-xml encoding="${html}"><p>x</p></annotation-xml><style>{}</style></math>',
        # It may depend on the data or a macro.
        '<svg tal:omit-tag="False"><style>{}</style></svg>',
        '<svg><p tal:condition="False">x</p><style>{}</style></svg>',
        '<svg metal:use-macro="m"><p>note</p><g metal:fill-slot="s"><style>{}</style></g></svg>',
        '<script tal:omit-tag="True"><svg>{}</svg></script>',
        # Without an end tag, it goes on.
        '<div><svg><path/><style>{}</style></div>',
        '<div><p><svg></p></div><style>{}</style>',
        # The `/` is part of the value.
        '<div><svg width=5/><style>{}</style></div>',
        '<div><math display= /><style>{}</style></div>',
        '<div><svg width=5 tal:attributes="width default"/><style>{}</style></div>',
    ],
)
def test_in_a_script_of_an_svg_a_value_is_safe_in_a_tag_and_in_a_string(source: str) -> None:
    macro = chameleon_rs.PageTemplate('<svg metal:define-macro="m"><g metal:define-slot="s"/></svg>').macros['m']
    template = chameleon_rs.PageTemplate(source.replace('{}', '<a href=${v}>x</a>'))
    for value in VALUES.values():
        got = template(v=value, html='text/html', m=macro)
        written = got.partition('<a href=')[2].partition('>x</a>')[0]
        assert not set(written) & set(' \t\n\x0c\r"\'`=<>\\$/'), got
        assert unescape(written) == value


OPTIONS = ('translate', 'boolean_attributes', 'implicit_i18n_attributes')


def encoded(attribute: str, **variables: Any) -> str:
    """The attribute's value in an `<svg>`'s `<style>`, and the same awaited."""
    options = {name: variables.pop(name) for name in OPTIONS if name in variables}
    template = chameleon_rs.PageTemplate(f'<svg><style><a {attribute}>x</a></style></svg>', **options)
    got = template(**variables)
    assert finish(template.render_async(**variables)) == got
    return got.partition('<a')[2].partition('>x</a>')[0]


class Html:
    def __html__(self) -> str:
        return 'a &amp; b="c"'


@pytest.mark.parametrize(
    ('attribute', 'variables', 'expected'),
    [
        ('title=${v}', {'v': 5}, ' title=5'),
        ('title=${v}', {'v': None}, ''),
        ('title=${v}', {'v': b'a b'}, ' title=a&#32;b'),
        ('title=${v}', {'v': '\ud800 b'}, ' title=\ud800&#32;b'),
        ('title=a-${v}-${v}', {'v': 'x y'}, ' title=a-x&#32;y-x&#32;y'),
        ('title=old tal:attributes="title v"', {'v': 'a b'}, ' title=a&#32;b'),
        ('title=old tal:attributes="title default"', {}, ' title=old'),
        ('title=${v}', {'v': ['a', 'b']}, ' title=[&#39;a&#39;,&#32;&#39;b&#39;]'),
        ('title="${v}"', {'v': 'a b'}, ' title="a b"'),
        # Markup keeps its entities.
        ('title=${v}', {'v': Html()}, ' title=a&#32;&amp;&#32;b&#61;&#34;c&#34;'),
        ('title=${structure:v}', {'v': 'a &lt; b'}, ' title=a&#32;&lt;&#32;b'),
        ('title=x${structure:v}', {'v': 'a &lt; b'}, ' title=xa&#32;&lt;&#32;b'),
        ('title=${string:a${v}}', {'v': 'b c'}, ' title=ab&#32;c'),
        ('checked=${v}', {'v': True, 'boolean_attributes': {'checked'}}, ' checked=checked'),
        ('checked=${v}', {'v': False, 'boolean_attributes': {'checked'}}, ''),
    ],
)
def test_encoded_values(attribute: str, variables: dict[str, Any], expected: str) -> None:
    assert encoded(attribute, **variables) == expected


@pytest.mark.parametrize('attribute', ['title=${v}', 'title=old tal:attributes="title v"', 'title=x${v}'])
def test_an_encoded_translation(attribute: str) -> None:
    seen = []

    def translate(msgid: Any, **kwargs: Any) -> str:
        seen.append(str(msgid))
        return f'{msgid} "!"'

    got = encoded(f'{attribute} i18n:attributes="title"', v='a b', translate=translate)
    assert got.replace('=x', '=') == ' title=a&#32;b&#32;&#34;!&#34;'
    assert {msgid.removeprefix('x') for msgid in seen} == {'a b'}


def test_an_encoded_implicit_translation() -> None:
    def translate(msgid: Any, mapping: Any = None, **kwargs: Any) -> str:
        return f'"{msgid}"'.replace('${v}', mapping['v'])

    options = {'translate': translate, 'implicit_i18n_attributes': {'title'}}
    assert encoded('title=x${v}', v='a b', **options) == ' title=&#34;xa&#32;b&#34;'


def test_an_encoded_awaited_value() -> None:
    @chameleon_rs.concurrent
    async def load() -> str:
        return 'a b'

    source = '<svg><style><a title=${load()} id=${load()}>x</a></style></svg>'
    page = asyncio.run(render(chameleon_rs.PageTemplate(source), load=load))
    assert page == '<svg><style><a title=a&#32;b id=a&#32;b>x</a></style></svg>'


async def render(template: chameleon_rs.PageTemplate, **variables: Any) -> str:
    return await template.render_async(**variables)


@pytest.mark.parametrize(
    'source',
    [
        '<script>{}</script>',
        '<svg/><script>{}</script>',
        '<svg><path/></svg><script>{}</script>',
        '<p><svg><title>x</title></svg></p><style>{}</style>',
        '<script>"<style>x</style>" + {}</script>',
        '<style><style>x</style>{}</style>',
        '<script metal:define-macro="m">{}</script>',
        '<script><b metal:define-macro="m">{}</b></script>',
        '<script tal:omit-tag="False">{}</script>',
        '<div tal:condition="True"><script tal:repeat="i (1,)">{}</script></div>',
    ],
)
def test_a_script_outside_an_svg_is_chameleons(source: str) -> None:
    """Quotes would end the string the tag is in, and the value would run as code."""
    source = source.replace('{}', '"<a href=${v}>"')
    for value in ['ab', '/x', ';alert(1)//', 'a b']:
        assert chameleon_rs.PageTemplate(source)(v=value) == chameleon.PageTemplate(source)(v=value)


def test_a_slot_in_a_script_is_chameleons() -> None:
    source = """<html><script metal:define-macro="m"><b metal:define-slot="s"/></script
        ><x metal:use-macro="macros['m']"><script><i metal:fill-slot="s">"<a href=${v}>"</i></script></x></html>"""
    assert '"<a href=/x>"' in chameleon_rs.PageTemplate(source)(v='/x')


def test_script_is_where_the_tag_is_written() -> None:
    """Not where a slot or a macro puts it (docs-source/user_guide/security.qmd)."""
    layout = chameleon_rs.PageTemplate('<script metal:define-macro="m"><metal:s define-slot="js"/></script>')
    page = '<b metal:use-macro="layout.macros[\'m\']"><metal:s fill-slot="js">"<a href=${v}>"</metal:s></b>'
    assert chameleon_rs.PageTemplate(page)(layout=layout, v='ab') == '<script>"<a href="ab">"</script>'
