"""The core under ``chameleon_rs.kitewing``, without Kitewing: ``_native.render_view`` (a page
render with a request, bytes output and the synchronous refusal of awaitables), a program's
``literal_paths``, and render errors of exception classes with native state passing through
unformatted (``exc.has_native_state``)."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any

import chameleon_rs
import pytest
from chameleon_rs import _native
from chameleon_rs.exc import has_native_state
from chameleon_rs.template import PageTemplate, PageTemplateFile


class Req:
    path = '/p'


def test_render_view_adds_req_and_leaves_the_model_alone():
    page = PageTemplate('<p>${req.path} ${value}</p>')
    model = {'value': 'v'}
    assert _native.render_view(page, model, Req()) == '<p>/p v</p>'
    assert model == {'value': 'v'}
    with pytest.raises(ValueError, match='req'):
        _native.render_view(page, {'req': 1}, Req())


def test_render_view_without_a_request_is_a_page_render():
    page = PageTemplate('<p>${value}</p>')
    assert _native.render_view(page, {'value': '<'}) == page.render(value='<') == '<p>&lt;</p>'


@pytest.mark.parametrize('value', ['ascii', 'café — \U0001f600'])
def test_bytes_output_is_the_str_encoded(value: str):
    page = PageTemplate('<p title="${value}">${value}</p>')
    text = page.render(value=value)
    assert _native.render_view(page, {'value': value}, as_bytes=True) == text.encode()
    awaitable = _native.render_view(page, {'value': value}, run_async=True, as_bytes=True)
    assert asyncio.run(_wait(awaitable)) == text.encode()


async def _wait(awaitable: Any) -> Any:
    return await awaitable


def test_bytes_output_with_a_lone_surrogate_raises():
    page = PageTemplate('<p>${value}</p>')
    with pytest.raises(UnicodeEncodeError):
        _native.render_view(page, {'value': '\udc80'}, as_bytes=True)
    with pytest.raises(UnicodeEncodeError):
        asyncio.run(_wait(_native.render_view(page, {'value': '\udc80'}, run_async=True, as_bytes=True)))


def test_refused_awaitables_raise_where_used_and_stay_open():
    page = PageTemplate('<p>${value}</p>')

    async def later() -> str:
        return 'x'

    coroutine = later()
    try:
        # As before by default: the coroutine's text.
        assert '&lt;coroutine object' in page.render(value=coroutine)
        with pytest.raises(TypeError, match=r'expression value is awaitable') as caught:
            _native.render_view(page, {'value': coroutine}, refuse_awaitables=True)
        assert 'async def' in str(caught.value)
        assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED
    finally:
        coroutine.close()


class AwaitableStr(str):
    closed = False

    def __await__(self) -> Any:
        yield from asyncio.sleep(0).__await__()
        return 'awaited str'

    def close(self) -> None:
        self.closed = True


class AwaitableDict(dict):
    closed = False

    def __await__(self) -> Any:
        yield from asyncio.sleep(0).__await__()
        return 'awaited dict'

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize('value', [AwaitableStr('x'), AwaitableDict(k=1)], ids=['str', 'dict'])
def test_builtin_subclasses_with_await_are_refused_and_awaited(value: Any):
    # Not exact builtins, so the type-pointer shortcut doesn't answer for them: a refusing sync
    # render raises and leaves the value as it is, the async render awaits it.
    page = PageTemplate('<p>${value}</p>')
    with pytest.raises(TypeError, match=type(value).__name__):
        _native.render_view(page, {'value': value}, refuse_awaitables=True)
    assert not value.closed

    async def main() -> Any:
        return await _native.render_view(page, {'value': value}, run_async=True)

    assert asyncio.run(main()) == f'<p>awaited {type(value).__mro__[1].__name__}</p>'


def test_the_request_reaches_native_and_python_partials(tmp_path: Path):
    (tmp_path / 'a.pt').write_text("<a>${req.path}${render_partial('b.pt')}</a>")
    (tmp_path / 'b.pt').write_text('<b>${req.path}</b>')
    (tmp_path / 'page.pt').write_text(
        "<main>${render_partial('a.pt')}<i tal:define=\"h render_partial('a.pt')\">${h}</i></main>"
    )
    page = PageTemplateFile(str(tmp_path / 'page.pt'))
    assert _native.render_view(page, {}, Req()) == '<main><a>/p<b>/p</b></a><i><a>/p<b>/p</b></a></i></main>'
    assert _native.current_request() is None


def test_the_request_is_current_while_a_concurrent_value_is_written():
    # Its text is written once the page's own render is done.
    seen: list[Any] = []

    class Fragment:
        def __html__(self) -> str:
            seen.append(_native.current_request())
            return '<b/>'

    @chameleon_rs.concurrent
    async def fragment() -> Fragment:
        await asyncio.sleep(0)
        return Fragment()

    page = PageTemplate('<p>${fragment()}${fragment()}</p>')
    req = Req()

    async def main() -> Any:
        return await _native.render_view(page, {'fragment': fragment}, req, run_async=True, concurrent=True)

    assert asyncio.run(main()) == '<p><b/><b/></p>'
    assert seen == [req, req]
    assert _native.current_request() is None


def test_literal_paths(tmp_path: Path):
    (tmp_path / 'page.pt').write_text(
        '<html tal:define="layout load: layout.pt">${render_partial(\' a.pt \', x=1)}'
        "<p tal:define=\"h render_partial('b.pt')\">${render_partial(name)}${render_partial('a.pt')}</p></html>"
    )
    template = PageTemplateFile(str(tmp_path / 'page.pt'))
    template.cook_check()
    program = template._compiled[0]
    assert program.literal_paths() == [('load', 'layout.pt'), ('partial', 'a.pt'), ('partial', 'b.pt')]


class Native(Exception):
    pass


def test_native_state_is_a_native_class_growing_the_struct():
    # A native class with fields (Kitewing's `HTTPError`) is tested in the Kitewing lane.
    assert not has_native_state(Native)
    assert not has_native_state(KeyError)
    assert not has_native_state(type('O', (OSError,), {}))
    # `__slots__` grow the struct too, but a Python class is copied as Chameleon copies it.
    slotted = type('Slotted', (Exception,), {'__slots__': ('status',)})
    assert slotted.__basicsize__ > Exception.__basicsize__
    assert not has_native_state(slotted)
    assert not has_native_state(type('Sub', (slotted,), {}))


def test_an_error_of_a_python_class_is_formatted_as_before():
    slotted = type('Slotted', (Exception,), {'__slots__': ('status',)})

    def fail() -> None:
        raise slotted('gone')

    page = PageTemplate('<p>${fail()}</p>')
    with pytest.raises(slotted) as caught:
        page.render(fail=fail)
    assert type(caught.value) is not slotted
    assert '- Expression: "fail()"' in str(caught.value)
