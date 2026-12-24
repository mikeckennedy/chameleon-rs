"""A computed or translated value of an unquoted attribute (`<a href=${x}>`) is written in double
quotes, so it stays one attribute whatever it contains.

This differs from Chameleon on purpose. Chameleon writes the value unquoted: a space in it
starts a new attribute, and any of `&<>"'` puts `&#0;` around every character.

Inside a `<script>` or `<style>` (not an SVG's) the value stays unquoted, since the tag is usually in a string that
quotes would end.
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
        '<svg><title/><style>{}</style></svg>',
        # Each of SVG and MathML has names of its own that hold HTML; the other's are only names.
        '<svg><mi><style>{}</style></mi></svg>',
        '<svg><mtext><style>{}</style></mtext></svg>',
        '<svg><math><mi><style>{}</style></mi></math></svg>',
        '<math><title><style>{}</style></title></math>',
        '<math><desc><style>{}</style></desc></math>',
        '<math><foreignObject><style>{}</style></foreignObject></math>',
        '<math><mi><mglyph><style>{}</style></mglyph></mi></math>',
        '<math><mtext><metal:x><malignmark><style>{}</style></malignmark></metal:x></mtext></math>',
        '<math><annotation-xml><style>{}</style></annotation-xml></math>',
        '<math><annotation-xml><svg><style>{}</style></svg></annotation-xml></math>',
        '<svg><metal:x><style>{}</style></metal:x></svg>',
        '<svg><title><svg><style>{}</style></svg></title></svg>',
        '<svg><font><style>{}</style></font></svg>',
        # A tag that isn't written, or may not be, or whose attribute may go.
        '<svg><span tal:omit-tag=""><style>{}</style></span></svg>',
        '<svg><title tal:omit-tag="True"><style>{}</style></title></svg>',
        '<math><mi tal:omit-tag="True"><style>{}</style></mi></math>',
        '<svg><font color="r" tal:attributes="color None"><style>{}</style></font></svg>',
        '<svg><font color="${None}"><style>{}</style></font></svg>',
        '<math><annotation-xml encoding="text/html" tal:attributes="encoding None"><style>{}</style></annotation-xml></math>',
        '<style tal:omit-tag="">{}</style>',
    ],
)
def test_in_an_svgs_script_or_style_a_tag_is_a_tag(source: str) -> None:
    """A browser parses it as one, so its value could add an attribute."""
    got = chameleon_rs.PageTemplate(source.replace('{}', '<a href=${v}>x</a>'))(v='x onmouseover=alert(1)')
    assert '<a href="x onmouseover=alert(1)">' in got


@pytest.mark.parametrize(
    'source',
    [
        '<svg><foreignObject><script>{}</script></foreignObject></svg>',
        '<svg><title><style>{}</style></title></svg>',
        '<math><mi><script>{}</script></mi></math>',
        '<math><mtext><b><mglyph><script>{}</script></mglyph></b></mtext></math>',
        '<math><annotation-xml encoding="text/html"><style>{}</style></annotation-xml></math>',
        '<math><annotation-xml Encoding="application/xhtml+xml"><style>{}</style></annotation-xml></math>',
        # An HTML element ends the SVG.
        '<svg><p><style>{}</style></p></svg>',
        '<svg><g><DIV><script>{}</script></DIV></g></svg>',
        '<svg><font color="red"><style>{}</style></font></svg>',
        '<svg/><script>{}</script>',
        '<svg tal:omit-tag=""><script>{}</script></svg>',
        '<script>"<svg><style>{}</style></svg>"</script>',
    ],
)
def test_html_inside_an_svg_is_html_again(source: str) -> None:
    assert '"<a href=ab>"' in chameleon_rs.PageTemplate(source.replace('{}', '"<a href=${v}>"'))(v='ab')


@pytest.mark.parametrize(
    'before',
    [
        '<svg><p>x</p>',
        '<svg><br/>',
        '<svg><br>',
        '<svg><g><img/></g>',
        '<svg><g><metal:x><sup>2</sup></metal:x><rect/></g>',
        '<svg><font color="red">x</font>',
        '<math><mrow><span>x</span></mrow>',
        '<math><annotation-xml><svg><p/></svg></annotation-xml>',
        '<svg><g tal:omit-tag=""><p/></g>',
    ],
)
def test_after_an_html_element_an_svg_is_over(before: str) -> None:
    """A browser reads what follows as HTML, so quotes would end the script's string."""
    end = '</math>' if before.startswith('<math>') else '</svg>'
    source = f'{before}<script>var s = "<a title=${{v}}>x</a>";</script>{end}'
    assert '"<a title=;alert(1)//>x</a>"' in chameleon_rs.PageTemplate(source)(v=';alert(1)//')


@pytest.mark.parametrize(
    'before',
    [
        # HTML ends where it is expected: the SVG goes on.
        '<svg><foreignObject><p>x</p></foreignObject>',
        '<svg><title><b>x</b></title>',
        # The element may not be written.
        '<svg><p tal:condition="False">x</p>',
        '<svg><g tal:condition="False"><p>x</p></g>',
        '<svg><p tal:repeat="i ()">x</p>',
        '<svg><p tal:replace="nothing">x</p>',
        '<svg><p tal:omit-tag="True">x</p>',
        '<svg><p tal:omit-tag="">x</p>',
        '<svg><g tal:content="nothing"><p>x</p></g>',
        '<svg><g tal:on-error="nothing"><p/>${1/0}</g>',
        '<svg><p tal:on-error="nothing">${1/0}</p>',
        '<svg><g tal:switch="1"><g tal:case="2"><p/></g></g>',
        '<svg><g i18n:translate=""><b i18n:name="n">x</b></g>',
        # What holds it may be an element whose HTML ends with it.
        '<svg><foreignObject tal:omit-tag="False"><p>x</p></foreignObject>',
        '<svg><title tal:omit-tag="False"><b>x</b></title>',
        '<math><mi tal:omit-tag="False"><b>x</b></mi>',
        '<math><annotation-xml encoding="${html}"><p>x</p></annotation-xml>',
        '<math><annotation-xml encoding="text&#47;html"><p>x</p></annotation-xml>',
        '<math><annotation-xml tal:attributes="encoding html"><p>x</p></annotation-xml>',
        # It can't be told: a macro and a slot may hold anything, and the inner `</svg>` ends the outer
        # one if it is still open.
        '<svg metal:define-macro="m"><g metal:define-slot="s"><p/></g>',
        '<svg><g metal:define-macro="m"><p/></g>',
        '<svg><foreignObject><svg><br/></svg></foreignObject>',
        # An `<svg>` in a `<math>` is only an element of that name, and so is its `<title>`'s HTML.
        '<svg><p tal:condition="True"/><math><title><style><a title=${v}>x</a></style></title></math>',
        '<svg><g tal:repeat="i (1, 2)"><math><title><style><a title=${v}>x</a></style></title></math><p/></g>',
    ],
)
def test_an_svg_goes_on_after_html_it_may_hold(before: str) -> None:
    end = '</math>' if before.startswith('<math>') else '</svg>'
    source = f'{before}<style><a title=${{v}}>x</a></style>{end}'
    got = chameleon_rs.PageTemplate(source)(v='x onmouseover=alert(1)', html='text/html')
    assert '<a title="x onmouseover=alert(1)">' in got
    assert '<a title=x' not in got


STYLE = '<style><a title=${v}>x</a></style>'


@pytest.mark.parametrize(
    'source',
    [
        # What comes before a slot's content in a macro call isn't written, nor what is around it.
        '<svg metal:use-macro="m"><p>note</p><g metal:fill-slot="s">{}</g></svg>',
        '<svg metal:use-macro="m"><p><g metal:fill-slot="s">{}</g></p></svg>',
        '<svg metal:use-macro="m"><title><g metal:fill-slot="s">{}</g></title></svg>',
        '<svg><g metal:use-macro="m"><p>note</p><g metal:fill-slot="s">{}</g></g></svg>',
        '<svg><p metal:use-macro="m"><g metal:fill-slot="s">{}</g></p></svg>',
        '<svg metal:define-macro="n" metal:extend-macro="m"><p>note</p><g metal:fill-slot="s">{}</g></svg>',
        '<b metal:use-macro="m"><style><metal:g fill-slot="s"><a title=${v}>x</a></metal:g></style></b>',
        # A macro is written elsewhere too.
        '<svg><p/><g metal:define-macro="n">{}</g></svg>',
        '<svg><p/><style><a metal:define-macro="n" title=${v}>x</a></style></svg>',
        '<svg><g metal:define-macro="n"><title>{}</title></g></svg>',
        '<svg><b metal:use-macro="m"><g metal:define-macro="n">{}</g></b><g metal:use-macro="macros[\'n\']"/></svg>',
        '<svg><p/><b metal:use-macro="m"><g metal:define-macro="n">{}</g></b><g metal:use-macro="macros[\'n\']"/></svg>',
        # A translation may leave out the first name.
        '<svg><g i18n:translate=""><b i18n:name="a">x</b><g i18n:name="b">{}</g></g></svg>',
        # A tag that may not be written.
        '<math tal:repeat="i (1, 2)"><mi><b/><mglyph>{}</mglyph></mi></math>',
        '<math><annotation-xml><svg tal:omit-tag="True"><title>{}</title></svg></annotation-xml></math>',
        '<style tal:omit-tag="True"><a title=${v}>x</a></style>',
    ],
)
def test_where_it_cannot_be_told_a_value_gets_its_quotes(source: str) -> None:
    macro = chameleon_rs.PageTemplate('<svg metal:define-macro="m"><g metal:define-slot="s"/></svg>').macros['m']
    got = chameleon_rs.PageTemplate(source.replace('{}', STYLE))(v='x onmouseover=alert(1)', m=macro)
    assert '<a title="x onmouseover=alert(1)">' in got
    assert '<a title=x' not in got


def test_script_is_where_the_tag_is_written() -> None:
    """Not where a slot or a macro puts it (docs-source/user_guide/security.qmd)."""
    layout = chameleon_rs.PageTemplate('<script metal:define-macro="m"><metal:s define-slot="js"/></script>')
    page = '<b metal:use-macro="layout.macros[\'m\']"><metal:s fill-slot="js">"<a href=${v}>"</metal:s></b>'
    assert chameleon_rs.PageTemplate(page)(layout=layout, v='ab') == '<script>"<a href="ab">"</script>'
