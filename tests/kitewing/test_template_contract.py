"""The engine contract suite (plan 014, T35): the same cases run against every engine installed, the fake always and
`chameleon_rs.kitewing` when the installed chameleon-rs has it, skipping with the reason otherwise. Each engine
supplies the six fixtures under `tests/contract_templates/<engine>/`.

Step 2 holds `start`'s duties: two threads at once, a cheap repeat counted in compiles, `dev=True` sticky, and a
missing include stopping the start. Step 4a-2 adds the render cases, each through a real route and the test client:
the fixtures' output, escaping in text and in an attribute, `req` reaching a partial, the fragment for an HTMX request,
a raise, an awaitable awaited, the model left as it was and kept by nobody, and cancellation at the response timeout
reaching the model awaitable the render waits on."""

import asyncio
import gc
import importlib.util
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from kitewing import App, TemplateMark
from template_engines import FakeEngine

FIXTURES = ('echo', 'with_partial', 'fragment', 'raises', 'awaits', 'missing_include')


@dataclass(frozen=True)
class Contracted:
    """One engine under the contract: how to make one, each fixture's name for it, and how to read what it compiled
    and whether it reloads."""

    make: Callable[[], Any]
    name: Callable[[str], str]
    compiles: Callable[[Any], dict[str, int]]
    reloading: Callable[[Any], bool]


def fake() -> Contracted:
    return Contracted(
        make=FakeEngine,
        name=lambda fixture: f'{fixture}.html',
        compiles=lambda engine: dict(engine.compiles),
        reloading=lambda engine: engine.reloading,
    )


def chameleon() -> Contracted:
    # chameleon-rs's adapter over its fixtures (plan 014, step 7): `Templates` counts its compiles by each template's
    # path in its folder, and says whether `start(..., dev=True)` turned reloading on.
    from chameleon_rs.kitewing import Templates

    folder = Path(__file__).parent / 'contract_templates' / 'chameleon'
    return Contracted(
        make=lambda: Templates(folder),
        name=lambda fixture: f'{fixture}.pt',
        compiles=lambda engine: engine.compiles,
        reloading=lambda engine: engine.reloading,
    )


def has_chameleon_adapter() -> bool:
    try:
        return importlib.util.find_spec('chameleon_rs.kitewing') is not None
    except ModuleNotFoundError:
        return False


ENGINES = [
    pytest.param(fake, id='fake'),
    pytest.param(
        chameleon,
        id='chameleon',
        marks=pytest.mark.skipif(
            not has_chameleon_adapter(), reason='the installed chameleon-rs has no chameleon_rs.kitewing'
        ),
    ),
]


@pytest.fixture(params=ENGINES)
def contracted(request: pytest.FixtureRequest) -> Contracted:
    return request.param()


def startable(contracted: Contracted) -> tuple[str, ...]:
    """Every fixture that compiles, sorted, as Kitewing hands names to `start`."""
    return tuple(sorted(contracted.name(f) for f in FIXTURES if f != 'missing_include'))


def test_start_compiles_every_name_and_a_repeat_compiles_nothing_again(contracted: Contracted):
    engine = contracted.make()
    names = startable(contracted)
    engine.start(names, dev=False)
    compiled = contracted.compiles(engine)
    assert set(names) <= set(compiled)
    engine.start(names, dev=False)
    engine.start(names[:1], dev=False)
    assert contracted.compiles(engine) == compiled
    assert all(count == 1 for count in compiled.values())


def test_start_from_two_threads_at_once_compiles_each_name_once(contracted: Contracted):
    engine = contracted.make()
    names = startable(contracted)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            barrier.wait(10)
            engine.start(names, dev=False)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    assert all(count == 1 for count in contracted.compiles(engine).values())


def test_dev_true_turns_reloading_on_and_it_stays_on(contracted: Contracted):
    engine = contracted.make()
    names = startable(contracted)
    engine.start(names, dev=False)
    assert contracted.reloading(engine) is False
    engine.start(names, dev=True)
    assert contracted.reloading(engine) is True
    engine.start(names, dev=False)
    assert contracted.reloading(engine) is True


def test_a_missing_include_stops_the_start_naming_the_missing_template(contracted: Contracted):
    engine = contracted.make()
    with pytest.raises(Exception, match='not_there'):
        engine.start((contracted.name('missing_include'),), dev=False)


# The render cases (step 4a-2), through a route on an app with the engine.


class Watched(dict[str, Any]):
    """A `dict` a weak reference can watch."""


def served(contracted: Contracted, fixture: str, model: Any, *, htmx: bool = False, timeout: float = 10) -> Any:
    """`model` rendered with `fixture` by a marked `async def` view at `/p`, as `GET /p`'s test response (the fragment
    fixture for an HTMX request when `htmx`), and the model the view returned, compared with a copy taken before."""
    app = App(templates=contracted.make())
    fragment = contracted.name('fragment') if htmx else None
    copied = dict(model) if isinstance(model, dict) else None

    @app.get('/p', response_timeout=timeout)
    @TemplateMark(contracted.name(fixture), htmx=fragment)
    async def page() -> Any:
        return model

    with app.test_client() as client:
        resp = client.get('/p', headers={'HX-Request': 'true'} if htmx else {})
    if copied is not None:
        assert model == copied
    return resp


def test_echo_escapes_in_text_and_in_an_attribute(contracted: Contracted):
    resp = served(contracted, 'echo', {'value': '<b>"x"&'})
    assert resp.status == 200
    text = resp.text
    assert '<b>' not in text and '"x"' not in text
    assert '&lt;b&gt;' in text and '&amp;' in text
    assert '&quot;' in text or '&#34;' in text


def test_with_partial_hands_req_to_the_partial(contracted: Contracted):
    resp = served(contracted, 'with_partial', {})
    assert '/p' in resp.text


def test_an_htmx_request_gets_the_fragment_alone(contracted: Contracted):
    page = served(contracted, 'echo', {'value': 'v'})
    fragment = served(contracted, 'echo', {'value': 'v'}, htmx=True)
    assert fragment.template == contracted.name('fragment')
    assert 'v' in fragment.text
    assert fragment.text != page.text


def test_raises_is_a_500_carrying_the_engines_error(contracted: Contracted):
    resp = served(contracted, 'raises', {})
    assert resp.status == 500
    assert isinstance(resp.exception, ValueError) or isinstance(resp.exception.__cause__, ValueError)


def test_awaits_writes_the_awaitables_result(contracted: Contracted):
    async def later() -> str:
        await asyncio.sleep(0)
        return 'awaited'

    resp = served(contracted, 'awaits', {'value': later()})
    assert 'awaited' in resp.text


def test_the_model_is_kept_by_nobody_once_the_response_is_gone(contracted: Contracted):
    model = Watched(value='x')
    watched = weakref.ref(model)
    resp = served(contracted, 'echo', model)
    assert resp.model is model
    del model, resp
    gc.collect()
    assert watched() is None


def test_a_cancellation_at_the_response_timeout_reaches_the_model_awaitable(contracted: Contracted):
    closed = threading.Event()

    async def slow() -> str:
        try:
            await asyncio.sleep(30)
        finally:
            closed.set()
        return 'never'

    resp = served(contracted, 'awaits', {'value': slow()}, timeout=0.2)
    assert resp.status == 503
    assert closed.wait(5)
