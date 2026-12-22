"""Concurrent renders of shared templates (frozen programs, per-call state; D7, D9)."""

import os
import re
import sys
import sysconfig
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

import chameleon_rs
import pytest
from chameleon_rs import PageTemplateFile

try:
    1 // 0  # noqa: B018 - the running Python's own message ("division by zero" on 3.14+)
except ZeroDivisionError as error:
    ZERO_DIVISION = str(error)

LISTING = '<ul>\n  <li tal:repeat="v videos" class="${v[0]}">${v[1]} ${repeat.v.index}</li>\n</ul>'


def test_many_threads_render_the_same_templates(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'inner.pt').write_text('<b title="${x}">${x}</b>')
    (tmp_path / 'page.pt').write_text(LISTING + '${render_partial("inner.pt", x=n)}')
    page = chameleon_rs.PageTemplateLoader(str(tmp_path))['page.pt']

    def render(n: int) -> tuple[int, str]:
        videos = [(f'c{n}', f'<{i}>') for i in range(n % 7)]
        return n, page(videos=videos, n=n)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(render, range(800)))
    for n, out in results:
        items = '\n  '.join(f'<li class="c{n}">&lt;{i}&gt; {i}</li>' for i in range(n % 7))
        assert out == f'<ul>\n  {items}\n</ul><b title="{n}">{n}</b>'


def test_free_threaded_builds_keep_the_gil_disabled() -> None:
    # The extension declares `gil_used = false`; importing one that did not would re-enable
    # the GIL on a free-threaded interpreter (with a RuntimeWarning).
    if not sysconfig.get_config_var('Py_GIL_DISABLED'):
        pytest.skip('not a free-threaded interpreter')
    assert not sys._is_gil_enabled()  # ty: ignore[unresolved-attribute] - Python 3.13+


ERROR_PAGE = (
    '<?python def twice(v): return v * 2 ?>'
    '<ul><li tal:repeat="i items" tal:on-error="string:E${repeat.i.index}" class="${i}">'
    '${twice(i)}${100 // (i - 3)}</li></ul>'
    '<p tal:define="d {}" tal:on-error="error.type.__name__">${d.missing}</p>'
)


def test_many_threads_render_errors_and_code_blocks() -> None:
    page = chameleon_rs.PageTemplate(ERROR_PAGE)
    failing = chameleon_rs.PageTemplate('<p tal:define="x n">${x}${1 // (n % 5)}</p>')

    def render(n: int) -> tuple[str, str]:
        try:
            other = failing(n=n)
        except ZeroDivisionError as e:
            # The formatted render error (addresses differ between calls).
            other = re.sub(r'0x[0-9a-f]+', '0x?', str(e))
        return page(items=list(range(n % 6))), other

    expected = [render(n)[0] for n in range(6)]
    assert expected[4] == '<ul><li>E3</li></ul><p>AttributeError</p>'
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(render, range(4000)))
    for n, (out, other) in enumerate(results):
        assert out == expected[n % 6]
        if n % 5:
            assert other == f'<p>{n}{1 // (n % 5)}</p>'
        else:
            assert other.startswith(f'{ZERO_DIVISION}\n\n - Expression: "1 // (n % 5)"')
            assert f'x: {n}' in other


LAYOUT = (
    '<html metal:define-macro="page" i18n:domain="site"><title metal:define-slot="title">T</title>'
    '<body><div metal:define-slot="body">no body</div><p i18n:translate="">Hello <b i18n:name="who">${who}</b></p>'
    '</body></html>'
)
PAGE = (
    '<html metal:use-macro="layout.macros[\'page\']" tal:define="who n">'
    '<title metal:fill-slot="title">Page ${n}</title>'
    '<div metal:fill-slot="body"><i tal:repeat="i range(n % 4)" metal:use-macro="layout.macros[\'item\']">'
    '<b metal:fill-slot="label">${i}</b></i></div></html>'
)
ITEMS = '<tal:d condition="False"><u metal:define-macro="item">[<b metal:define-slot="label"/>]</u></tal:d>'


def test_many_threads_render_macros_slots_and_translations() -> None:
    import chameleon

    def translate(msgid: str, **kw: object) -> str:
        return f'<{msgid}|{kw.get("domain")}>'

    layout = chameleon_rs.PageTemplate(LAYOUT + ITEMS)
    page = chameleon_rs.PageTemplate(PAGE)
    reference = chameleon.PageTemplate(PAGE)
    reference_layout = chameleon.PageTemplate(LAYOUT + ITEMS)

    def render(n: int) -> tuple[int, str]:
        return n, page(layout=layout, n=n % 8, translate=translate)

    expected = {n: reference(layout=reference_layout, n=n, translate=translate) for n in range(8)}
    assert '<Hello ${who}|site>' in expected[3]
    assert '[<b>2</b>]' in expected[3]
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(render, range(4000)))
    for n, out in results:
        assert out == expected[n % 8]


def test_many_threads_render_nested_partials(tmp_path: Path, configured: Path) -> None:
    # Built-in partials (Phase 9): resolution caches, per-render units and auto_reload checks
    # shared by threads; a failing partial's formatted error in some renders.
    (tmp_path / 'shared').mkdir()
    (tmp_path / 'shared' / 'card.pt').write_text(
        '<div tal:define="d n * 2">${render_partial("shared/_img.pt", n=d)}${1 // (n % 9)}</div>'
    )
    (tmp_path / 'shared' / '_img.pt').write_text('<img tal:repeat="i range(n % 3)" alt="${n}-${repeat.i.index}"/>')
    (tmp_path / 'page.pt').write_text(
        '<p tal:repeat="n ns"><b tal:on-error="string:E">${render_partial("shared/card.pt", n=n)}</b></p>'
    )
    loader = chameleon_rs.PageTemplateLoader(str(tmp_path), auto_reload=True)

    def expected(n: int) -> str:
        items = []
        for k in range(n, n + 3):
            if k % 9 == 0:
                items.append('<p><b>E</b></p>')
            else:
                d = k * 2
                imgs = '\n'.join(f'<img alt="{d}-{i}"/>' for i in range(d % 3))
                items.append(f'<p><b><div>{imgs}{1 // (k % 9)}</div></b></p>')
        return '\n'.join(items)

    def render(n: int) -> tuple[int, str]:
        return n, loader['page.pt'](ns=range(n, n + 3))

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(render, range(3000)))
    for n, out in results:
        assert out == expected(n), n


def test_many_threads_render_async_on_their_own_loops(tmp_path: Path, configured: Path) -> None:
    # Phase 11 (D9): threads each running an event loop with many concurrent `render_async`
    # calls of the same templates (macros, slots, translations, native partials suspending,
    # errors caught after a suspension, opt-in partial fan-out and @concurrent values), while
    # other threads render the same templates synchronously. On a free-threaded build this is
    # the stress suite (run it with `-W error::RuntimeWarning`).
    import asyncio

    (tmp_path / 'card.pt').write_text('<div tal:define="d data">${d}:${aw(n)}${1 // (n % 7)}</div>')
    layout = chameleon_rs.PageTemplate(LAYOUT + ITEMS)
    body = (
        PAGE.replace('Page ${n}', 'Page ${aw(n)}')
        .replace('${i}</b>', '${aw(i)}</b>')
        .replace(
            '</div></html>',
            '<p tal:on-error="string:E">${render_partial("card.pt", n=n, data=aw(n), aw=aw)}</p>'
            '${late(n)}</div></html>',
        )
    )
    page = chameleon_rs.PageTemplate(body)
    fanned = chameleon_rs.PageTemplate(body, concurrent=True)

    def translate(msgid: str, **kw: object) -> str:
        return f'<{msgid}|{kw.get("domain")}>'

    def sync_aw(v: object) -> object:
        return v

    expected = {n: page(layout=layout, n=n, translate=translate, aw=sync_aw, late=sync_aw) for n in range(8)}
    assert '<p>E</p>' in expected[0] and '[<b>2</b>]' in expected[3]

    async def aw(v: object) -> object:
        await asyncio.sleep(0)
        return v

    late = chameleon_rs.concurrent(aw)

    async def many(start: int) -> list[tuple[int, str]]:
        async def one(n: int) -> tuple[int, str]:
            template = fanned if n % 2 else page
            return n, await template.render_async(layout=layout, n=n % 8, translate=translate, aw=aw, late=late)

        return await asyncio.gather(*(one(n) for n in range(start, start + 50)))

    def in_thread(start: int) -> list[tuple[int, str]]:
        if start % 3 == 0:
            return [
                (n, page(layout=layout, n=n % 8, translate=translate, aw=sync_aw, late=sync_aw))
                for n in range(start, start + 50)
            ]
        return asyncio.run(many(start))

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = [r for chunk in pool.map(in_thread, range(0, 50 * 96, 50)) for r in chunk]
    assert len(results) == 50 * 96
    for n, out in results:
        assert out == expected[n % 8], n


def test_configure_and_clear_at_once_leave_one_or_the_other(tmp_path: Path) -> None:
    settings = chameleon_rs._settings
    for _ in range(500):
        both = threading.Barrier(2)

        def configure(both: threading.Barrier = both) -> None:
            both.wait()
            chameleon_rs.configure(str(tmp_path), partial_search='registered', markdown=True)

        def clear(both: threading.Barrier = both) -> None:
            both.wait()
            chameleon_rs.clear()

        threads = [threading.Thread(target=f) for f in (configure, clear)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        on = settings.partials is not None
        assert on == chameleon_rs.partials.has_registered_extensions
        assert on == (settings.search_mode == 'registered') == bool(settings.markdown_profiles)
    chameleon_rs.clear()


def test_a_render_beside_a_reload_waits_for_it(tmp_path: Path) -> None:
    # The file's new time was stored before the old program was marked stale: a thread that
    # looked in between saw nothing to do and rendered the old version (`bench/soak.py` met it
    # once in 1,700 changes of a file, under ThreadSanitizer).
    path = tmp_path / 'page.pt'
    path.write_text('<p>old</p>')
    os.utime(path, (1, 1))
    results: list[str] = []
    beside: list[threading.Thread] = []
    reloader = threading.current_thread()

    class Watched(PageTemplateFile):
        def __setattr__(self, name: str, value: Any) -> None:
            super().__setattr__(name, value)
            if changed and threading.current_thread() is reloader and name in ('_v_last_read', '_cooked'):
                # Another thread renders after each step of the reload.
                beside.append(threading.Thread(target=lambda: results.append(self())))
                beside[-1].start()
                beside[-1].join(0.2)

    changed = False
    page = Watched(str(path), auto_reload=True)
    assert page() == '<p>old</p>'
    path.write_text('<p>new</p>')
    os.utime(path, (2, 2))
    changed = True
    assert page() == '<p>new</p>'
    for thread in beside:
        thread.join(10)
    assert len(results) == len(beside) >= 2
    assert set(results) == {'<p>new</p>'}


class MacroPage(PageTemplateFile):
    """As pyramid_chameleon's `PyramidPageTemplateFile`: `cook` goes on after the base's."""

    pause: Callable[[], None] = staticmethod(lambda: None)

    def cook(self, body: str) -> None:
        super().cook(body)
        self.pause()
        self.__dict__['_render'] = self.macros['m'].include


def test_a_render_beside_a_cook_override_waits_for_all_of_it(tmp_path: Path) -> None:
    # `BaseTemplate.cook` marks the template compiled, so a render on another thread went ahead
    # while the override was still at work: the whole page instead of the macro.
    path = tmp_path / 'page.pt'
    results: list[str] = []
    beside: list[threading.Thread] = []

    def pause() -> None:
        beside.append(threading.Thread(target=lambda: results.append(page())))
        beside[-1].start()
        beside[-1].join(0.2)

    page = MacroPage(str(path), auto_reload=True)
    page.pause = pause
    for version in (1, 2):
        path.write_text(f'<html><p metal:define-macro="m">{version}</p></html>')
        os.utime(path, (version, version))
        assert page() == f'<p>{version}</p>'
        beside[-1].join(10)
        assert results[-1] == f'<p>{version}</p>'
    assert len(results) == 2


def test_cook_overrides_that_need_each_other_dont_wait_for_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr('chameleon_rs.template.COOK_WAIT', 0.2)
    pages: dict[str, PageTemplateFile] = {}
    both = threading.Barrier(2)

    class Peer(PageTemplateFile):
        peer = ''

        def cook(self, body: str) -> None:
            super().cook(body)
            both.wait(10)
            self.other = pages[self.peer].macros['m']

    for name, peer in ('a', 'b'), ('b', 'a'):
        (tmp_path / f'{name}.pt').write_text(f'<x metal:define-macro="m">{name}</x>')
        pages[name] = Peer(str(tmp_path / f'{name}.pt'), peer=peer)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda page: page(), pages.values(), timeout=10)) == ['<x>a</x>', '<x>b</x>']


def test_a_filename_set_during_a_compile_is_compiled(tmp_path: Path) -> None:
    (tmp_path / 'a.pt').write_text('a')
    (tmp_path / 'b.pt').write_text('b')
    setters: list[threading.Thread] = []

    class Slow(PageTemplateFile):
        def read(self) -> str:
            body = super().read()
            if not setters:
                setters.append(threading.Thread(target=setattr, args=(self, 'filename', str(tmp_path / 'b.pt'))))
                setters[0].start()
                setters[0].join(0.2)
            return body

    page = Slow(str(tmp_path / 'a.pt'))
    page()
    setters[0].join(10)
    assert page() == 'b'


def test_the_first_partials_on_many_threads_at_once(configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # On a free-threaded build, one thread saw the first of two lazy imports without the second:
    # `TypeError: isinstance() arg 2 must be a type`.
    (configured / 'p.pt').write_text('<i>${x}</i>')
    page = chameleon_rs.PageTemplate('${render_partial("p.pt", x=1)}')
    page()
    start = threading.Barrier(4)

    def first(_: int) -> str:
        start.wait(10)
        return page()

    with ThreadPoolExecutor(4) as pool:
        for _ in range(300):
            monkeypatch.setattr(chameleon_rs.partials, '_PageTemplate', None)
            monkeypatch.setattr(chameleon_rs.partials, '_PageTextTemplateFile', None)
            assert set(pool.map(first, range(4))) == {'<i>1</i>'}


def test_digests_on_many_threads_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    page = chameleon_rs.PageTemplate('<p/>')
    wanted = page.digest('<p/>', ['x'])
    monkeypatch.setattr('chameleon_rs.template._pkg_digest', None)
    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(lambda _: page.digest('<p/>', ['x']), range(4))) == {wanted}


@pytest.mark.parametrize('encoding', [None, 'utf-8'])
def test_a_translator_set_during_a_render_isnt_kept_for_another(encoding: Optional[str]) -> None:
    def one(msgid: Any, **kw: Any) -> str:
        return 'one'

    def two(msgid: Any, **kw: Any) -> str:
        return 'two'

    class Page(chameleon_rs.PageTemplate):
        interrupted = False

        def _render_defaults(self, *args: Any) -> dict[str, Any]:  # ty: ignore[invalid-method-override]
            if not self.interrupted:
                self.interrupted = True
                self.translate = two  # another thread, after the settings were read
            return super()._render_defaults(*args)

    page = Page('<p i18n:translate="">x</p>', translate=one)
    page.render(encoding)
    page.translate = one
    assert page.render(encoding) == '<p>one</p>'


def test_a_macro_that_comes_back_during_its_lookup(tmp_path: Path) -> None:
    path = tmp_path / 'page.pt'

    def write(text: str, time: int) -> None:
        path.write_text(text)
        os.utime(path, (time, time))

    class Page(PageTemplateFile):
        armed = False
        kept: dict[str, Any] = {}  # noqa: RUF012 - replaced, never mutated

        @property
        def _removed_macros(self) -> dict[str, Any]:
            if self.armed:
                self.armed = False
                write('<x metal:define-macro="m">3</x>', 3)
                self.cook_check()  # another thread's reload, between the lookup's two reads
            return self.kept

        @_removed_macros.setter
        def _removed_macros(self, value: dict[str, Any]) -> None:
            self.kept = value

    write('<x metal:define-macro="m">1</x>', 1)
    page = Page(str(path), auto_reload=True)
    page()
    write('<y/>', 2)
    page()
    page.armed = True
    assert page.macros['m'] is not None
