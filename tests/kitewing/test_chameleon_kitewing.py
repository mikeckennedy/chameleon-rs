"""chameleon-rs's own tests of ``chameleon_rs.kitewing``: what Kitewing's contract suite doesn't
cover yet (its handoff's list), through a real Kitewing app where a request matters, and through
the engine's methods where the bytes do.

Run by ``make test-kitewing``, in venvs that have Kitewing installed from a local wheel."""

import asyncio
import contextlib
import copy
import gc
import inspect
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

import chameleon_rs
import chameleon_rs.kitewing
import pytest
from chameleon_rs import _native, _settings, loader
from chameleon_rs.exc import ExpressionError, ParseError
from chameleon_rs.kitewing import Templates, template
from kitewing import App, HTTPError, Request


def write(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return folder


def get(engine: Templates, name: str, model: Any, *, sync: bool = False, path: str = '/p', **mark: Any) -> Any:
    """``GET path`` on an app whose one route renders ``name`` with ``model`` (a ``def`` view when
    ``sync``), as the test client's response."""
    app = App(templates=engine)

    if sync:

        @app.get(path)
        @template(name, **mark)
        def page_sync() -> Any:
            return model

    else:

        @app.get(path)
        @template(name, **mark)
        async def page() -> Any:
            return model

    with app.test_client() as client:
        return client.get(path)


class FakeRequest:
    """A stand-in request for the engine's own methods."""

    def __init__(self, path: str = '/p') -> None:
        self.path = path


# --- req in partials ----------------------------------------------------------------------------


def test_every_partial_sees_req_without_being_passed_it(tmp_path: Path):
    write(
        tmp_path,
        {
            'page.pt': "<main>${render_partial('a.pt', x=1)}</main>",
            'a.pt': "<a>${req.path} ${x} ${render_partial('sub/b.pt')}</a>",
            'sub/b.pt': '<b>${req.path}</b><i tal:replace="structure render_partial(\'c.pt\')"/>',
            'sub/c.pt': '<c>${req.path}</c>',
        },
    )
    resp = get(Templates(tmp_path), 'page.pt', {}, path='/here')
    assert resp.status == 200
    assert resp.text == '<main><a>/here 1 <b>/here</b><c>/here</c></a></main>'


def test_a_partial_called_as_python_sees_req_and_its_partials_too(tmp_path: Path):
    write(
        tmp_path,
        {
            'page.pt': '<main tal:define="html render_partial(\'a.pt\')">${html}</main>',
            'a.pt': "<a>${req.path}${render_partial('b.pt')}</a>",
            'b.pt': '<b>${req.path}</b>',
        },
    )
    resp = get(Templates(tmp_path), 'page.pt', {}, path='/py')
    assert resp.text == '<main><a>/py<b>/py</b></a></main>'


def test_a_macro_of_a_loaded_layout_sees_req(tmp_path: Path):
    write(
        tmp_path,
        {
            'layout.pt': '<html metal:define-macro="layout"><p>${req.path}</p><div metal:define-slot="body"/></html>',
            'page.pt': (
                '<html metal:use-macro="load: layout.pt"><div metal:fill-slot="body">'
                "${render_partial('p.pt')}</div></html>"
            ),
            'p.pt': '<span>${req.path}</span>',
        },
    )
    resp = get(Templates(tmp_path), 'page.pt', {}, path='/m')
    assert resp.text == '<html><p>/m</p><div><span>/m</span></div></html>'


@pytest.mark.parametrize(
    'page',
    [
        "<main>${render_partial('a.pt', req=1)}</main>",
        '<main tal:define="h render_partial(\'a.pt\', req=1)">${h}</main>',
    ],
    ids=['native', 'python'],
)
def test_render_partial_with_req_raises(tmp_path: Path, page: str):
    write(tmp_path, {'page.pt': page, 'a.pt': '<a/>'})
    resp = get(Templates(tmp_path), 'page.pt', {})
    assert resp.status == 500
    assert isinstance(resp.exception, TypeError)
    assert 'req=' in str(resp.exception)


def test_a_model_key_req_is_refused_by_the_engine(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p/>'})
    engine = Templates(tmp_path)
    with pytest.raises(ValueError, match='req'):
        engine.render_page('page.pt', {'req': 1}, FakeRequest(), {})


def test_no_request_is_left_current_after_a_render(tmp_path: Path):
    write(tmp_path, {'page.pt': "<main>${render_partial('a.pt')}</main>", 'a.pt': '<a>${req.path}</a>'})
    engine = Templates(tmp_path)
    engine.render_page('page.pt', {}, FakeRequest(), {})
    asyncio.run(engine.render_page_async('page.pt', {}, FakeRequest(), {}))
    assert _native.current_request() is None


def test_a_render_outside_a_request_has_no_req(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p>${value} ${exists: req}</p>'})
    engine = Templates(tmp_path)
    assert engine.render('page.pt', {'value': 'v'}) == '<p>v 0</p>'
    assert asyncio.run(engine.render_async('page.pt', {'value': 'v'})) == '<p>v 0</p>'


MAIL = {
    'mail.pt': """<m>${exists: req} ${render_partial('who.pt')} ${html(render_partial('who.pt'))}</m>""",
    'who.pt': '[${exists: req}]',
}


@pytest.mark.parametrize('kind', ['same', 'other', 'plain', 'awaited'])
def test_a_render_without_a_request_inside_a_page_has_no_req(tmp_path: Path, kind: str):
    # An email rendered by a page's helper: its partials called as Python had the page's request.
    write(tmp_path, {'page.pt': "<p>${mail()} ${html(render_partial('who.pt'))}</p>", **MAIL})
    engine, other = Templates(tmp_path), Templates(tmp_path)

    def html(partial: Any) -> Any:
        return partial

    model = {'html': html}
    chameleon_rs.configure(template_folder=str(tmp_path))
    try:
        plain = chameleon_rs.PageTemplateFile(str(tmp_path / 'mail.pt'))

        async def awaited() -> Any:
            return Markup(await engine.render_async('mail.pt', model))

        mail = {
            'same': lambda: Markup(engine.render('mail.pt', model)),
            'other': lambda: Markup(other.render('mail.pt', model)),
            'plain': lambda: Markup(plain.render(**model)),
            'awaited': awaited,
        }[kind]
        page = {'mail': mail, 'html': html}
        want = b'<p><m>0 [0] [0]</m> [1]</p>'
        assert asyncio.run(engine.render_page_async('page.pt', page, FakeRequest(), {})) == want
        if kind != 'awaited':
            assert engine.render_page('page.pt', page, FakeRequest(), {}) == want
    finally:
        chameleon_rs.clear()
    assert _native.current_request() is None


class Markup(str):
    def __html__(self) -> str:
        return str(self)


@pytest.mark.parametrize('waits', [False, True])
def test_a_partial_rendered_by_an_awaited_helper_sees_req(tmp_path: Path, waits: bool):
    write(tmp_path, {'page.pt': '<p>${helper(render_partial)}</p>', 'who.pt': '[${req.path}]'})

    async def helper(render_partial: Any) -> Any:
        if waits:
            await asyncio.sleep(0)
        return render_partial('who.pt')

    async def main() -> list[bytes]:
        # Several at once on one thread, each with its own request.
        pages = (engine.render_page_async('page.pt', {'helper': helper}, FakeRequest(f'/{i}'), {}) for i in range(5))
        return list(await asyncio.gather(*(wait(page) for page in pages)))

    async def wait(page: Any) -> bytes:
        return await page

    engine = Templates(tmp_path)
    assert asyncio.run(main()) == [f'<p>[/{i}]</p>'.encode() for i in range(5)]
    assert _native.current_request() is None


@pytest.mark.parametrize('eager', [False, True])
@pytest.mark.parametrize('concurrent', [False, True])
def test_concurrent_helpers_of_interleaved_pages_see_their_own_req(tmp_path: Path, concurrent: bool, eager: bool):
    write(
        tmp_path,
        {
            'page.pt': (
                "<p>${helper(render_partial, 1)}${render_partial('part.pt', v=late(), h=helper)}"
                '${helper(render_partial, 2)}${structure: helper(render_partial, 3)}</p>'
            ),
            'part.pt': '(${req.path}${v}${h(render_partial, 4)})',
            'who.pt': '[${req.path}]',
        },
    )
    engine = Templates(tmp_path, concurrent=concurrent)
    turns = 0

    @chameleon_rs.concurrent
    async def helper(render_partial: Any, n: int) -> Any:
        nonlocal turns
        first = render_partial('who.pt').html_text
        for _ in range(n):
            await asyncio.sleep(0)
            turns += 1
            assert render_partial('who.pt').html_text == first
        return Markup(render_partial('who.pt').html_text)

    async def late() -> str:
        await asyncio.sleep(0)
        return '!'

    async def page(path: str) -> bytes:
        return await engine.render_page_async('page.pt', {'helper': helper, 'late': late}, FakeRequest(path), {})

    async def main() -> list[bytes]:
        if eager:
            asyncio.get_running_loop().set_task_factory(asyncio.eager_task_factory)
        return await asyncio.gather(*(page(f'/{i}') for i in range(20)))

    want = [f'<p>[/{i}](/{i}![/{i}])[/{i}][/{i}]</p>'.encode() for i in range(20)]
    assert asyncio.run(main()) == want
    assert turns == 20 * (1 + 2 + 3 + 4)
    assert _native.current_request() is None


@pytest.mark.parametrize('end', ['cancelled', 'failed', 'closed'])
def test_a_concurrent_helper_outliving_its_page_keeps_its_own_req_until_it_ends(tmp_path: Path, end: str):
    write(
        tmp_path,
        {
            'page.pt': '<p>${helper(render_partial)}${other()}</p>',
            'later.pt': '<p>${other()}[${req.path}]</p>',
            'who.pt': '[${req.path}]',
        },
    )
    engine = Templates(tmp_path)
    seen: list[str] = []
    tasks: list[Any] = []

    async def main() -> None:
        started, go = asyncio.Event(), asyncio.Event()

        @chameleon_rs.concurrent
        async def helper(render_partial: Any) -> str:
            tasks.append(asyncio.current_task())
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                # Cancelled with its page, but takes its time.
                await go.wait()
                seen.append(render_partial('who.pt').html_text)
            return ''

        async def other() -> str:
            await started.wait()
            if end == 'failed':
                raise ValueError('other')
            await asyncio.sleep(60)
            return ''

        async def quick() -> str:
            go.set()
            for _ in range(5):
                await asyncio.sleep(0)
            return ''

        req = FakeRequest('/first')
        gone = weakref.ref(req)
        page = engine.render_page_async('page.pt', {'helper': helper, 'other': other}, req, {})
        del req

        async def first() -> None:
            nonlocal page
            if end == 'closed':
                # Closed by its server, not awaited to its end.
                iterator, page = page.__await__(), None
                iterator.send(None)
                await started.wait()
                iterator.close()
            else:
                await page

        task = asyncio.create_task(first())
        await started.wait()
        for _ in range(3):
            await asyncio.sleep(0)
        if end == 'cancelled':
            task.cancel()
            await asyncio.sleep(0)
        # Another visitor's page renders while the first one's helper finishes.
        later = await engine.render_page_async('later.pt', {'other': quick}, FakeRequest('/later'), {})
        assert later == b'<p>[/later]</p>'
        with pytest.raises((asyncio.CancelledError, ValueError)) if end != 'closed' else contextlib.nullcontext():
            await task
        await asyncio.wait(tasks)
        assert seen == ['[/first]']
        page = task = None
        gc.collect()
        # The helper's task is still held here: it doesn't hold the request.
        assert tasks[0].done()
        assert gone() is None

    asyncio.run(main())
    assert _native.current_request() is None


@pytest.mark.parametrize('inside', ['awaited', 'concurrent', 'partial', 'no request', 'concurrent, no request'])
def test_an_abandoned_renders_cleanup_sees_its_own_req(tmp_path: Path, inside: str):
    # Dropped while suspended, not closed, and while another visitor's page renders.
    write(
        tmp_path,
        {
            'page.pt': '<p>${helper(render_partial)}</p>',
            'outer.pt': "<p>${render_partial('page.pt', helper=helper)}</p>",
            'other.pt': '<p>${drop()}[${req.path}]</p>',
            'who.pt': '[${exists: req and req.path}${exists: req and req.first}]',
        },
    )
    engine = Templates(tmp_path)
    seen: list[str] = []

    class First(FakeRequest):
        first = True

    async def helper(render_partial: Any) -> None:
        try:
            await Suspend()
        finally:
            seen.append(render_partial('who.pt').html_text)

    class Suspend:
        def __await__(self) -> Any:
            yield None

    if inside.startswith('concurrent'):
        # The wrapper by itself, as the task holds it.
        wrapped: list[Any] = []

        class Task(Suspend):
            def done(self) -> bool:
                return False

            def cancel(self) -> None: ...

        class Loop:
            def create_task(self, coroutine: Any) -> Any:
                wrapped.append(coroutine)
                return Task()

        model = {'helper': chameleon_rs.concurrent(helper)}
        if inside == 'concurrent':
            page = engine.render_page_async('page.pt', model, First(), {})
        else:
            page = _native.render_view(engine.page('page.pt'), model, run_async=True)
        asyncio.events._set_running_loop(Loop())  # type: ignore[arg-type]
        try:
            page.send(None)
        finally:
            asyncio.events._set_running_loop(None)
        held = wrapped
        held[0].send(None)
        del page
    else:
        name = 'outer.pt' if inside == 'partial' else 'page.pt'
        if inside == 'no request':
            page = _native.render_view(engine.page(name), {'helper': helper}, run_async=True)
        else:
            page = engine.render_page_async(name, {'helper': helper}, First(), {})
        page.send(None)
        held = [page]
        del page

    def drop() -> str:
        held.clear()
        return ''

    assert engine.render_page('other.pt', {'drop': drop}, FakeRequest('/other'), {}) == b'<p>[/other]</p>'
    assert seen == (['[00]'] if inside.endswith('no request') else ['[11]'])
    assert _native.current_request() is None


def test_a_render_without_a_request_in_a_concurrent_helper_has_no_req(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p>${mail()}</p>', **MAIL})
    engine = Templates(tmp_path)
    model = {'html': lambda partial: partial}

    @chameleon_rs.concurrent
    async def mail() -> Any:
        first = engine.render('mail.pt', model)
        await asyncio.sleep(0)
        assert await engine.render_async('mail.pt', model) == first
        return Markup(first)

    rendered = asyncio.run(engine.render_page_async('page.pt', {'mail': mail}, FakeRequest(), {}))
    assert rendered == b'<p><m>0 [0] [0]</m></p>'


@pytest.mark.filterwarnings('error')
def test_a_concurrent_helpers_task_is_its_coroutines(tmp_path: Path):
    # What asyncio sees through the native wrapper: the helper's name, its frame, and a
    # coroutine closed when the task is cancelled before it starts (or Python warns).
    write(tmp_path, {'page.pt': '<p>${helper()}</p>', 'bad.pt': '<p>${helper()}${1 / 0}</p>'})
    engine = Templates(tmp_path)
    ran: list[str] = []

    @chameleon_rs.concurrent
    async def helper() -> str:
        task = asyncio.current_task()
        assert task is not None
        ran.append(repr(task))
        assert task.get_stack()[-1].f_code.co_name == 'helper'
        return 'v'

    async def main() -> None:
        assert await engine.render_page_async('page.pt', {'helper': helper}, FakeRequest(), {}) == b'<p>v</p>'
        with pytest.raises(ZeroDivisionError):
            await engine.render_page_async('bad.pt', {'helper': helper}, FakeRequest(), {})

    asyncio.run(main())
    gc.collect()
    assert len(ran) == 1
    assert 'helper()' in ran[0]


def test_a_partial_rendered_by_a_structure_conversion_sees_req(tmp_path: Path):
    # The conversion of a `@concurrent` helper's result, once the page's own render is done.
    write(tmp_path, {'page.pt': '<p>${structure: piece(render_partial)}</p>', 'who.pt': '[${req.path}]'})

    class Piece:
        def __init__(self, render_partial: Any) -> None:
            self.render_partial = render_partial

        def __str__(self) -> str:
            return self.render_partial('who.pt').html_text

    @chameleon_rs.concurrent
    async def piece(render_partial: Any) -> Any:
        return Piece(render_partial)

    engine = Templates(tmp_path)
    assert asyncio.run(engine.render_page_async('page.pt', {'piece': piece}, FakeRequest(), {})) == b'<p>[/p]</p>'


def test_a_macro_included_from_python_gives_its_partials_req(tmp_path: Path):
    page = """<x><m metal:define-macro="m" tal:omit-tag="">${render_partial('who.pt')}</m><y tal:define="out []; _ \
macros['m'].include(out, econtext, rcontext)">${structure: ''.join(out)}</y></x>""".replace('\\\n', '')
    write(tmp_path, {'page.pt': page, 'who.pt': '[${req.path}]'})
    assert Templates(tmp_path).render_page('page.pt', {}, FakeRequest(), {}) == b'<x>[/p]<y>[/p]</y></x>'


def test_a_loaded_template_can_be_deep_copied(tmp_path: Path):
    write(tmp_path, {'page.pt': "<p>${render_partial('who.pt')}</p>", 'who.pt': '[${exists: req}]'})
    engine = Templates(tmp_path)
    page = copy.deepcopy(engine.page('page.pt'))
    assert page is not engine.page('page.pt')
    assert page.render() == '<p>[0]</p>'
    assert copy.deepcopy({'engine': engine})['engine'] is engine


# --- start ----------------------------------------------------------------------------------------


def test_a_missing_partial_stops_the_start_naming_it(tmp_path: Path):
    write(
        tmp_path,
        {'page.pt': "<main>${render_partial('nested.pt')}</main>", 'nested.pt': "${render_partial('gone.pt')}"},
    )
    with pytest.raises(ValueError, match=r'Template not found: gone\.pt\.'):
        Templates(tmp_path).start(('page.pt',), dev=False)


def test_a_missing_load_layout_stops_the_start_naming_it(tmp_path: Path):
    write(tmp_path, {'page.pt': '<html metal:use-macro="load: layouts/gone.pt"/>'})
    with pytest.raises(ValueError, match=r'gone\.pt'):
        Templates(tmp_path).start(('page.pt',), dev=False)


def test_a_broken_template_stops_the_start(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p tal:content="">x</p>', 'bad.pt': '<div tal:condition="x">', 'ok.pt': '<p/>'})
    engine = Templates(tmp_path, strict_tags=True)
    with pytest.raises(ParseError):
        engine.start(('bad.pt',), dev=False)
    engine.start(('ok.pt',), dev=False)


def test_start_compiles_layouts_and_partials_once_for_the_whole_object(tmp_path: Path):
    write(
        tmp_path,
        {
            'layout.pt': '<html metal:define-macro="layout"><div metal:define-slot="body"/></html>',
            'a.pt': '<html metal:use-macro="load: layout.pt"><div metal:fill-slot="body">${render_partial(\'p.pt\')}</div></html>',
            'b.pt': '<html metal:use-macro="load: layout.pt"><div metal:fill-slot="body">${render_partial(\'p.pt\')}</div></html>',
            'p.pt': '<span/>',
        },
    )
    engine = Templates(tmp_path)
    engine.start(('a.pt', 'b.pt'), dev=False)
    assert engine.compiles == {'a.pt': 1, 'b.pt': 1, 'layout.pt': 1, 'p.pt': 1}
    assert get(engine, 'a.pt', {}).text == '<html><div><span/></div></html>'
    assert engine.compiles == {'a.pt': 1, 'b.pt': 1, 'layout.pt': 1, 'p.pt': 1}


@pytest.mark.parametrize('how', ['view', 'load', 'partial'])
@pytest.mark.parametrize('strict_names', [True, False])
def test_the_caches_start_over_when_they_are_full(
    tmp_path: Path, how: str, strict_names: bool, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(loader, 'FILES_LIMIT', 5)
    write(tmp_path, {'load.pt': '<b metal:use-macro="load: ${n}"/>', 'partial.pt': '${render_partial(n, x=x)}'})
    write(tmp_path, {f'n{i}.pt': f'<i>{i} ${{x}}</i>' for i in range(20)})
    engine = Templates(tmp_path, strict_names=strict_names)
    most = 0
    for x in range(3):
        for i in range(20):
            name = f'n{i}.pt' if how == 'view' else f'{how}.pt'
            assert engine.render(name, {'n': f'n{i}.pt', 'x': x}).strip() == f'<i>{i} {x}</i>'
            most = max(most, len(engine.files), len(engine.compiles))
    assert most == 5


def test_paths_through_a_link_do_not_grow_the_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(loader, 'FILES_LIMIT', 5)
    write(tmp_path, {'page.pt': '<b metal:use-macro="load: ${n}"/>', 'n.pt': '<i>${x}</i>'})
    try:
        (tmp_path / 'up').symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip('no symlinks here')
    engine = Templates(tmp_path)
    for i in range(20):
        assert engine.render('page.pt', {'n': 'up/' * i + 'n.pt', 'x': i}) == f'<i>{i}</i>'
        assert len(engine.files) <= 5
        assert len(engine.compiles) <= 5


def test_a_full_cache_keeps_what_it_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Exactly full: nothing starts over, and nothing compiles again but a changed file.
    monkeypatch.setattr(loader, 'FILES_LIMIT', 5)
    names = [f'n{i}.pt' for i in range(4)]
    write(tmp_path, {'page.pt': '<b metal:use-macro="load: ${n}"/>', **dict.fromkeys(names, '<i>${x}</i>')})
    engine = Templates(tmp_path)
    engine.start((), dev=True)

    def render_all(x: int) -> None:
        for name in names:
            assert engine.render('page.pt', {'n': name, 'x': x}) == f'<i>{x}</i>'
            assert not kept or engine.files == kept

    kept: dict[Any, Any] = {}
    render_all(0)
    kept = dict(engine.files)
    assert len(kept) == 5
    render_all(1)
    assert engine.compiles == dict.fromkeys(['page.pt', *names], 1)
    changed = tmp_path / 'n0.pt'
    os.utime(changed, (changed.stat().st_atime, changed.stat().st_mtime + 5))
    render_all(2)
    assert engine.compiles == {**dict.fromkeys(['page.pt', *names], 1), 'n0.pt': 2}


def test_what_start_compiled_stays_when_the_caches_start_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # A site with more templates than the caches hold: `start` compiles ahead for good.
    monkeypatch.setattr(loader, 'FILES_LIMIT', 5)
    monkeypatch.setattr(chameleon_rs.kitewing, 'NAMES_LIMIT', 3)
    pages = [f'page{i}.pt' for i in range(20)]
    write(tmp_path, {name: '<b metal:use-macro="load: layout.pt"/>${render_partial("p.pt")}' for name in pages})
    write(tmp_path, {'layout.pt': '<i>${x}</i>', 'p.pt': '<s/>', 'any.pt': '<b metal:use-macro="load: ${n}"/>'})
    write(tmp_path, {f'n{i}.pt': '<u>${x}</u>' for i in range(20)})
    engine = Templates(tmp_path)
    compiled: list[str] = []
    count = engine.compiled

    def record(template: Any) -> None:
        compiled.append(Path(template.filename).name)
        count(template)

    monkeypatch.setattr(engine, 'compiled', record)
    engine.start(tuple(pages), dev=False)
    started = {*pages, 'layout.pt', 'p.pt'}
    assert sorted(compiled) == sorted(started)
    assert engine.compiles == dict.fromkeys(started, 1)
    compiled.clear()
    for x in range(3):
        for i, name in enumerate(pages):
            assert engine.render(name, {'x': x}) == f'<i>{x}</i><s/>'
            assert engine.render('any.pt', {'n': f'n{i}.pt', 'x': x}) == f'<u>{x}</u>'
            assert len(engine.files) <= 5 + len(started)
            assert len(engine.compiles) <= 5 + len(started)
        engine.start(tuple(pages), dev=False)
    assert 'n0.pt' in compiled
    assert not started & set(compiled)


def test_a_computed_partial_path_is_not_followed_at_start(tmp_path: Path):
    write(tmp_path, {'page.pt': '<main>${render_partial(name)}</main>', 'x.pt': '<x/>'})
    engine = Templates(tmp_path)
    engine.start(('page.pt',), dev=False)
    assert engine.compiles == {'page.pt': 1}


def test_dev_reloads_a_changed_file(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p>one</p>'})
    engine = Templates(tmp_path)
    engine.start(('page.pt',), dev=True)
    assert engine.render('page.pt') == '<p>one</p>'
    time.sleep(0.01)
    write(tmp_path, {'page.pt': '<p>two</p>'})
    page = tmp_path / 'page.pt'
    stat = page.stat()
    os.utime(page, (stat.st_atime, stat.st_mtime + 5))
    assert engine.render('page.pt') == '<p>two</p>'


# --- names ----------------------------------------------------------------------------------------


@pytest.mark.parametrize('name', ['../x.pt', '/etc/passwd', 'a/../../x.pt', ' page.pt', 'a\\b.pt', 'pkg:x.pt', ''])
def test_strict_names_refuses_a_name_that_could_leave_the_folder(tmp_path: Path, name: str):
    folder = write(tmp_path / 'templates', {'page.pt': '<p/>'})
    write(tmp_path, {'x.pt': '<secret/>'})
    engine = Templates(folder)
    with pytest.raises(ValueError, match='Template not found'):
        engine.render_page(name, {}, FakeRequest(), {})
    with pytest.raises(ValueError, match='Template not found'):
        engine.start((name,), dev=False)


@pytest.mark.parametrize('how', ['literal', 'fallback', 'partial', 'layout', 'model', 'model in a partial'])
def test_a_load_path_that_ends_up_outside_the_folder_is_not_found(tmp_path: Path, how: str):
    folder = tmp_path / 't'
    load = '<b metal:use-macro="load: {}"/>'
    write(
        folder,
        {
            'sub/literal.pt': load.format('../../x.pt'),
            'sub/fallback.pt': load.format('../ok.pt | ../../x.pt'),
            'sub/partial.pt': "${render_partial('literal.pt')}",
            'sub/layout.pt': load.format('literal.pt'),
            'sub/model.pt': load.format('${n}'),
            'sub/model in a partial.pt': "${render_partial('model.pt', n=n)}",
            'ok.pt': '<ok/>',
        },
    )
    write(tmp_path, {'x.pt': '<x/>'})
    page = f'sub/{how}.pt'
    model = {'n': '../../x.pt'}
    engine = Templates(folder)
    if 'model' in how:
        engine.start((page,), dev=False)
        for n in ('../../x.pt', str(tmp_path / 'x.pt'), 'chameleon_rs:x.pt', '../../t2/x.pt'):
            with pytest.raises(ValueError, match='Template not found: '):
                engine.render(page, {'n': n})
        # What counts is where the path ends up.
        for n in ('../ok.pt', 'ok.pt', '../../t/ok.pt', str(folder / 'ok.pt')):
            assert engine.render(page, {'n': n}) == '<ok/>'
    else:
        with pytest.raises(ValueError, match='Template not found: .*strict_names'):
            engine.start((page,), dev=False)
    loose = Templates(folder, strict_names=False)
    loose.start((page,), dev=False)
    assert loose.render(page, model) == ('<ok/>' if how == 'fallback' else '<x/>')


def test_only_the_objects_own_folder_counts_for_load(tmp_path: Path):
    # Not one `chameleon_rs.configure` set, nor another object's, also when it holds this one.
    write(tmp_path, {'t/p.pt': '<b metal:use-macro="load: ${n}"/>', 'parts/x.pt': '<x/>', 'y.pt': '<y/>'})
    engine, around = Templates(tmp_path / 't'), Templates(tmp_path)
    chameleon_rs.configure(template_folder=str(tmp_path / 'parts'))
    try:
        for n in ('../parts/x.pt', '../y.pt'):
            with pytest.raises(ValueError, match='Template not found: '):
                engine.render('p.pt', {'n': n})
            assert around.render('t/p.pt', {'n': n}) in {'<x/>', '<y/>'}
    finally:
        chameleon_rs.clear()


def test_strict_names_off_allows_dot_dot(tmp_path: Path):
    folder = write(tmp_path / 'templates', {'page.pt': '<p/>'})
    write(tmp_path, {'x.pt': '<x/>'})
    assert Templates(folder, strict_names=False).render('../x.pt') == '<x/>'


def test_a_txt_name_is_escaped_as_html(tmp_path: Path):
    write(tmp_path, {'x.txt': '${value}\n', 'x.xml': '<x>${value}</x>'})
    engine = Templates(tmp_path)
    assert get(engine, 'x.txt', {'value': '<b>&'}).text == '&lt;b&gt;&amp;\n'
    assert get(engine, 'x.xml', {'value': '<b>&'}).text == '<x>&lt;b&gt;&amp;</x>'


# --- bytes ----------------------------------------------------------------------------------------


@pytest.mark.parametrize('value', ['plain ascii', 'non-ASCII — café \U0001f600'], ids=['ascii', 'non-ascii'])
def test_the_bytes_renders_are_the_str_render_encoded(tmp_path: Path, value: str):
    write(
        tmp_path,
        {
            'page.pt': '<main title="${value}">${value} é${render_partial(\'frag.pt\', value=value)}</main>\n',
            'frag.pt': '<p>${value}</p>\n',
        },
    )
    engine = Templates(tmp_path)
    model = {'value': value}
    for name in ('page.pt', 'frag.pt'):
        expected = engine.render(name, model).encode('utf-8')
        sync = engine.render_page(name, model, FakeRequest(), {})
        assert type(sync) is bytes
        assert sync == expected
        rendered = asyncio.run(engine.render_page_async(name, model, FakeRequest(), {}))
        assert type(rendered) is bytes
        assert rendered == expected
    page = get(engine, 'page.pt', model, htmx='frag.pt')
    assert page.body == engine.render('page.pt', model).encode('utf-8')


def test_lone_surrogates_raise_unicode_encode_error(tmp_path: Path):
    write(tmp_path, {'page.pt': '<p>${value}</p>'})
    engine = Templates(tmp_path)
    model = {'value': 'a\ud800b'}
    assert engine.render('page.pt', model) == '<p>a\ud800b</p>'
    with pytest.raises(UnicodeEncodeError):
        engine.render_page('page.pt', model, FakeRequest(), {})
    with pytest.raises(UnicodeEncodeError):
        asyncio.run(engine.render_page_async('page.pt', model, FakeRequest(), {}))


# --- escaping -------------------------------------------------------------------------------------


def both_renders(engine: Templates, name: str, model: dict[str, Any]) -> str:
    """The page as a ``def`` view renders it, which must be what an ``async def`` view gets."""
    page = engine.render_page(name, model, FakeRequest(), {})
    assert asyncio.run(engine.render_page_async(name, model, FakeRequest(), {})) == page
    return page.decode()


@pytest.mark.parametrize('space', [' ', '\t', '\n', '\f'], ids=['space', 'tab', 'newline', 'form feed'])
def test_an_unquoted_attributes_value_adds_no_attribute(tmp_path: Path, space: str):
    write(tmp_path, {'link.pt': '<a href=${x}>t</a>', 'page.pt': "<p>${render_partial('link.pt', x=x)}</p>"})
    engine = Templates(tmp_path)
    x = f'x{space}onmouseover=alert(1)'
    assert both_renders(engine, 'link.pt', {'x': x}) == f'<a href="{x}">t</a>'
    assert both_renders(engine, 'page.pt', {'x': x}) == f'<p><a href="{x}">t</a></p>'


@pytest.mark.parametrize(
    ('x', 'written'),
    [
        ('+alert(1)+', '+alert(1)+'),
        ('"+alert(1)+"', '&quot;+alert(1)+&quot;'),
        ("'+alert(1)+'", '&#39;+alert(1)+&#39;'),
    ],
)
def test_a_value_in_a_scripts_string_stays_in_it(tmp_path: Path, x: str, written: str):
    write(
        tmp_path,
        {
            'script.pt': '<script>var s = "<a href=${x}>t</a>";</script>',
            'page.pt': "<p>${render_partial('script.pt', x=x)}</p>",
        },
    )
    engine = Templates(tmp_path)
    script = f'<script>var s = "<a href={written}>t</a>";</script>'
    assert both_renders(engine, 'script.pt', {'x': x}) == script
    assert both_renders(engine, 'page.pt', {'x': x}) == f'<p>{script}</p>'


# --- awaitables -----------------------------------------------------------------------------------


def test_a_sync_render_of_an_awaitable_raises_and_leaves_it_unclosed(tmp_path: Path):
    write(tmp_path, {'awaits.pt': '<p>${value}</p>'})

    async def later() -> str:
        return 'never'

    coroutine = later()
    try:
        resp = get(Templates(tmp_path), 'awaits.pt', {'value': coroutine}, sync=True)
        assert resp.status == 500
        assert isinstance(resp.exception, TypeError)
        assert 'value' in str(resp.exception)
        assert 'async def' in str(resp.exception)
        del resp
        assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED
    finally:
        coroutine.close()


def test_a_sync_render_refuses_an_awaitable_in_a_partial_and_a_condition(tmp_path: Path):
    write(
        tmp_path,
        {
            'partial.pt': "<main>${render_partial('a.pt', v=value)}</main>",
            'a.pt': '<a>${v}</a>',
            'condition.pt': '<p tal:condition="value">x</p>',
        },
    )
    engine = Templates(tmp_path)

    async def later() -> str:
        return 'never'

    for name in ('partial.pt', 'condition.pt'):
        coroutine = later()
        try:
            with pytest.raises(TypeError, match='awaitable'):
                engine.render_page(name, {'value': coroutine}, FakeRequest(), {})
            assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED
        finally:
            coroutine.close()


def test_an_async_render_awaits_in_partials(tmp_path: Path):
    write(tmp_path, {'page.pt': "<main>${render_partial('a.pt', v=value)}</main>", 'a.pt': '<a>${v} ${req.path}</a>'})

    async def later() -> str:
        await asyncio.sleep(0)
        return 'awaited'

    assert get(Templates(tmp_path), 'page.pt', {'value': later()}).text == '<main><a>awaited /p</a></main>'


def test_concurrent_through_the_marks_options(tmp_path: Path):
    write(
        tmp_path,
        {
            'page.pt': "<main>${render_partial('a.pt', v=one)}${render_partial('a.pt', v=two)}</main>",
            'a.pt': '<a>${v} ${req.path}</a>',
        },
    )
    mark = template('page.pt', concurrent=True)
    assert dict(mark.options) == {'concurrent': True}
    assert dict(template('page.pt').options) == {}
    with pytest.raises(TypeError):
        template('page.pt', concurrent='yes')  # ty: ignore[invalid-argument-type]

    async def slow(text: str) -> str:
        await asyncio.sleep(0.3)
        return text

    def timed(**mark: Any) -> tuple[float, str]:
        started = time.perf_counter()
        resp = get(Templates(tmp_path), 'page.pt', {'one': slow('1'), 'two': slow('2')}, **mark)
        return time.perf_counter() - started, resp.text

    together, text = timed(concurrent=True)
    assert text == '<main><a>1 /p</a><a>2 /p</a></main>'
    one_by_one, text = timed()
    assert text == '<main><a>1 /p</a><a>2 /p</a></main>'
    assert together < 0.5 <= one_by_one


def test_http_error_from_a_template_reaches_kitewing(tmp_path: Path):
    write(
        tmp_path, {'page.pt': '<p>${fail()}</p>', 'partial.pt': "<main>${render_partial('page.pt', fail=fail)}</main>"}
    )

    def fail() -> None:
        raise HTTPError(404)

    async def fail_later() -> None:
        raise HTTPError(403)

    engine = Templates(tmp_path)
    for name in ('page.pt', 'partial.pt'):
        for sync in (True, False):
            resp = get(engine, name, {'fail': fail}, sync=sync)
            assert resp.status == 404
            assert type(resp.exception) is HTTPError
    write(tmp_path, {'awaited.pt': '<p>${fail()}</p>'})
    assert get(engine, 'awaited.pt', {'fail': fail_later}).status == 403


# --- the model ------------------------------------------------------------------------------------


class Watched:
    """A value a weak reference can watch."""

    def __str__(self) -> str:
        return 'watched'


def test_the_model_is_left_as_it_was_and_kept_by_nobody(tmp_path: Path):
    write(
        tmp_path,
        {
            'page.pt': '<main tal:repeat="i items">${i}${render_partial(\'a.pt\', w=w)}</main><p tal:define="global g 1"/>',
            'a.pt': '<a tal:define="x 1">${w}</a>',
        },
    )
    engine = Templates(tmp_path)
    for sync in (True, False):
        w = Watched()
        model = {'items': [1, 2], 'w': w}
        copied = dict(model)
        watched = weakref.ref(w)
        resp = get(engine, 'page.pt', model, sync=sync)
        assert resp.text.startswith('<main>1<a>watched</a></main>')
        assert model == copied
        del model, copied, resp, w
        gc.collect()
        assert watched() is None


@pytest.mark.parametrize(
    'page',
    [
        "<main>${render_partial('a.pt')}</main>",
        '<main tal:define="h render_partial(\'a.pt\')">${h}</main>',
    ],
    ids=['native', 'python'],
)
@pytest.mark.parametrize('sync', [True, False], ids=['def', 'async'])
def test_the_request_is_kept_by_nobody_once_the_response_is_gone(tmp_path: Path, page: str, sync: bool):
    # Where this engine could keep `req`: the render's state, a native partial frame, and the
    # thread's current request that a partial called as Python reads.
    write(tmp_path, {'page.pt': page, 'a.pt': '<a>${req.path}</a>'})
    app = App(templates=Templates(tmp_path))
    seen: list[weakref.ref[Request]] = []

    if sync:

        @app.get('/p')
        @template('page.pt')
        def page_sync(req: Request) -> Any:
            seen.append(weakref.ref(req))
            return {}

    else:

        @app.get('/p')
        @template('page.pt')
        async def page_async(req: Request) -> Any:
            seen.append(weakref.ref(req))
            return {}

    with app.test_client() as client:
        resp = client.get('/p')
        assert resp.text == '<main><a>/p</a></main>'
        del resp
        gc.collect()
        assert len(seen) == 1
        assert seen[0]() is None
    assert _native.current_request() is None


# --- settings on the object -----------------------------------------------------------------------


def test_markdown_through_the_objects_profiles_with_no_configure(tmp_path: Path):
    write(tmp_path, {'page.pt': '<div>${markdown: text}</div>'})
    assert _settings.markdown_profiles == {}
    engine = Templates(tmp_path, markdown=True)
    assert get(engine, 'page.pt', {'text': '*hi* <b>'}).text == '<div><p><em>hi</em> &lt;b&gt;</p>\n</div>'
    with pytest.raises(ExpressionError):
        Templates(tmp_path).start(('page.pt',), dev=False)
    assert _settings.markdown_profiles == {}


def test_process_wide_settings_do_not_reach_an_objects_templates(tmp_path: Path):
    pages = "<main>${render_partial('p.pt')} ${exists: extra} ${render_partial('sub/q.pt')}</main>"
    own = write(tmp_path / 'own', {'page.pt': pages, 'p.pt': '<p>own</p>', 'sub/q.pt': "${render_partial('p.pt')}"})
    other = write(tmp_path / 'other', {'page.pt': pages, 'p.pt': '<p>other</p>', 'only.pt': '<o/>'})
    write(own, {'missing.pt': "${render_partial('only.pt')}"})
    engine = Templates(own)
    chameleon_rs.configure(template_folder=str(other), builtins={'extra': 1}, partial_search='registered')
    try:
        assert engine.render('page.pt') == '<main><p>own</p> 0 <p>own</p></main>'
        with pytest.raises(ValueError, match=r'Template not found: only\.pt'):
            engine.render('missing.pt')
    finally:
        chameleon_rs.clear()


def test_two_objects_with_different_folders_find_their_own_partials(tmp_path: Path):
    one = write(tmp_path / 'one', {'page.pt': "<main>${render_partial('p.pt')}</main>", 'p.pt': '<p>one</p>'})
    two = write(tmp_path / 'two', {'page.pt': "<main>${render_partial('p.pt')}</main>", 'p.pt': '<p>two</p>'})
    first, second = Templates(one), Templates(two)
    first.start(('page.pt',), dev=False)
    second.start(('page.pt',), dev=False)
    assert get(first, 'page.pt', {}).text == '<main><p>one</p></main>'
    assert get(second, 'page.pt', {}).text == '<main><p>two</p></main>'
    assert first.render('page.pt') == '<main><p>one</p></main>'


def test_the_process_wide_settings_are_neither_needed_nor_changed(tmp_path: Path):
    write(tmp_path, {'page.pt': "<main>${render_partial('p.pt')}</main>", 'p.pt': '<p/>'})
    assert _settings.partials is None
    assert get(Templates(tmp_path), 'page.pt', {}).text == '<main><p/></main>'
    assert _settings.partials is None
    assert all(slot is None for slot in _settings.views.values())


def test_registered_partial_search_looks_in_the_folder_only(tmp_path: Path):
    write(tmp_path, {'sub/page.pt': "<main>${render_partial('p.pt')}</main>", 'sub/p.pt': '<p/>'})
    assert Templates(tmp_path).render('sub/page.pt') == '<main><p/></main>'
    with pytest.raises(ValueError, match='Template not found'):
        Templates(tmp_path, partial_search='registered').render('sub/page.pt')


def test_restricted_namespace_off_allows_alpine_attributes(tmp_path: Path):
    write(tmp_path, {'page.pt': '<div x-on:click="open = true" :class="a">${value}</div>'})
    with pytest.raises(KeyError, match='Undefined namespace prefix: x-on'):
        Templates(tmp_path).render('page.pt', {'value': 1})
    assert Templates(tmp_path, restricted_namespace=False).render('page.pt', {'value': 1}) == (
        '<div x-on:click="open = true" :class="a">1</div>'
    )


def test_the_settings_are_read_only(tmp_path: Path):
    engine = Templates(tmp_path)
    assert engine.strict_names is True
    with pytest.raises(AttributeError):
        engine.strict_names = False  # ty: ignore[invalid-assignment]
    with pytest.raises(ValueError, match='partial_search'):
        Templates(tmp_path, partial_search='everywhere')
    with pytest.raises(TypeError):
        Templates(tmp_path, strict_tags=1)  # ty: ignore[invalid-argument-type]


def test_start_from_many_threads_at_once_while_rendering(tmp_path: Path):
    write(tmp_path, {f'p{i}.pt': f"<main>${{render_partial('shared.pt')}}{i}</main>" for i in range(20)})
    write(tmp_path, {'shared.pt': '<s>${req.path}</s>'})
    engine = Templates(tmp_path)
    names = tuple(sorted(f'p{i}.pt' for i in range(20)))
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def run(i: int) -> None:
        try:
            barrier.wait(10)
            if i % 2:
                engine.start(names, dev=False)
            else:
                for name in names:
                    assert engine.render_page(name, {}, FakeRequest(), {}).startswith(b'<main><s>/p</s>')
        except BaseException as e:  # noqa: BLE001 - reported by the assert below
            errors.append(e)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    assert set(engine.compiles.values()) == {1}


# --- free-threading -------------------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(sys, '_is_gil_enabled') or sys._is_gil_enabled(), reason='a free-threaded build')
def test_importing_the_adapter_leaves_the_gil_off():
    code = 'import sys, chameleon_rs.kitewing; assert not sys._is_gil_enabled(), "the GIL was turned on"'
    subprocess.run([sys.executable, '-W', 'error', '-c', code], check=True)
