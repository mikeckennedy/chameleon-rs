"""What must not crash a worker, hang a request or keep memory: errors that can't be formatted, scopes
changed while they are read, memory and time on hostile input, and how long caches hold templates.
(Native stack depth: test_native_stack.py. Cancelled renders: test_concurrent.py.)"""

from __future__ import annotations

import gc
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import chameleon
import chameleon_rs
import chameleon_rs.exc
import pytest
from chameleon_rs import PageTemplate, PageTemplateFile
from fresh_python import run_python

# -- Code-block namespaces -------------------------------------------------------------------


ROW_MACRO = """\
<tal:d condition="False"><metal:m define-macro="row"><?python
y = x * 2
?><b tal:repeat="j range(2)">${y}</b><p metal:define-slot="s"/>${y}</metal:m></tal:d><?python
y = "outer"
?><div tal:repeat="x xs"><metal:u use-macro="template.macros['row']"><i metal:fill-slot="s">${y}</i></metal:u></div>${y}"""


def test_macro_with_code_block_in_a_long_repeat_is_linear() -> None:
    # Quadratic if each macro call's code-block namespace is kept for the whole render and every
    # lookup searches them all.
    page = PageTemplate(ROW_MACRO)

    def timed(n: int) -> float:
        start = time.perf_counter()
        out = page.render(xs=range(n))
        assert out.count('<div>') == n
        return time.perf_counter() - start

    timed(1000)
    small = min(timed(4_000) for _ in range(3))
    large = min(timed(32_000) for _ in range(3))
    # Linear is a ratio of 8; quadratic is over 20 (and grows with n).
    assert large / small < 16, (small, large)


def test_code_block_names_still_reach_the_rest_of_their_frame() -> None:
    # The macro's name stays its own across its repeat and the caller's fill, and the caller's
    # survives the macro calls, as in Chameleon.
    want = chameleon.PageTemplate(ROW_MACRO).render(xs=range(3))
    assert PageTemplate(ROW_MACRO).render(xs=range(3)) == want
    assert want.endswith('outer')


# -- Error messages --------------------------------------------------------------------------


def test_render_error_of_a_file_that_is_not_utf8_still_formats(tmp_path: Path) -> None:
    # The message quotes the source line. An undecodable file must not make `str()` of the error
    # raise, or logging loses the message.
    path = tmp_path / 'latin.pt'
    path.write_bytes('<?xml version="1.0" encoding="latin-1"?>\n<p>caf\xe9 ${missing}</p>'.encode('latin-1'))
    page = PageTemplateFile(str(path))
    with pytest.raises(NameError) as error:
        page.render()
    text = str(error.value)
    assert 'missing' in text
    assert ' - Source:' in text
    assert 'latin.pt' in text


def test_render_error_message_survives_a_formatter_that_raises() -> None:
    def failing(value: object) -> object:
        raise ZeroDivisionError

    class Failing(PageTemplate):
        pass

    Failing.value_repr = staticmethod(failing)
    page = Failing('<p>${missing}</p>')
    with pytest.raises(NameError) as error:
        page.render(extra=1)
    assert 'missing' in str(error.value)


def test_long_values_of_subclasses_are_cut_in_render_errors() -> None:
    # The 53-character cut of the error's argument listing can't trust the `len()` of a `str`
    # subclass, or leave a number subclass to its own formatting: either could print any length.
    from chameleon_rs.utils import value_repr

    class Lying(str):
        def __len__(self) -> int:
            return 1

    class Big(int):
        def __str__(self) -> str:
            return 'X' * 100_000

    assert value_repr(Lying('S' * 1000)) == 'S' * 50 + '...'
    assert value_repr(Big(1)) == 'X' * 50 + '...'
    assert value_repr(True) is True
    assert value_repr(12) == 12
    with pytest.raises(NameError) as error:
        PageTemplate('${missing}')(big=Big(1), lying=Lying('S' * 100_000))
    assert len(str(error.value)) < 1000


@pytest.mark.parametrize('case', ['limit', 'formatter'])
def test_a_helper_module_failing_to_import_is_raised_and_retried(case: str) -> None:
    # A failed import must not settle anything for good: the concurrency limit is read again, not
    # left at its default of 64. A render error whose formatter can't be imported is raised as
    # itself.
    result = run_python(f"""
        import asyncio, sys
        import chameleon_rs, chameleon_rs.config, chameleon_rs.exc
        from chameleon_rs import PageTemplate, concurrent

        @concurrent
        async def load():
            return 1

        name = 'chameleon_rs.config' if {case!r} == 'limit' else 'chameleon_rs.exc'
        page = PageTemplate('${{load()}}' if {case!r} == 'limit' else '${{1 // 0}}')
        render = (lambda: asyncio.run(page.render_async(load=load))) if {case!r} == 'limit' else page
        real = sys.modules[name]
        sys.modules[name] = None
        try:
            render()
        except BaseException as e:
            print(type(e).__name__)
        sys.modules[name] = real
        try:
            print(render())
        except BaseException as e:
            print(type(e).__name__, 'Expression' in str(e))
    """)
    assert result.returncode == 0, result.stderr
    if case == 'limit':
        assert result.stdout.split() == ['ModuleNotFoundError', '1']
    else:
        assert result.stdout.split() == ['ZeroDivisionError', 'ZeroDivisionError', 'True']


# -- Panics ----------------------------------------------------------------------------------


class _Mutating:
    """A key whose hash changes the scope it is looked up in. PyO3's own dict iterator panics on that
    (`PanicException`, a `BaseException` that `except Exception` misses)."""

    def __init__(self, scope: Any) -> None:
        self.scope = scope

    def __hash__(self) -> int:
        self.scope.pop('b', None)
        return 1

    def __eq__(self, other: object) -> bool:
        return self is other


def test_a_scope_changed_while_copied_is_no_panic() -> None:
    from chameleon_rs._native import Scope

    scope = Scope()
    scope['a'] = 1
    scope[_Mutating(scope)] = 2  # ty: ignore[invalid-assignment] - a key that is not a str
    scope['b'] = 3
    try:
        scope.copy()
    except Exception:  # noqa: BLE001, S110 - any ordinary exception is fine; a panic is not
        pass


def test_a_scope_changed_during_a_macro_call_is_no_panic() -> None:
    layout = PageTemplate('<div metal:define-macro="m">${a}</div>')
    page = PageTemplate('<p tal:define="q grab(econtext)"><x metal:use-macro="layout.macros[\'m\']"/></p>')

    def grab(econtext: Any) -> str:
        econtext[_Mutating(econtext)] = 1
        econtext['b'] = 1
        return ''

    try:
        page.render(layout=layout, a=1, grab=grab)
    except Exception:  # noqa: BLE001, S110 - any ordinary exception is fine; a panic is not
        pass


def test_a_key_that_changes_rcontext_while_a_macro_is_called_is_no_internal_error() -> None:
    # `before_macro` hashes each key of `rcontext` against the scope, and this key's `__hash__` adds
    # an entry: PyO3's iterator over the dict itself would panic (`InternalError`).
    class Growing:
        rcontext: Any = None

        def __hash__(self) -> int:
            if Growing.rcontext is not None and 'grown' not in Growing.rcontext:
                Growing.rcontext['grown'] = 1
            return 1

    library = PageTemplate('<b metal:define-macro="m">m</b>')
    page = PageTemplate(
        '<p tal:define="global g 1; dummy python: rcontext.__setitem__(k, 2) or setattr(type(k), \'rcontext\', rcontext)">'
        '<i metal:use-macro="library.macros[\'m\']"/></p>'
    )
    assert page(library=library, k=Growing()) == '<p><b>m</b></p>'


# -- Interned names --------------------------------------------------------------------------


def _mortal_interning() -> bool:
    is_immortal = getattr(sys, '_is_immortal', None)
    return is_immortal is not None and not is_immortal(sys.intern('chameleon_rs_probe_' + str(id(object()))))


@pytest.mark.skipif(not _mortal_interning(), reason='this CPython interns only immortally (3.12, free-threaded)')
@pytest.mark.parametrize(
    'body',
    [
        '<p>${%(n)s|nothing}</p>',
        '<p tal:define="%(n)s 1">${%(n)s}</p>',
        '<p tal:repeat="%(n)s [1]">${%(n)s}</p>',
        '<p>${o.%(n)s|nothing}</p>',
        '<p>${%(n)s.x.y|nothing}</p>',
    ],
)
def test_names_of_discarded_templates_are_freed(body: str) -> None:
    # PyO3 and CPython's parser intern names immortally: templates generated per request would grow
    # the process without bound.
    import uuid

    def churn(n: int) -> None:
        for _ in range(n):
            PageTemplate(body % {'n': 'qq' + uuid.uuid4().hex}).render(o=1)

    churn(300)
    gc.collect()
    before = sys.getallocatedblocks()
    churn(2000)
    gc.collect()
    assert (sys.getallocatedblocks() - before) / 2000 < 0.25


def test_bare_names_and_paths_compile_as_python_does() -> None:
    class O:
        x = type('Y', (), {'y': 'deep'})()
        match = 'soft keyword'

    body = (
        '${o.x.y} ${o.match} ${True} ${None|"none"} ${missing|"fallback"} ${_|"u"} ${o.__class__.__name__}'
        ' ${o.missing|"m"} ${nothing}'
    )
    want = chameleon.PageTemplate(body).render(o=O(), _='under')
    assert PageTemplate(body).render(o=O(), _='under') == want
    for bad in ('${o.if}', '${o..x}', '${o.}', '${if}'):
        with pytest.raises(chameleon_rs.exc.TemplateError):
            PageTemplate(bad).render(o=O())


# -- Memory and time a small input can take --------------------------------------------------


def _peak_rss(code: str) -> tuple[str, int]:
    """Runs ``code`` in a fresh interpreter: what it prints, and its peak resident memory."""
    # Not `ru_maxrss` on Linux: a child starts with its parent's there, so it would measure pytest.
    script = textwrap.dedent(code) + textwrap.dedent("""
        import resource, sys
        if sys.platform == 'linux':
            with open('/proc/self/status') as status:
                print(next(int(line.split()[1]) * 1024 for line in status if line.startswith('VmHWM:')))
        else:
            print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    """)
    done = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=120, check=True)
    *out, peak = done.stdout.split()
    return ' '.join(out), int(peak)


def test_sparse_markdown_tables_take_bounded_memory() -> None:
    # Four tables of 700 columns and 700 one-cell rows, 22 KB. comrak fills in the missing cells:
    # two million, about 500 MB and 20 MB of HTML. Past the budget, the text converts without
    # tables.
    out, peak = _peak_rss("""
        import chameleon_rs
        from chameleon_rs import PageTemplate
        chameleon_rs.configure(markdown=True, markdown_cache=0)
        one = '|' + 'a|' * 700 + '\\n|' + '-|' * 700 + '\\n' + '|x|\\n' * 700
        text = '\\n\\n'.join([one] * 4)
        html = PageTemplate('${markdown: text}').render(text=text)
        print(len(text), len(html), '<table' in html)
        small = '| a | b |\\n|---|---|\\n| 1 |\\n'
        print('<table>' in PageTemplate('${markdown: text}').render(text=small))
    """)
    size, html, has_table, small_table = out.split()
    assert has_table == 'False' and small_table == 'True'
    assert int(html) < 4 * int(size)
    assert peak < 200 * 1024 * 1024, peak


def test_nested_namespace_declarations_take_linear_memory() -> None:
    # A copy of the parent's prefix map per start tag is quadratic: 2,000 nested declarations (45
    # KB) take 330 MB, 8,000 about 5 GB, before the compile rejects the depth.
    out, peak = _peak_rss("""
        from chameleon_rs import PageTemplate
        n = 20_000
        body = ''.join(f'<p xmlns:n{i}="x">' for i in range(n)) + '</p>' * n
        try:
            PageTemplate(body).render()
        except RecursionError:
            print('RecursionError')
    """)
    assert out == 'RecursionError'
    assert peak < 300 * 1024 * 1024, peak


def test_trailing_attribute_whitespace_compiles_in_linear_time() -> None:
    # The attribute search and the `<meta>` charset search both cross this run. Stepping one space
    # at a time and rescanning the rest from each takes 8 s.
    body = '<p a="x"' + ' ' * 64_000 + '/>'
    start = time.perf_counter()
    assert PageTemplate(body).render() == body
    assert time.perf_counter() - start < 1


# -- How long caches hold templates ----------------------------------------------------------


class _Translator:
    page: Any = None

    def __call__(self, msgid: Any, **kwargs: Any) -> str:
        return str(msgid)


def test_sibling_partials_of_discarded_templates_are_freed(tmp_path: Path) -> None:
    # The shared map of templates found next to a caller must not keep them, or the settings in its
    # key (a `translate` function per template, here), for the life of the process.
    import weakref

    from chameleon_rs import partials

    (tmp_path / 'page.pt').write_text('${render_partial("card.pt")}')
    (tmp_path / 'card.pt').write_text('card')
    refs = []
    for _ in range(20):
        translator = _Translator()
        page = PageTemplateFile(tmp_path / 'page.pt', translate=translator)
        # A setting referring back to its caller: if the key held the translator, it would hold the
        # caller, its partial cache and the sibling too, and the weak value would never be freed.
        translator.page = page
        refs.append(weakref.ref(translator))
        assert page() == 'card'
    del translator, page
    gc.collect()
    assert [ref for ref in refs if ref() is not None] == []
    assert not any(str(tmp_path) in str(template.filename) for template in partials._SIBLINGS.values())


def test_sibling_partials_of_discarded_template_classes_are_freed(tmp_path: Path) -> None:
    # A class attribute referring back to its caller: if the key held the class, it would keep the
    # caller, its partial cache and the sibling alive.
    import weakref

    (tmp_path / 'page.pt').write_text('${render_partial("card.pt")}')
    (tmp_path / 'card.pt').write_text('card')
    refs = []
    for _ in range(20):
        translator = _Translator()
        cls = type('Page', (PageTemplateFile,), {'translator': translator})
        page = cls(tmp_path / 'page.pt')
        translator.page = page
        refs.append(weakref.ref(cls))
        assert page() == 'card'
    del translator, cls, page
    gc.collect()
    assert [ref for ref in refs if ref() is not None] == []


def test_a_changed_mutable_setting_is_not_compiled_into_a_shared_sibling(tmp_path: Path) -> None:
    # Keyed by `id`, one dict would share a sibling compiled with its old contents: the caller would
    # show the new value and its partial the old one.
    (tmp_path / 'page.pt').write_text('${greeting}:${render_partial("card.pt")}')
    (tmp_path / 'card.pt').write_text('${greeting}')
    builtins = {'greeting': 'first'}
    assert PageTemplateFile(tmp_path / 'page.pt', extra_builtins=builtins)() == 'first:first'
    builtins['greeting'] = 'second'
    assert PageTemplateFile(tmp_path / 'page.pt', extra_builtins=builtins)() == 'second:second'


def test_sibling_partials_are_still_shared(tmp_path: Path) -> None:
    (tmp_path / 'page.pt').write_text('${render_partial("card.pt")}')
    (tmp_path / 'card.pt').write_text('card')
    one, two = PageTemplateFile(tmp_path / 'page.pt'), PageTemplateFile(tmp_path / 'page.pt')
    assert one() == two() == 'card'
    assert one.__dict__['_partial_cache']['card.pt'][1] is two.__dict__['_partial_cache']['card.pt'][1]


@pytest.mark.skipif(not getattr(sys, '_is_gil_enabled', lambda: True)(), reason='functions defer refcounts here')
def test_a_reloaded_programs_fallback_functions_are_freed_without_the_collector(tmp_path: Path) -> None:
    # A fallback function's globals must not hold the function itself: with that cycle, a reload
    # leaves the old program's functions to the collector. (Free-threaded builds give functions
    # deferred reference counts, so only the collector frees them there, whatever holds them.)
    import os
    import types

    def functions() -> int:
        return sum(isinstance(o, types.FunctionType) and '__rs_attrs' in o.__globals__ for o in gc.get_objects())

    path = tmp_path / 'page.pt'
    stamp = time.time_ns()
    path.write_text('<p>${(lambda: 0)()}</p>')
    os.utime(path, ns=(stamp, stamp))
    page = PageTemplateFile(path, auto_reload=True)
    page()
    gc.collect()
    before = functions()
    gc.disable()
    try:
        for i in range(1, 6):
            stamp += 1_000_000_000
            path.write_text('<p>${(lambda: ' + str(i) + ')()}</p>')
            os.utime(path, ns=(stamp, stamp))
            assert page() == f'<p>{i}</p>'
        assert functions() == before
    finally:
        gc.enable()
