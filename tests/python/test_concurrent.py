"""`render_async` with `@concurrent` calls, with partials that render in tasks of their own
(`concurrent=True`), and with awaitable arguments of a partial: what runs at the same time, in what
order it is written, and what happens to the rest when one fails or the render is cancelled."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

import chameleon_rs
import chameleon_rs.config
import pytest
from asynctest import aw, aw_raise, no_unawaited_coroutines, run
from chameleon_rs import PageTemplate, concurrent
from chameleon_rs.template import render_page_async
from fresh_python import run_python

# -- `@concurrent` calls ---------------------------------------------------------------------


@concurrent
async def cslow(value: Any, delay: float = 0.05) -> Any:
    await asyncio.sleep(delay)
    return value


def test_concurrent_values_run_at_the_same_time() -> None:
    page = PageTemplate(
        '<p tal:repeat="i range(6)">${cslow(lt + str(i))} a${cslow(i)}b</p><i title="x${cslow(amp)}">${cslow(1)}</i>'
    )
    start = time.perf_counter()
    out = run(page.render_async(cslow=cslow, lt='<', amp='&'))
    elapsed = time.perf_counter() - start
    assert out == page.render(cslow=lambda v: v, lt='<', amp='&')
    assert elapsed < 0.04 * 14 / 2, elapsed  # 14 calls of 50 ms: well under half of 0.7 s


def test_concurrent_values_are_awaited_in_place_where_output_may_be_taken_back() -> None:
    order: list[str] = []

    @concurrent
    async def mark(name: str) -> str:
        order.append(name)
        await asyncio.sleep(0)
        return name

    page = PageTemplate(
        '${mark("a")}<p tal:on-error="string:E">${mark("b")}</p><p i18n:translate="">x ${mark("c")}</p>'
        '<b tal:content="mark(\'d\')"/><i tal:condition="mark(\'e\')">${mark("f")}</i>'
    )
    out = run(page.render_async(mark=mark))
    assert out == 'a<p>b</p><p>x c</p><b>d</b><i>f</i>'


def test_concurrent_values_still_fill_in_document_order() -> None:
    @concurrent
    async def after(delay: float, value: str) -> str:
        await asyncio.sleep(delay)
        return value

    page = PageTemplate('<i tal:repeat="n range(5)">${after(0.05 - n / 100, n)}</i>')
    assert run(page.render_async(after=after)) == '\n'.join(f'<i>{n}</i>' for n in range(5))


def test_concurrent_fan_out_is_bounded() -> None:
    running = 0
    most = 0

    @concurrent
    async def load(n: int) -> int:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.001)
        running -= 1
        return n

    count = chameleon_rs.config.CONCURRENT_LIMIT * 3
    page = PageTemplate('<i tal:repeat="n range(count)">${load(n)}</i>')
    out = run(page.render_async(load=load, count=count))
    assert out == '\n'.join(f'<i>{n}</i>' for n in range(count))
    assert most <= chameleon_rs.config.CONCURRENT_LIMIT + 1, most


def test_structure_of_a_concurrent_call_is_converted_wherever_it_is_awaited() -> None:
    @concurrent
    async def helper() -> str:
        return await aw('<b>x</b>')

    # As a task (text), and in place (a condition's content, `tal:on-error`).
    page = PageTemplate(
        '<p>${structure: helper()}|${helper()}</p><i tal:content="structure: helper()"/>'
        '<u tal:on-error="string:e">${structure: helper()}</u>'
    )
    want = '<p><b>x</b>|&lt;b&gt;x&lt;/b&gt;</p><i><b>x</b></i><u><b>x</b></u>'
    assert run(page.render_async(helper=helper)) == want


@pytest.mark.parametrize('prefix', ['', 'structure: ', 'markdown: '])
def test_a_concurrent_call_under_structure_or_markdown_stays_concurrent(prefix: str) -> None:
    chameleon_rs.configure(markdown=True)
    running = 0
    most = 0

    @concurrent
    async def slow(value: str) -> str:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return value

    source = ''.join(f'<p>${{{prefix}slow("x")}}</p>' for _ in range(3))
    try:
        asyncio.run(PageTemplate(source).render_async(slow=slow))
    finally:
        chameleon_rs._settings.clear()
    assert most == 3


def test_concurrent_values_in_a_sync_render_are_values() -> None:
    call = cslow(1)
    try:
        assert PageTemplate('${v}').render(v=call).startswith('&lt;ConcurrentCall')
    finally:
        call.awaitable.close()  # ty: ignore[unresolved-attribute] - a coroutine


# The placeholder a process's first render would get from a predictable nonce: user text equal to it
# must stay text.
PREDICTABLE_PLACEHOLDER = (
    '\U0010fffd' + f'{0x9E3779B97F4A7C15 ^ (0x9E3779B97F4A7C15 >> 31):016x}' + '00000000\U0010fffd'
)


def test_text_equal_to_a_placeholder_stays_text() -> None:
    page = PageTemplate('<p title="${q}">x</p><div>${slow(v)}</div>${q}')
    out = run(page.render_async(slow=cslow, q=PREDICTABLE_PLACEHOLDER, v='<b>"t"</b>'))
    assert out == page.render(slow=lambda v: v, q=PREDICTABLE_PLACEHOLDER, v='<b>"t"</b>')
    assert '<b>' not in out


# -- Errors and cancellation -----------------------------------------------------------------


def test_concurrent_value_error_and_cancellation_of_the_others() -> None:
    cancelled = []

    @concurrent
    async def slow() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return 'never'

    @concurrent
    async def bad() -> str:
        await asyncio.sleep(0.01)
        raise KeyError('bad')

    page = PageTemplate('<div>\n${bad()}${slow()}</div>')
    with pytest.raises(KeyError) as error:
        run(page.render_async(bad=bad, slow=slow))
    assert 'Expression: "bad()"' in str(error.value)
    assert '(line 2: col 2)' in str(error.value)
    run(asyncio.sleep(0.01))
    assert cancelled == [True]


def test_a_lone_concurrent_value_error_has_its_expression() -> None:
    # With one task left the render awaits the task itself, and the event loop throws that task's
    # error into the render: it is the expression's error, not one thrown in from outside.
    @concurrent
    async def bad() -> str:
        await asyncio.sleep(0.001)
        raise KeyError('bad')

    with pytest.raises(KeyError) as error:
        run(PageTemplate('<div>\n${bad()}</div>').render_async(bad=bad))
    assert 'Expression: "bad()"' in str(error.value)
    assert '(line 2: col 2)' in str(error.value)


def test_a_failed_render_waits_for_its_cancelled_tasks() -> None:
    finished: list[str] = []

    @concurrent
    async def slow() -> str:
        try:
            await asyncio.sleep(10)
        finally:
            await asyncio.sleep(0.01)  # cleanup that itself awaits
            finished.append('slow')
        return 'never'

    @concurrent
    async def bad() -> str:
        await asyncio.sleep(0.01)
        raise KeyError('bad')

    async def main() -> None:
        with pytest.raises(KeyError):
            await PageTemplate('${slow()}${bad()}').render_async(slow=slow, bad=bad)
        # Already done when the error arrives (TaskGroup semantics).
        assert finished == ['slow']

    run(main())


@concurrent
async def bad() -> str:
    await asyncio.sleep(0.01)
    raise KeyError('bad')


def test_a_failed_concurrent_call_does_not_wait_for_slower_calls_before_it() -> None:
    @concurrent
    async def slow() -> str:
        await asyncio.sleep(10)
        return 'never'

    page = PageTemplate('<div>${slow()}</div><div>${bad()}</div>')
    start = time.perf_counter()
    with pytest.raises(KeyError) as error:
        run(page.render_async(bad=bad, slow=slow))
    assert time.perf_counter() - start < 2
    assert 'Expression: "bad()"' in str(error.value)


def slow_cleanup(cleaned: list[str]) -> Any:
    @concurrent
    async def slow() -> str:
        try:
            await asyncio.sleep(10)
        finally:
            # A cleanup that awaits (closing a connection): the join stays open meanwhile.
            await asyncio.sleep(0.2)
            cleaned.append('slow')
        return 'never'

    return slow


def test_cancellation_during_the_join_is_not_swallowed() -> None:
    cleaned: list[str] = []
    page = PageTemplate('${bad()}${slow()}')

    async def main() -> None:
        task = asyncio.ensure_future(page.render_async(bad=bad, slow=slow_cleanup(cleaned)))
        await asyncio.sleep(0.1)  # `bad` failed; the render waits for `slow`'s cleanup
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.3)

    # (Cancelling the render cancels the gather it waits on, and so the cleanup itself, as
    # cancelling a `TaskGroup`'s owner does: asyncio's semantics, nothing to assert there.)
    run(main())


def test_timeout_during_the_join_is_a_timeout() -> None:
    page = PageTemplate('${bad()}${slow()}')

    async def main() -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1):
                await page.render_async(bad=bad, slow=slow_cleanup([]))
        await asyncio.sleep(0.3)

    run(main())


def test_cancelling_a_render_cancels_its_concurrent_tasks() -> None:
    cancelled = []

    @concurrent
    async def slow() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return 'never'

    async def main() -> None:
        task = asyncio.ensure_future(PageTemplate('${slow()}${slow()}').render_async(slow=slow))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    run(main())
    assert cancelled == [True, True]


def test_a_cancelled_render_waits_for_its_tasks() -> None:
    finished: list[str] = []

    @concurrent
    async def slow() -> str:
        try:
            await asyncio.sleep(10)
        finally:
            await asyncio.sleep(0.01)
            finished.append('slow')
        return 'never'

    async def main() -> None:
        task = asyncio.ensure_future(PageTemplate('${slow()}${slow()}').render_async(slow=slow))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished == ['slow', 'slow']

    run(main())


def test_a_cancelled_concurrent_call_ends_the_render_at_once() -> None:
    @concurrent
    async def cancelled() -> str:
        raise asyncio.CancelledError

    @concurrent
    async def slow() -> str:
        await asyncio.sleep(10)
        return 'never'

    page = PageTemplate('${cancelled()}${slow()}')
    start = time.perf_counter()
    with pytest.raises(asyncio.CancelledError):
        run(page.render_async(cancelled=cancelled, slow=slow))
    assert time.perf_counter() - start < 2


def test_cancelled_concurrent_calls_leave_no_never_awaited_warning() -> None:
    @concurrent
    async def slow() -> str:
        await asyncio.sleep(10)
        return 'never'

    def fails() -> str:
        raise KeyError('now')

    # The render fails in the same step that started the tasks: they are cancelled before
    # they ever run.
    page = PageTemplate('${slow()}${slow()}${fails()}')
    with no_unawaited_coroutines():
        with pytest.raises(KeyError):
            run(page.render_async(slow=slow, fails=fails))
        run(asyncio.sleep(0))


@pytest.mark.parametrize('prefix', ['', 'structure: '])
def test_a_concurrent_call_never_started_is_closed(prefix: str) -> None:
    # The render fails before the helper's task first runs: the task is cancelled, which must close
    # the helper's own coroutine, also with `structure:` around the call.
    @concurrent
    async def helper() -> str:
        return '<b>x</b>'

    page = PageTemplate('<p>${' + prefix + 'helper()}${1 / 0}</p>')
    with no_unawaited_coroutines(), pytest.raises(ZeroDivisionError):
        run(page.render_async(helper=helper))


def test_a_render_resumed_before_its_task_is_done_raises() -> None:
    # A driver that is not an event loop's task, sending again while the one task the render waits
    # for is pending: awaiting a task twice is a `RuntimeError`, as in a coroutine.
    @concurrent
    async def slow() -> str:
        await asyncio.sleep(0.01)
        return 'x'

    async def main() -> None:
        render = PageTemplate('<p>${slow()}</p>').render_async(slow=slow)
        render.send(None)
        # The task is cancelled and waited for first, then the error is raised.
        render.send(None)
        await asyncio.sleep(0.05)
        with pytest.raises(RuntimeError, match="await wasn't used with future"):
            render.send(None)
        assert len(asyncio.all_tasks()) == 1

    run(main())


def test_an_exception_thrown_into_the_placeholder_wait_is_raised() -> None:
    # `throw()` while the render waits for its concurrent calls must end the render, not be dropped.
    # After `GeneratorExit` a closing coroutine may not yield again, even with calls pending.
    @concurrent
    async def slow() -> str:
        await asyncio.sleep(10)
        return 'never'

    async def drive(error: BaseException) -> Optional[BaseException]:
        awaitable = render_page_async(PageTemplate('${slow()}${slow()}'), None, {'slow': slow}, False)
        assert not isinstance(awaitable, str)
        iterator = awaitable.__await__()
        next(iterator)
        try:
            yielded = iterator.throw(error)
        except BaseException as e:  # noqa: BLE001 - what the render raised
            return e
        # The other tasks are cancelled and joined first: the error comes after.
        try:
            iterator.send(None)
        except BaseException as e:  # noqa: BLE001
            return e
        del yielded
        return None

    raised = run(drive(ValueError('thrown')))
    assert isinstance(raised, ValueError), raised
    assert str(raised) == 'thrown'
    assert isinstance(run(drive(GeneratorExit())), GeneratorExit)


# -- Partials that render in tasks (`concurrent=True`) ---------------------------------------


def test_partial_fan_out(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'card.pt').write_text('<li tal:define="d data">${title}:${d}${render_partial("inner.pt", v=d)}</li>')
    (tmp_path / 'inner.pt').write_text('<i>${v}</i>')

    async def slow(v: Any) -> Any:
        await asyncio.sleep(0.05)
        return v

    body = (
        '<ul><tal:x repeat="i range(6)">${render_partial("card.pt", title=i, data=slow(i * 10))}</tal:x></ul>'
        "<p title=\"${render_partial('inner.pt', v=slow('a&'))}\">"
        '${render_partial("inner.pt", v=1)}</p>'
    )
    plain = PageTemplate(body)
    fanned = PageTemplate(body, concurrent=True)
    start = time.perf_counter()
    want = run(plain.render_async(slow=slow))
    sequential = time.perf_counter() - start
    start = time.perf_counter()
    got = run(fanned.render_async(slow=slow))
    fan_out = time.perf_counter() - start
    assert got == want
    assert fan_out < sequential / 2, (fan_out, sequential)


def test_partial_fan_out_error_is_the_partials_render_error(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'bad.pt').write_text('<p tal:define="d data">${d["missing"]}</p>')
    page = PageTemplate('${render_partial("bad.pt", data=aw({}))}', concurrent=True)
    with pytest.raises(KeyError) as error:
        run(page.render_async(aw=aw))
    assert 'bad.pt' in str(error.value)


def test_a_fanned_out_partial_starts_no_tasks_of_its_own(tmp_path: Path, configured: Path) -> None:
    # A `@concurrent` call inside a native partial is awaited in place, also when the partial
    # itself renders in a task: otherwise each of a page's partials could start as many tasks
    # as the page may (`CONCURRENT_LIMIT`), the count set by render data.
    (tmp_path / 'row.pt').write_text('<li tal:repeat="j range(5)">${v}${helper(j)}</li>')
    running = peak = 0

    @chameleon_rs.concurrent
    async def helper(value: Any) -> Any:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        try:
            await asyncio.sleep(0.001)
            return value
        finally:
            running -= 1

    page = PageTemplate('${render_partial("row.pt", v=aw(1), helper=helper)}', concurrent=True)
    assert run(page.render_async(aw=aw, helper=helper)).count('<li>') == 5
    assert peak == 1


def test_cancelled_partial_arguments_leave_no_never_awaited_warning(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'card.pt').write_text('<b>${data}</b>')

    async def load(value: Any) -> Any:
        await asyncio.sleep(0.01)
        return value

    def fails() -> str:
        raise KeyError('now')

    page = PageTemplate(
        '${render_partial("card.pt", data=load(1))}${render_partial("card.pt", data=load(2))}${fails()}',
        concurrent=True,
    )
    with no_unawaited_coroutines():
        with pytest.raises(KeyError):
            run(page.render_async(load=load, fails=fails))
        run(asyncio.sleep(0))


# -- Awaitable arguments of a partial --------------------------------------------------------


def test_a_coroutine_argument_beside_plain_ones_is_awaited_once(tmp_path: Path, configured: Path) -> None:
    # A partial whose arguments are all plain builtins skips wrapping coroutine arguments; one
    # coroutine among them is still wrapped, and awaited once however often it is used.
    (tmp_path / 'twice.pt').write_text('${value}-${value} ${n} ${items[0]}')
    page = PageTemplate('<p>${render_partial("twice.pt", value=aw("V"), n=1, items=["i"])}</p>')
    with no_unawaited_coroutines():
        assert run(page.render_async(aw=aw)) == '<p>V-V 1 i</p>'


def test_one_coroutine_under_two_keywords_is_one_value(tmp_path: Path, configured: Path) -> None:
    (tmp_path / 'both.pt').write_text('${a}+${b}')
    page = PageTemplate('<p>${render_partial("both.pt", a=v, b=v)}</p>')
    with no_unawaited_coroutines():
        assert run(page.render_async(v=aw('V'))) == '<p>V+V</p>'


async def value_of(value: Any) -> Any:
    return value


@pytest.mark.parametrize('concurrent', [False, True])
def test_a_partials_awaitable_argument_can_be_used_twice(configured: Path, concurrent: bool) -> None:
    # A coroutine can be awaited only once, and the partial uses this one twice.
    (configured / 'card.pt').write_text('<i>${v}${v}</i>')
    page = PageTemplate('<p>${render_partial("card.pt", v=v)}</p>', concurrent=concurrent)
    assert run(page.render_async(v=value_of(1))) == '<p><i>11</i></p>'


@pytest.mark.parametrize('fan_out', [False, True])
def test_a_concurrent_call_passed_to_a_partial_is_awaited_once(tmp_path: Path, configured: Path, fan_out: bool) -> None:
    # As a coroutine argument: the partial's first use awaits it, later uses get that result.
    (tmp_path / 'p.pt').write_text('<i>${v}|<b tal:on-error="string:failed">${v}</b></i>')

    @chameleon_rs.concurrent
    async def helper(value: Any) -> Any:
        return await aw(value)

    page = PageTemplate('<p>${render_partial("p.pt", v=helper(1))}</p>', concurrent=fan_out)
    assert run(page.render_async(helper=helper)) == '<p><i>1|<b>1</b></i></p>'


@pytest.mark.parametrize('fan_out', [False, True])
def test_overlapping_reads_of_a_partials_argument_get_the_same_value(configured: Path, fan_out: bool) -> None:
    # The second reader arrives while the first is awaiting the coroutine.
    async def read(value: Any) -> Any:
        return await value

    async def both(value: Any) -> str:
        first, second, third = await asyncio.gather(read(value), read(value), read(value))
        return f'{first}|{second}|{third}|{await value}'

    async def failing(value: Any) -> str:
        results = await asyncio.gather(read(value), read(value), return_exceptions=True)
        return '|'.join(type(r).__name__ for r in results)

    (configured / 'pair.pt').write_text('${use(v)}')
    page = PageTemplate('${render_partial("pair.pt", v=value, use=use)}', concurrent=fan_out)
    assert run(page.render_async(value=aw('V'), use=both)) == 'V|V|V|V'
    assert run(page.render_async(value=aw_raise(LookupError('no')), use=failing)) == 'LookupError|LookupError'


@pytest.mark.parametrize('fan_out', [False, True])
def test_a_cancelled_reader_of_a_partials_argument_does_not_cancel_the_others(configured: Path, fan_out: bool) -> None:
    # The first reader's `CancelledError` (or the `GeneratorExit` of closing it) is its own. Kept as
    # the argument's error it would be raised in every other reader: cancellations nobody asked for,
    # which end the render past `tal:on-error`.
    async def read(value: Any) -> Any:
        return await value

    async def cancel_first(value: Any) -> str:
        first = asyncio.create_task(read(value))
        second = asyncio.create_task(read(value))
        await asyncio.sleep(0)
        first.cancel()
        results = await asyncio.gather(first, second, return_exceptions=True)
        return '|'.join(type(r).__name__ for r in results)

    async def close_first(value: Any) -> str:
        reader = value.__await__()
        next(reader)
        reader.close()
        return str(await value)

    async def slow() -> str:
        await asyncio.sleep(0.01)
        return 'V'

    (configured / 'p.pt').write_text('<b tal:on-error="string:handled">${use(v)}</b>')
    page = PageTemplate('${render_partial("p.pt", v=slow(), use=use)}', concurrent=fan_out)
    assert run(page.render_async(slow=slow, use=cancel_first)) == '<b>CancelledError|RuntimeError</b>'
    assert run(page.render_async(slow=slow, use=close_first)) == '<b>handled</b>'


@pytest.mark.parametrize('fan_out', [False, True])
def test_one_coroutine_under_two_keywords_of_a_partial_is_awaited_once(configured: Path, fan_out: bool) -> None:
    (configured / 'p.pt').write_text('${a}|${b}|${a}')
    page = PageTemplate('${render_partial("p.pt", a=v, b=v)}', concurrent=fan_out)
    assert run(page.render_async(v=aw('V'))) == 'V|V|V'


@pytest.mark.parametrize('fan_out', [False, True])
def test_a_partial_leaves_a_coroutine_argument_someone_else_holds(configured: Path, fan_out: bool) -> None:
    # A helper may keep an argument to await later, and the next partial may be given the same one
    # from the model, so a partial must not close its unused arguments when it returns.
    async def fetch() -> str:
        return 'V'

    async def later(page: PageTemplate, **data: Any) -> tuple[str, str]:
        saved: list[Any] = []
        out = await page.render_async(save=saved.append, **data)
        return out, await saved[0]

    (configured / 'save.pt').write_text('${save(v)}')
    (configured / 'slot.pt').write_text(
        '<i metal:define-macro="m"><b metal:define-slot="s"/></i><i metal:use-macro="macros.m">'
        '<b metal:fill-slot="s">${save(v)}</b></i>'
    )
    (configured / 'empty.pt').write_text('')
    (configured / 'show.pt').write_text('${v}')
    (configured / 'set.pt').write_text('<?python v = 42 ?>${v}')
    with no_unawaited_coroutines():
        page = PageTemplate('${render_partial("save.pt", v=fetch(), save=save)}', concurrent=fan_out)
        assert run(later(page, fetch=fetch)) == ('', 'V')
        page = PageTemplate('${render_partial("slot.pt", v=fetch(), save=save)}', concurrent=fan_out)
        assert run(later(page, fetch=fetch))[1] == 'V'
        page = PageTemplate(
            '${render_partial("empty.pt", v=shared)}${render_partial("show.pt", v=shared)}', concurrent=fan_out
        )
        assert run(page.render_async(shared=fetch())) == 'V'
        # An argument the partial overwrote was never used either.
        page = PageTemplate('${render_partial("set.pt", v=fetch())}', concurrent=fan_out)
        assert run(page.render_async(fetch=fetch)) == '42'


@pytest.mark.parametrize('fan_out', [False, True])
def test_a_partial_that_never_uses_a_coroutine_argument_closes_it(configured: Path, fan_out: bool) -> None:
    # Otherwise a render that went well warns that the coroutine was never awaited.
    started = []

    async def fetch() -> str:
        started.append(1)
        return 'V'

    @concurrent
    async def marked() -> str:
        started.append(1)
        return 'V'

    (configured / 'card.pt').write_text('<b tal:condition="False">${v}</b>')
    (configured / 'p.pt').write_text('${a}')
    with no_unawaited_coroutines():
        page = PageTemplate('${render_partial("card.pt", v=fetch())}', concurrent=fan_out)
        assert run(page.render_async(fetch=fetch)) == ''
        # A later keyword that fails: the ones before it are dropped as well.
        page = PageTemplate(
            '<b tal:on-error="string:fallback">${render_partial("p.pt", a=marked(), b=missing)}</b>',
            concurrent=fan_out,
        )
        assert run(page.render_async(marked=marked)) == '<b>fallback</b>'
    assert not started


def test_a_partial_not_found_leaves_no_argument_unawaited(configured: Path) -> None:
    page = PageTemplate('<p>${render_partial("missing.pt", v=fetch(1))}</p>')
    with no_unawaited_coroutines(), pytest.raises(ValueError, match='not found'):
        run(page.render_async(fetch=value_of))


def test_a_partial_not_found_leaves_the_models_coroutine_alone(configured: Path) -> None:
    # Only an argument made for the call is closed. One from the model is the caller's: the
    # template may still await it once `tal:on-error` has handled the missing partial.
    page = PageTemplate('<p tal:on-error="string:none">${render_partial("missing.pt", v=v)}</p>${v}')
    assert run(page.render_async(v=value_of(1))) == '<p>none</p>1'


def test_a_concurrent_call_passed_to_a_missing_partial_is_closed(tmp_path: Path, configured: Path) -> None:
    # As a coroutine argument is: the partial that would have awaited it does not exist.
    @concurrent
    async def helper() -> int:
        return 1

    page = PageTemplate('<p tal:on-error="string:missing">${render_partial("nope.pt", v=helper())}</p>')
    with no_unawaited_coroutines():
        assert run(page.render_async(helper=helper)) == '<p>missing</p>'


def test_a_partial_nested_too_deep_closes_its_coroutine_arguments(tmp_path: Path, configured: Path) -> None:
    # The call that hits the recursion limit never renders, so the coroutine it was passed
    # (which the partial would have awaited) is closed, not left to warn when collected.
    (tmp_path / 'loop.pt').write_text('${v}${render_partial("loop.pt", v=aw(1), aw=aw)}')
    page = PageTemplate('<p tal:on-error="error.type.__name__">${render_partial("loop.pt", v=aw(1), aw=aw)}</p>')
    with no_unawaited_coroutines(), pytest.raises(RecursionError):
        run(page.render_async(aw=aw))


@pytest.mark.parametrize(('value', 'limit'), [('8', 8), ('0', 1), ('many', 64)])
def test_the_limit_comes_from_the_environment(value: str, limit: int) -> None:
    code = 'from chameleon_rs import config; print(config.CONCURRENT_LIMIT)'
    done = run_python(code, CHAMELEON_CONCURRENT_LIMIT=value)
    assert done.stdout.strip() == str(limit), done.stderr
    assert ('must be a whole number' in done.stderr) == (value == 'many')
