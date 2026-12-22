"""Render-time errors (Phase 6a): `tal:on-error`, Chameleon's error tracking
(`rcontext['__error__']`) and the formatted `RenderError`, global `tal:repeat`, and
`<?python ?>` code blocks, each rendered by both engines and compared: the output, or the
exception's type and its whole message (object addresses and generated ids normalized).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional, cast

import chameleon
import chameleon.zpt.template
import chameleon_rs
import chameleon_rs.exc
import pytest

ADDRESS = re.compile(r'0x[0-9a-fA-F]+')
BACKUP = re.compile(r'__backup_(\w+?)_\d+')


def canon(text: str) -> str:
    text = ADDRESS.sub('0x?', text)
    text = BACKUP.sub(r'__backup_\1_?', text)
    return text.replace('chameleon_rs.', 'chameleon.')


def outcome(engine: Any, source: str, template_class: Any = None, **kw: Any) -> tuple[Any, ...]:
    cls = template_class or engine.PageTemplate
    try:
        return ('ok', canon(cls(source)(**kw)))
    except Exception as e:  # noqa: BLE001 - comparing exceptions across engines
        return ('raise', type(e).__name__, canon(str(e)))


def same(source: str, **kw: Any) -> tuple[Any, ...]:
    want = outcome(chameleon, source, **kw)
    got = outcome(chameleon_rs, source, **kw)
    assert got == want, source
    return got


def test_on_error_leaks_a_failed_bodys_defines_and_loop_names() -> None:
    # Chameleon's generated code has no try/finally: dropping, not restoring (plan.md).
    source = '<div tal:on-error="x"><p tal:define="x 2"><b tal:repeat="i [7]">${i}${1/0}</b></p></div>|${x}|${i}'
    assert same(source) == ('ok', '<div>2</div>|2|7')


ON_ERROR = [
    '<div tal:on-error="string:ERR"><span tal:define="v 1">${1/0}</span></div>|${v}',
    '<p tal:on-error="error">${1/0}</p>|${error.type.__name__}|${error.value}|${error.lineno}|${error.offset}',
    '<p tal:on-error="structure string:&lt;b&gt;"><i>${1/0}</i></p>',
    '<p tal:on-error="nothing"><i>${1/0}</i></p>',
    '<p tal:on-error="default"><i>${1/0}</i></p>',
    '<p tal:on-error="1/0"><i>${1/0}</i></p>',
    '<p tal:on-error="string:a" tal:omit-tag="">x${1/0}</p>',
    '<p tal:on-error="string:a" tal:omit-tag="True">x${1/0}</p>',
    '<p tal:on-error="string:a" tal:omit-tag="False">x${1/0}</p>',
    '<p tal:on-error="string:a" tal:replace="1/0">x</p>',
    '<p tal:on-error="string:a" tal:content="1/0" />',
    '<p tal:on-error="string:a" tal:content="1/0">x</p>',
    '<tal:p tal:on-error="string:a">x${1/0}</tal:p>',
    '<tal:p on-error="string:a">x${1/0}</tal:p>',
    '<p tal:on-error="string:outer"><b tal:on-error="1/0">${1/0}</b></p>',
    '<p tal:on-error="string:a" tal:repeat="i [1,2]">${i}${1/(i-2)}</p>',
    '<p tal:repeat="i [1, 0, 2]" tal:on-error="string:E${i}">${1/i}</p>',
    '<p tal:on-error="string:a" tal:define="global g 5">${1/0}</p>${g}',
    '<p tal:on-error="string:a" tal:condition="1/0">x</p>',
    '<p tal:on-error="string:A">a<b tal:on-error="string:x">B</b>C${1/0}</p>',
    '<p tal:on-error="string:E${error.lineno},${error.offset}">a<b tal:on-error="string:x">B</b>C${y}</p>',
    '<i tal:on-error="string:1">${a}</i><i tal:on-error="string:2">ok</i><i tal:on-error="string:3">${c}</i>',
    '<p tal:define="x 1"/><p tal:on-error="string:E" tal:define="x 2">${1/0}</p>${x}',
    '<p class="c" id="i" tal:on-error="string:E">${1/0}</p>',
    '<p class="c" tal:attributes="title 1/0" tal:on-error="string:E">x</p>',
    '<p tal:attributes="title 1/0" tal:on-error="string:E" a="1">x</p>',
    '<br class="c" tal:on-error="string:E" title="${1/0}" />',
    '<p tal:on-error="string:E" tal:switch="1"><b tal:case="1">${1/0}</b></p>|${1}',
    '<p tal:on-error="string:E" tal:attributes="title 1/0" tal:omit-tag="">x</p>',
    '<p tal:on-error="python: str(error.type)">${undefined}</p>',
    '<p tal:on-error="error.value">${{}["k"]}</p>',
    '<p tal:on-error="text string:&lt;b&gt;">${1/0}</p>',
    '<div tal:on-error="string:E"><input checked="${1/0}" /></div>',
    '<div tal:on-error="string:E"><p tal:repeat="i 5">${i}</p></div>',
    '<div tal:on-error="string:E${repeat.i.index}"><p tal:repeat="i [1, 2]">${i}${1 / (i - 2)}</p></div>',
    '<div tal:on-error="string:E"><?python 1/0 ?></div>',
    '<div tal:on-error="string:E" tal:define="r rcontext"><p>${1/0}</p></div>${r}',
]


@pytest.mark.parametrize('source', ON_ERROR)
def test_on_error(source: str) -> None:
    same(source)


def test_on_error_catches_exceptions_only() -> None:
    class Stop(BaseException):
        pass

    def stop() -> None:
        raise Stop

    for engine in (chameleon, chameleon_rs):
        with pytest.raises(Stop):
            engine.PageTemplate('<p tal:on-error="string:E">${stop()}</p>')(stop=stop)


def test_on_error_handler_is_called_with_the_exception() -> None:
    for engine in (chameleon, chameleon_rs):
        seen: list[BaseException] = []
        template = engine.PageTemplate('<tal:b on-error="string:error">${test}</tal:b>', on_error_handler=seen.append)
        assert template() == 'error'
        assert [type(e).__name__ for e in seen] == ['NameError']
        # The scope's `__on_error_handler` is the one used.
        seen2: list[BaseException] = []
        assert engine.PageTemplate('<b tal:on-error="string:E">${1/0}</b>')(__on_error_handler=seen2.append)
        assert [type(e).__name__ for e in seen2] == ['ZeroDivisionError']


def test_a_failing_error_handler_propagates() -> None:
    def handler(e: BaseException) -> None:
        raise KeyError('from handler')

    for engine in (chameleon, chameleon_rs):
        with pytest.raises(KeyError, match='from handler'):
            engine.PageTemplate('<b tal:on-error="string:E">${1/0}</b>', on_error_handler=handler)()


ERRORS = [
    '<p tal:content="not: 1/0">x</p>',
    '<p tal:content="exists: 1/0">x</p>',
    '<p tal:content="exists: not: 1/0">x</p>',
    '<p tal:content="string:a${1/0}b">x</p>',
    '<p tal:content="string:a${x}b${1/0}">x</p>',
    '<p tal:content="x | 1/0">x</p>',
    '<p tal:content="1/0 | x">x</p>',
    '<p tal:content="x | not: 1/0">x</p>',
    '<p tal:content="structure: 1/0">x</p>',
    '<p>${x}${1/0}</p>',
    '<p>${1}${1/0}</p>',
    '<p title="${x} ${1/0}">a</p>',
    '<p tal:content=" 1/0 ">x</p>',
    '<p tal:define="a 1; b 1/0">x</p>',
    '<p tal:repeat="i 1/0">x</p>',
    '<p tal:repeat="i 5">x</p>',
    '<p tal:repeat="i [1,2]">${i}</p><p tal:define="x 1/0"/>',
    '<p tal:repeat="(a, b) [1]">x</p>',
    '<p tal:attributes="title 1/0">x</p>',
    '<p tal:attributes="d">x</p>',
    '<p tal:condition="1/0">x</p>',
    '<p tal:switch="1/0"><b tal:case="1">x</b></p>',
    '<p tal:omit-tag="1/0">x</p>',
    '<p tal:replace="1/0">x</p>',
    '<p>é\nü\n  ${1/0}</p>',
    '<p tal:define="d {}">${d.missing}</p>',
    '<p tal:content="python: [x for x in undefined_name]">x</p>',
    '<p tal:define="global g 2">${g}${1/0}</p>',
    '<p tal:define="v 1">${v}${repeat.missing}</p>',
    '<p>${b"\\xff"}</p>',
    '<p tal:content="b\'\\xff\'"/>',
    '<p tal:content="import:no.such.module">x</p>',
    '${"x" * 70}${1/0}',
    # A position-less expression (a processing instruction's) sets no token: the previous
    # one counts. Two of them crash Chameleon's compiler.
    '<p tal:define="a 1">${a}</p><?php ${1/0} ?>',
    '<p>${1}</p><?php ${2} ${1/0} ?>',
    '<?php ${} ${2} ?>',
    '<?php ${2} $${3} ?>',
    # Nested tokens are those of the site's latest evaluation.
    '<p tal:repeat="i [0, 1]" tal:content="i | not: 1/0">${1/i}</p>',
    '<b tal:repeat="i [0, 1]"><p tal:content="python: i or None | not: 1/0">x</p>${1/i}</b>',
    '<p tal:repeat="i [1, 0]" tal:content="string:${i}${1/i}"/>',
    '<p tal:repeat="i [1, 0]" tal:on-error="string:E${error.offset}"><i tal:content="not: i"/>${1/i}</p>',
]


@pytest.mark.parametrize('source', ERRORS)
def test_render_errors_are_formatted_like_chameleons(source: str) -> None:
    same(source)


def test_render_error_type_and_bases() -> None:
    for engine in (chameleon, chameleon_rs):
        with pytest.raises(ZeroDivisionError) as info:
            engine.PageTemplate('<p tal:define="d 1">${1/0}</p>')(x=1)
        exc = info.value
        assert type(exc).__name__ == 'ZeroDivisionError'
        assert type(exc).__bases__ == (ZeroDivisionError, engine.exc.RenderError)
        assert exc.args == ('division by zero',)
        assert isinstance(exc.__context__, ZeroDivisionError)
        assert 'NameError' not in str(exc)


def test_render_error_argument_values() -> None:
    kw = {'s': 'x' * 80 + '\n', 'n': 5, 'f': 1.5, 'd': {'a': 1}, 'o': object(), 'fn': len}
    for source in ('<p tal:define="a s">${1/0}</p>', '<p tal:define="global g 1">${undefined}</p>'):
        assert outcome(chameleon_rs, source, **kw) == outcome(chameleon, source, **kw)


def test_a_custom_value_repr_is_used() -> None:
    class Template(chameleon_rs.PageTemplate):
        value_repr = staticmethod(lambda value: '<hidden>')

    with pytest.raises(NameError) as info:
        Template('${x}')(secret='s')
    assert 'secret: <hidden>' in str(info.value)


def test_uncopyable_exceptions_are_raised_unformatted() -> None:
    class Difficult(Exception):
        def __init__(self) -> None:
            super().__init__()

    def raise_it() -> None:
        raise Difficult

    for engine in (chameleon, chameleon_rs):
        with pytest.raises(Difficult) as info:
            engine.PageTemplate('${f()}')(f=raise_it)
        assert '- Expression:' in str(info.value)


def test_errors_are_recorded_in_rcontext() -> None:
    kept: list[dict[str, Any]] = []

    def keep(r: dict[str, Any]) -> str:
        kept.append(r)
        return ''

    for engine in (chameleon, chameleon_rs):
        kept.clear()
        with pytest.raises(ZeroDivisionError) as info:
            engine.PageTemplate('${keep(rcontext)}\n  <p tal:content="1/0"/>')(keep=keep)
        [(token, line, column, filename, exc)] = kept[0]['__error__']
        assert (str(token), line, column, filename) == ('1/0', 2, 18, '<string>')
        assert exc is info.value.__context__


def test_formatted_errors_of_nested_renders_are_extended() -> None:
    for engine in (chameleon, chameleon_rs):
        inner = engine.PageTemplate('<b>${1/0}</b>')
        outer = engine.PageTemplate('<p>\n${inner()}</p>')
        with pytest.raises(ZeroDivisionError) as info:
            outer(inner=inner)
        text = canon(str(info.value))
        assert text.count('- Expression:') == 2
        assert '"inner()"' in text
        assert '"1/0"' in text


def test_file_templates_show_the_source_line(tmp_path: Path) -> None:
    path = tmp_path / 'page.pt'
    path.write_text(
        '<html>\n  <body>\n    <p class="x" tal:content="items[3].title | missing">x</p>\n  </body>\n</html>\n'
    )
    want = outcome(chameleon, str(path), template_class=chameleon.zpt.template.PageTemplateFile, items=[])
    got = outcome(chameleon_rs, str(path), template_class=chameleon_rs.PageTemplateFile, items=[])
    assert got == want
    assert ' - Source:     ' in got[2]


def test_recursion_errors_are_not_formatted(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'me.pt').write_text('<b>${render_partial("me.pt")}</b>')
    with pytest.raises(RecursionError) as info:
        chameleon_rs.PageTemplateFile(str(tmp_path / 'me.pt'))()
    assert '- Expression:' not in str(info.value)
    # An on-error handler doesn't catch it (Chameleon's #462).
    (tmp_path / 'page.pt').write_text('<p tal:on-error="string:deep">${render_partial("me.pt")}</p>')
    with pytest.raises(RecursionError):
        chameleon_rs.PageTemplateFile(str(tmp_path / 'page.pt'))()


GLOBAL_REPEAT = [
    '<p tal:repeat="global i [1,2]">${i}</p>${i}',
    '<p tal:repeat="global i []">${i}</p>${i}',
    '<div tal:on-error="string:E${rcontext}"><p tal:repeat="global i [1,2]">${i}</p></div>${i}|${rcontext}',
    '<div tal:on-error="string:E"><p tal:repeat="global (a, b) [(1, 2), (3, 4)]">${a}</p></div>${a}${b}|${rcontext}',
    '<div tal:on-error="string:E"><p tal:repeat="global i iter([1])">${i}</p></div>${repeat.i.length}',
    '<div tal:on-error="string:E"><p tal:repeat="global (a, b) [iter((1, 2))]">${a}${b}</p></div>${rcontext}',
]


@pytest.mark.parametrize('source', GLOBAL_REPEAT)
def test_global_repeat(source: str) -> None:
    same(source)


CODE_BLOCKS = [
    '<?python x = 1 ?>${x}',
    '<?python def f(i): return i + 1 ?>${f(2)}|${i | 0}',
    '<?python def f(i): return i + 1 ?><p tal:repeat="i [1]">${i | 0}</p>',
    '<?python import os ?>${os.sep}',
    '<?python import os.path as p ?>${p.sep}',
    '<?python x = ?>',
    '<?python 1/0 ?>',
    '<?python\n    a = 1\n  b = 2 ?>',
    '<p tal:condition="False"><?python def g(): return 1 ?></p>${g()}',
    '<p tal:condition="False"><?python import os ?></p><?python print(os) ?>',
    '<?python y = [a for a in (1, 2)] ?>${y}|${a}',
    '<?python def f(): return foo ?><p tal:define="foo 3">${f()}</p>',
    '<?python\n  for q in range(2):\n    pass\n?>${q}',
    '<?python translate = None ?>${1}',
    '<?python def f(x=lambda z: z): return x(3) ?>${f()}${z | 9}',
    '<p tal:define="x 5"><?python x = x + 1 ?>${x}</p>${x | 0}',
    # Attributes in a code block are Python's: assigned, deleted, and never read as items
    # (`obj.name` falling back to `obj['name']` is the expressions').
    '<?python\nimport types\nx = types.SimpleNamespace()\nx.a = 1\nx.a += 2\n?>${x.a}',
    '<?python\nimport types\nx = types.SimpleNamespace(a=1)\ndel x.a\n?>${hasattr(x, "a")}',
    '<?python\nimport types\nx = types.SimpleNamespace(a=1)\nfor x.a in [5]:\n    pass\n?>${x.a}',
    '<?python\nd = {"k": 1}\ny = d.k\n?>${y}',
    '<?python\ndef f(d):\n    return d.k\n?>${f({"k": 1})}|${{"k": 1}.k}',
    '<?python def f(i): return i ?>${f(1)}<?python i = 4 ?>${i}${econtext["i"]}',
    '<?python def f(i): return i ?><p tal:define="i 3">${i}</p>',
    '<?python def f(len): return 1 ?>${len("ab")}',
    '<?python def f(): return 1 ?><p title="${f()}" tal:attributes="class f()">${f() + 1}</p>',
    '<?python def f(): return 1 ?><p tal:repeat="x [f()]" tal:content="x">${f()}</p>',
    '<?python def f(): return rcontext ?>${f()}',
    '<?python def f(): return econtext["v"] ?><p tal:define="v 7">${f()}</p>',
    '<div>\n  <?python numbers = map(str, range(1, 10)) ?>\n  ${", ".join(numbers)}\n</div>',
    '<?python import sys ?><?python x = sys.maxsize > 0 ?>${x}',
    '<?python g = (lambda: undefined_thing)() ?>',
    '<p tal:on-error="string:E${error.lineno}:${error.offset}">\n<?python 1/0 ?></p>',
]


@pytest.mark.parametrize('source', CODE_BLOCKS)
def test_code_blocks(source: str) -> None:
    same(source)


def test_code_block_namespaces_are_per_render() -> None:
    template = chameleon_rs.PageTemplate('${g() | 0}<?python def g(): return 1 ?>')
    reference = chameleon.PageTemplate('${g() | 0}<?python def g(): return 1 ?>')
    for _ in range(2):
        assert outcome(chameleon_rs, '') and template() == reference()


def test_errors_inside_partials_are_recorded_in_their_own_render(tmp_path: Path, configured: Path) -> None:
    # As chameleon_partials' nested `render`: the partial's frames record into its own
    # `rcontext`; the page's gets only the page's frames (none here: the error was caught).
    kept: list[dict[str, Any]] = []
    (tmp_path / 'inner.pt').write_text('<i>\n${1/0}</i>')
    (tmp_path / 'page.pt').write_text('<p tal:on-error="string:E">${render_partial("inner.pt")}</p>${keep(rcontext)}')

    def keep(r: dict[str, Any]) -> str:
        kept.append(r)
        return ''

    assert chameleon_rs.PageTemplateFile(str(tmp_path / 'page.pt'))(keep=keep) == '<p>E</p>'
    assert '__error__' not in kept[0]


def test_deferred_syntax_errors_report_their_own_token() -> None:
    # Non-strict mode: `TokenRef(exc.token)` precedes the raise.
    for engine in (chameleon, chameleon_rs):
        with pytest.raises(engine.exc.ExpressionError):
            engine.PageTemplate('<p>${1 +}</p>', strict=False)()
    source = '<p tal:on-error="string:E${error.lineno}:${error.offset}">\n  ${a +}</p>'
    want = chameleon.PageTemplate(source, strict=False)()
    assert chameleon_rs.PageTemplate(source, strict=False)() == want == '<p>E2:4</p>'


def test_caught_errors_cost_does_not_grow_with_the_template() -> None:
    # The error path resolves its token from a table built at compile time; it once rebuilt
    # the line index and scanned the source per caught error (287x Chameleon on 421 KB).
    import timeit

    body = (
        '<p>' + 'é' * 10 + '\n' + 'x' * 400_000 + '\n</p>'
        '<i tal:repeat="i items"><b tal:on-error="string:E">${1/0}</b></i>' + '<p>q</p>\n' * 200
    )
    items = range(2000)
    times = {}
    for engine in (chameleon, chameleon_rs):
        template = engine.PageTemplate(body)
        template(items=[1])
        times[engine.__name__] = min(timeit.repeat(lambda t=template: t(items=items), number=1, repeat=3))
    # Generous: we measure about 0.6x Chameleon; a per-error scan of the source is 100x+.
    assert times['chameleon_rs'] < 5 * times['chameleon'] + 0.005, times


# An `on-error` fallback whose static attribute has a filter from `tal:attributes` makes
# Chameleon's compiler use `None` as an AST node, which fails (`AttributeError`) only when the
# generated code is processed, after every expression of the template compiled: an invalid
# expression anywhere in the template is reported instead (found by the async render fuzzer).
FALLBACK_FILTER_ERRORS = [
    ('<p a="1" tal:on-error="string:E" tal:attributes="x; v | 1/z"></p>', 'ExpressionError'),
    ('<p a="1" tal:on-error="string:E" tal:attributes="x; v | "></p>', 'ExpressionError'),
    ('<p a="1" tal:on-error="string:E" tal:attributes="x; v 1/"></p>', 'ExpressionError'),
    ('<p a="1" tal:on-error="string:E" tal:attributes="x">${1/}</p>', 'ExpressionError'),
    ('<p a="1" tal:on-error="${1/}" tal:attributes="x"></p>', 'ExpressionError'),
    ('<div><p a="1" tal:on-error="string:E" tal:attributes="x"></p><b tal:content="| 1/z"/></div>', 'ExpressionError'),
    ('<div><b tal:content="| 1/z"/><p a="1" tal:on-error="string:E" tal:attributes="x"></p></div>', 'ExpressionError'),
    ('<p a="1" tal:on-error="string:E" tal:attributes="x"><i tal:define="econtext 1"/></p>', 'TranslationError'),
    ('<p a="1" tal:on-error="string:E" tal:attributes="x"><i metal:use-macro="1/"/></p>', 'ExpressionError'),
]


@pytest.mark.parametrize(('source', 'kind'), FALLBACK_FILTER_ERRORS)
def test_an_expression_error_beside_a_fallback_with_static_attributes(source: str, kind: str) -> None:
    assert same(source)[:2] == ('raise', kind)


@pytest.mark.parametrize(
    ('source', 'want'),
    [
        ('<p a="1" tal:on-error="string:E" tal:attributes="x"></p>', '<p a="1">E</p>'),
        ('<p a="1" tal:on-error="string:E" tal:attributes="a; v 1"></p>', '<p a="1">E</p>'),
        # What the dictionary would have replaced, a computed one and a translated one.
        ('<p a="1" b="2" tal:on-error="string:E" tal:attributes="b c; x">t</p>', '<p a="1">E</p>'),
        ('<p a="1" b="${y}" c="3" tal:on-error="string:E" tal:attributes="x">t</p>', '<p a="1" c="3">E</p>'),
        (
            '<p title="t" a="1" i18n:attributes="title" tal:on-error="string:E" tal:attributes="x">t</p>',
            '<p a="1">E</p>',
        ),
        ('<div><p a="1" tal:on-error="string:E" tal:attributes="d">${1/0}</p></div>', '<div><p a="1">E</p></div>'),
    ],
)
def test_a_fallback_keeps_the_static_attributes_beside_a_dictionary(source: str, want: str) -> None:
    # Chameleon's #449: the fallback kept filters on dictionaries it never evaluates, and the
    # template didn't compile (`AttributeError: 'NoneType' object has no attribute '_fields'`).
    assert same(source, c=3, d={'a': 2}) == ('ok', want)


DEEP_SHAPES = {
    'elements': lambda n: '<div>' * n + 'x' + '</div>' * n,
    'tal': lambda n: '<div tal:condition="1">' * n + 'x' + '</div>' * n,
    'not': lambda n: '${' + 'not:' * n + '1}',
    'string': lambda n: '${string:' * n + 'x' + '}' * n,
    'string-attr': lambda n: '<p tal:attributes="a ' + 'string:${' * n + 'x' + '}' * n + '"/>',
    'sum': lambda n: '${' + '+'.join(['1'] * n) + '}',
    'attribute': lambda n: '${x' + '.real' * n + '}',
}


@pytest.mark.parametrize('stack', [256, 2048], ids=['256K', '2M'])
@pytest.mark.parametrize('shape', DEEP_SHAPES)
def test_deep_nesting_is_a_recursion_error_not_a_crash(shape: str, stack: int) -> None:
    # Security: a native stack overflow kills the process (SIGSEGV); Chameleon raises
    # RecursionError. In a subprocess, on a 2 MiB thread (Rust's default, servers' worker
    # threads) and a small one (what's left matters, not only what a compile used): every
    # depth either compiles or raises.
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(f"""
        import threading, chameleon_rs
        from tests.python.test_errors import DEEP_SHAPES
        results = []
        def run():
            for n in (300, 3000, 100_000):
                try:
                    chameleon_rs.PageTemplate(DEEP_SHAPES[{shape!r}](n))(x=1)
                    results.append('ok')
                except RecursionError:
                    results.append('RecursionError')
        threading.stack_size({stack} * 1024)
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
        print(results)
    """)
    root = Path(__file__).parents[2]
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, cwd=root, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().endswith("'RecursionError']"), done.stdout


DEEP_SOURCES = {
    'parentheses': '${' + '(' * 190 + '1' + ')' * 190 + '}',
    'lists': '${' + '[' * 95 + ']' * 95 + '}',
    'negation': '${' + '-' * 5900 + '1}',
    'lambda': '${(' + 'lambda:' * 1000 + '1)}',
    'conditional': '${' + '1 if 1 else ' * 5900 + '1}',
    'code block': '<?python x = ' + '-' * 5900 + '1 ?>',
    'code block sum': '<?python x = ' + '+'.join(['y'] * 5900) + ' ?>',
    'fallback': '${[' + '+'.join(['x'] * 900) + ' for _ in "a"]}',
    'constants': '${' + '+'.join(['1'] * 900) + '}',
    # Compiled twice: the tree is refused, and then its source.
    'refused tree': '${(z := ' + '+'.join(['y'] * 480) + ')}',
}


def compile_on_a_small_stack(source: str, kib: int, recursion_limit: int) -> str:
    """'ok' or the error's name, from a process of its own: an overflow kills it."""
    import subprocess
    import sys

    code = (
        'import sys, threading, chameleon_rs\n'
        'sys.setrecursionlimit(int(sys.argv[3]))\n'
        'def run():\n'
        '    try:\n'
        '        chameleon_rs.PageTemplate(sys.argv[1])\n'
        '        print("ok")\n'
        '    except (RecursionError, MemoryError, SyntaxError, chameleon_rs.exc.TemplateError) as e:\n'
        '        print(type(e).__name__)\n'
        'threading.stack_size(int(sys.argv[2]) * 1024)\n'
        'thread = threading.Thread(target=run)\n'
        'thread.start()\n'
        'thread.join()\n'
    )
    done = subprocess.run(
        [sys.executable, '-c', code, source, str(kib), str(recursion_limit)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and done.stdout, (done.returncode, done.stderr[-2000:])
    return done.stdout.strip()


# 4,224 KiB: just over the most stack the compile asks for.
@pytest.mark.parametrize('recursion_limit', [1000, 20_000])
@pytest.mark.parametrize('kib', [192, 256, 512, 2048, 4224])
@pytest.mark.parametrize('source', DEEP_SOURCES.values(), ids=DEEP_SOURCES)
def test_deep_python_does_not_overflow_a_small_stack(source: str, kib: int, recursion_limit: int) -> None:
    # Before 3.14, CPython's parser and compiler recurse to a fixed depth whatever stack is left:
    # `ast.parse` of these killed the process on a small thread (Chameleon's too).
    compile_on_a_small_stack(source, kib, recursion_limit)


def test_a_few_parentheses_compile_on_a_small_stack() -> None:
    assert compile_on_a_small_stack('${' + '(' * 40 + '1' + ')' * 40 + '}', 192, 1000) == 'ok'


@pytest.mark.parametrize('shape', DEEP_SHAPES)
def test_nesting_chameleon_compiles_compiles_here_too(shape: str) -> None:
    # Chameleon's own limit at the default recursion limit is 121-321 levels by shape.
    source = DEEP_SHAPES[shape](330 if shape in {'not'} else 250 if shape in {'string', 'string-attr', 'sum'} else 165)
    chameleon_rs.PageTemplate(source)(x=1)


def test_the_element_parser_api_raises_on_deep_nesting() -> None:
    # `chameleon_rs.parser.ElementParser` converted its tree recursively, unguarded (SIGBUS).
    import subprocess
    import sys

    code = (
        'from chameleon_rs.tokenize import iter_xml\n'
        'from chameleon_rs.parser import ElementParser\n'
        'src = "<div>" * 100_000 + "</div>" * 100_000\n'
        'try:\n'
        '    list(ElementParser(iter_xml(src), {"xmlns": "http://www.w3.org/XML/1998/namespace"}))\n'
        '    print("ok")\n'
        'except RecursionError:\n'
        '    print("RecursionError")\n'
    )
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=False)
    assert (done.returncode, done.stdout.strip()) == (0, 'RecursionError'), done.stderr[-2000:]


def test_ordinary_templates_compile_on_a_small_thread_stack() -> None:
    # The stack check needs only a little left: Chameleon compiles these on 128 KiB threads on
    # macOS, the wheels on 144 (their frames are larger than a development build's). On Linux the C
    # library takes part of a thread's stack.
    import sys
    import threading

    source = '<div tal:repeat="i items"><p tal:content="i" class="${i}">x</p></div>' * 20
    source = '<div>' * 20 + source + '${len(items)}' + '</div>' * 20
    results: list[Any] = []

    def run() -> None:
        try:
            results.append(chameleon_rs.PageTemplate(source)(items=[1, 2]))
        except BaseException as e:  # noqa: BLE001 - reported below
            results.append(e)

    old = threading.stack_size((144 if sys.platform == 'darwin' else 192) * 1024)
    try:
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(old)
    assert isinstance(results[0], str), results[0]
    assert results[0] == chameleon.PageTemplate(source)(items=[1, 2])


# -- Errors through slot bodies (malthe/chameleon#447, #291, #259) --------------------------

SLOT_PAGE = """<div metal:use-macro="macro">
    <div metal:fill-slot="content"
          tal:condition="value()">
    </div>
</div>"""
SLOT_MACRO = """<div metal:define-macro="macro">
    <p tal:content="value2"></p>
    <div metal:define-slot="content"></div>
</div>"""
SLOT_MACRO_EMPTY = """<div metal:define-macro="macro">
    <div metal:define-slot="content"></div>
</div>"""
SLOT_INNER = """<div metal:define-macro="inner">
    <i tal:content="value2"></i>
    <s metal:define-slot="deep"></s>
</div>"""
SLOT_AFTER = """<div metal:define-macro="macro">
    <div metal:define-slot="content"></div>
    <p tal:content="1/0"></p>
</div>"""
ENTRY = re.compile(r' - Expression: +"(.*)"\n - Filename: +(.+)\n - Location: +\(line (\d+): col (\d+)\)')


def slot_error_entries(engine: Any, page: str, macro: str, **kw: Any) -> tuple[str, list[tuple[str, ...]]]:
    """The error type and its `(expression, filename, line, column)` entries, innermost first."""
    template = engine.PageTemplate(page, filename='page.pt')
    kw = {
        'macro': engine.PageTemplate(macro, filename='macro.pt').macros['macro'],
        'inner': engine.PageTemplate(SLOT_INNER, filename='inner.pt').macros['inner'],
        'value': lambda: 7 / 0,
        'value2': 'Hi',
        **kw,
    }
    with pytest.raises(Exception) as info:
        template(**kw)
    return type(info.value).__name__, ENTRY.findall(str(info.value))


def bad_translate(msgid: Any, **kw: Any) -> str:
    raise RuntimeError('translate failed')


USE_MACRO = ('macro', 'page.pt', '1', '22')


@pytest.mark.own_slot_error_sites
@pytest.mark.parametrize(
    ('page', 'macro', 'kw', 'chameleons', 'ours'),
    [
        # #447's first experiment: the macro has no expression before the slot.
        pytest.param(
            SLOT_PAGE,
            SLOT_MACRO_EMPTY,
            {},
            [USE_MACRO],
            [('value()', 'page.pt', '3', '25'), USE_MACRO],
            id='fill-condition',
        ),
        # #447's second: Chameleon names the macro's last expression, which didn't fail.
        pytest.param(
            SLOT_PAGE,
            SLOT_MACRO,
            {},
            [('value2', 'macro.pt', '2', '20'), USE_MACRO],
            [('value()', 'page.pt', '3', '25'), USE_MACRO],
            id='stale-macro-expression',
        ),
        # A macro called in a fill, failing in its own fill: the whole path, in page.pt.
        pytest.param(
            '<div metal:use-macro="macro">\n  <b metal:fill-slot="content"><x metal:use-macro="inner">'
            '<y metal:fill-slot="deep">${1/0}</y></x></b>\n</div>',
            SLOT_MACRO,
            {},
            [('value2', 'inner.pt', '2', '20'), ('value2', 'macro.pt', '2', '20'), USE_MACRO],
            [('1/0', 'page.pt', '2', '86'), ('inner', 'page.pt', '2', '51'), USE_MACRO],
            id='nested-fill',
        ),
        # A fill failing outside any expression of its own records nothing.
        pytest.param(
            '<div metal:use-macro="macro">\n  <b metal:fill-slot="content" i18n:translate="">hello</b>\n</div>',
            SLOT_MACRO,
            {'translate': bad_translate},
            [('value2', 'macro.pt', '2', '20'), USE_MACRO],
            [USE_MACRO],
            id='translate-in-fill',
        ),
        # An error in the macro itself, after its slot rendered: unchanged.
        pytest.param(
            '<div metal:use-macro="macro">\n  <b metal:fill-slot="content">${value2}</b>\n</div>',
            SLOT_AFTER,
            {},
            [('1/0', 'macro.pt', '3', '20'), USE_MACRO],
            [('1/0', 'macro.pt', '3', '20'), USE_MACRO],
            id='after-the-slot',
        ),
    ],
)
def test_error_in_a_slot_body_names_its_expression(
    page: str, macro: str, kw: dict[str, Any], chameleons: list[tuple[str, ...]], ours: list[tuple[str, ...]]
) -> None:
    """malthe/chameleon#447 (also #291, #259): a fill's function has no `except` of its own, so
    Chameleon never records the fill's failing expression, and the macro that rendered the slot
    records its last expression, which had nothing to do with the error. chameleon_rs records
    the fill's expression and drops the stale one. The differential tests compare Chameleon's
    recording (conftest.py)."""
    kind, entries = slot_error_entries(chameleon, page, macro, **kw)
    assert entries == chameleons
    assert slot_error_entries(chameleon_rs, page, macro, **kw) == (kind, ours)


@pytest.mark.own_slot_error_sites
def test_error_in_a_slot_body_from_a_file(tmp_path: Path) -> None:
    """The Plone shape of malthe/chameleon#291: a page filling a layout's slot, loaded from
    files. The message leads with the fill's failing expression and shows its source line."""
    (tmp_path / 'layout.pt').write_text(
        '<html metal:define-macro="layout"><body>\n${title}\n<div metal:define-slot="content"/>\n</body></html>'
    )
    (tmp_path / 'page.pt').write_text(
        '<html metal:use-macro="load: layout.pt">\n<div metal:fill-slot="content">\n'
        '<p tal:content="len(items)"/>\n</div>\n</html>'
    )
    with pytest.raises(TypeError) as info:
        chameleon_rs.PageTemplateLoader([str(tmp_path)])['page.pt'](title='T', items=None)
    message = str(info.value)
    entries = [(expression, line) for expression, _, line, _ in ENTRY.findall(message)]
    assert entries == [('len(items)', '3'), ('load: layout.pt', '1')]
    assert '<p tal:content="len(items)"/>' in message


def test_a_global_definition_that_fails_to_unpack_defines_nothing() -> None:
    # The local assignment comes first: `rcontext` got the whole row under each name before
    # it, which the next macro copied into the scope.
    source = (
        '<i tal:on-error="string:bad row" tal:define="global (x,y) row"/>'
        """<b metal:use-macro="layout"/>${x | 'missing'}"""
    )

    def render(engine: Any, row: Any) -> str:
        return engine.PageTemplate(source)(row=row, layout=engine.PageTemplate(''))  # type: ignore[no-any-return]

    assert render(chameleon_rs, [1]) == render(chameleon, [1]) == '<i>bad row</i>missing'
    assert render(chameleon_rs, [1, 2]) == '<i/>1'


@pytest.mark.parametrize('source', ['<i tal:repeat="(x,y) rows">${x}</i>', '<i tal:define="(x,y) rows[0]">${x}</i>'])
@pytest.mark.parametrize('count', [1, 2, 3])
def test_unpacking_raises_the_iterators_own_error(source: str, count: int) -> None:
    # `next()` raised it: reported before a count that would have been one too many.
    def rows() -> Any:
        def row() -> Any:
            yield from range(count)
            raise RuntimeError('rows unavailable')

        return [row()]

    def result(engine: Any) -> tuple[Any, ...]:
        return outcome(engine, source, rows=rows())

    assert result(chameleon_rs)[:2] == result(chameleon)[:2]
    assert result(chameleon_rs)[1] == ('RuntimeError' if count <= 2 else 'ValueError')


class FakeClass:
    """Stands in for a class in ``has_native_state``'s MRO walk (no C extension in the
    standard library defines an exception class with fields of its own)."""

    def __init__(self, module: str, basicsize: int, base: Optional[FakeClass] = None) -> None:
        self.__module__ = module
        self.__basicsize__ = basicsize
        self.__mro__ = (self, *(base.__mro__ if base else ()))


def native_state(cls: FakeClass) -> bool:
    return chameleon_rs.exc.has_native_state(cast('type[BaseException]', cls))


def test_native_state_is_a_native_class_growing_the_struct() -> None:
    # An extension's exception class with fields (a PyO3 class, say) keeps state the
    # formatted copy would drop.
    base = FakeClass('builtins', Exception.__basicsize__)
    assert native_state(FakeClass('ext', Exception.__basicsize__ + 16, base))
    assert not native_state(FakeClass('ext', Exception.__basicsize__, base))
    assert not chameleon_rs.exc.has_native_state(type('Plain', (Exception,), {}))
    assert not chameleon_rs.exc.has_native_state(KeyError)
    assert not chameleon_rs.exc.has_native_state(type('O', (OSError,), {}))
    # `__slots__` grow the struct too, but a Python class is copied as Chameleon copies it.
    slotted = type('Slotted', (Exception,), {'__slots__': ('status',)})
    assert slotted.__basicsize__ > Exception.__basicsize__
    assert not chameleon_rs.exc.has_native_state(slotted)
    assert not chameleon_rs.exc.has_native_state(type('Sub', (slotted,), {}))


def test_an_error_with_native_state_is_raised_unformatted(monkeypatch: pytest.MonkeyPatch) -> None:
    class Status(Exception):
        pass

    error = Status('gone')

    def fail() -> None:
        raise error

    monkeypatch.setattr(chameleon_rs.exc, 'has_native_state', lambda cls: cls is Status)
    with pytest.raises(Status) as caught:
        chameleon_rs.PageTemplate('<p>${fail()}</p>').render(fail=fail)
    assert caught.value is error
    assert str(caught.value) == 'gone'


def test_an_error_of_a_python_class_is_formatted_as_before() -> None:
    slotted = type('Slotted', (Exception,), {'__slots__': ('status',)})

    def fail() -> None:
        raise slotted('gone')

    with pytest.raises(slotted) as caught:
        chameleon_rs.PageTemplate('<p>${fail()}</p>').render(fail=fail)
    assert type(caught.value) is not slotted
    assert '- Expression: "fail()"' in str(caught.value)
