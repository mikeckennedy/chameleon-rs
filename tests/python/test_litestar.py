"""The decorator API of `chameleon_rs.litestar`, shared with the other framework modules. Its
template engine is tested in test_litestar_engine.py."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import sys
import threading
import time
import types
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any, assert_type

import pytest

pytest.importorskip('litestar')
httpx = pytest.importorskip('httpx')

import chameleon_rs
import chameleon_rs._settings
import chameleon_rs.litestar as ours
import chameleon_rs.web
from litestar import Controller, Litestar, Request, Response, Router, asgi, get, post
from litestar.config.csrf import CSRFConfig
from litestar.di import Provide
from litestar.response import Redirect
from litestar.response import Template as LitestarTemplate
from litestar.template import TemplateConfig
from litestar.testing import TestClient

# Older Litestar 2.x: no `FromPath` / `FromQuery`.
if TYPE_CHECKING:
    from litestar.params import FromPath, FromQuery
else:
    try:
        from litestar.params import FromPath, FromQuery
    except ImportError:  # pragma: no cover - Litestar before 2.25
        FromPath = FromQuery = None


# Litestar 2.25 deprecates parameters declared without `FromPath` / `FromQuery`. Most tests keep
# the older style, which every Litestar 2.x accepts.
pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning:litestar')


TEMPLATES = {
    'home/index.pt': '<h1>Hello ${a} ${b|"-"}!</h1>',
    'home/req.pt': '<p>${request.url.path} ${url_for("item", n=2)} ${a} [${csrf_token()}] ${structure: csrf_input}</p>',
    'errors/404.pt': '<h1>Not here ${what | "?"} ${url_for("item", n=4)}</h1>',
    'errors/500.pt': '<h1>Broken ${code | 0}</h1>',
    'test_litestar/bare.pt': '<p>bare ${a}</p>',
}


@pytest.fixture
def folder(tmp_path: Path) -> Any:
    for name, body in TEMPLATES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    ours.global_init(str(tmp_path), cache_init=False)
    yield tmp_path
    ours.clear()
    chameleon_rs._settings.clear()


def greet(context: Any, name: str) -> str:
    return f'hi {name} {context["a"]}'


@get('/items/{n:int}', name='item', sync_to_thread=False)
def item(n: int) -> str:
    return str(n)


httpx = pytest.importorskip('httpx')


jinja2 = pytest.importorskip('jinja2')


# --- The decorator API -----------------------------------------------------------------------


@dataclasses.dataclass
class Model:
    a: int
    b: str


def service() -> str:
    return 'svc'


class Pages(Controller):
    path = '/ctrl'

    @get('/{n:int}')
    @ours.template('home/index.pt')
    async def detail(self, n: int) -> dict[str, Any]:
        return {'a': n, 'b': 'ctrl'}


def decorator_app(**options: Any) -> Litestar:
    @get('/sync/{n:int}', sync_to_thread=False)
    @ours.template('home/index.pt')
    def sync_view(n: int, b: str = 'q', c: int = 0) -> dict[str, Any]:
        return {'a': n, 'b': b}

    @get('/async/{n:int}')
    @ours.template('home/index.pt')
    async def async_view(n: int, svc: str) -> dict[str, Any]:
        return {'a': n, 'b': svc}

    @get('/req')
    @ours.template('home/req.pt')
    async def req(request: Request) -> dict[str, Any]:
        return {'a': request.method}

    @get('/injected', sync_to_thread=True)
    @ours.template('home/req.pt')
    def injected() -> dict[str, Any]:
        return {'a': 'no request param'}

    @get('/model-wins')
    @ours.template('home/req.pt')
    async def model_wins() -> dict[str, Any]:
        return {'a': 1, 'url_for': lambda name, n: f'mine{n}'}

    @get('/missing/{n:int}')
    @ours.template('home/index.pt')
    async def missing(n: int) -> dict[str, Any]:
        if n == 1:
            ours.not_found(what='thing')
        if n == 2:
            ours.error('errors/500.pt', 503, code=42)
        ours.generic_error('errors/500.pt', 502, {'code': 7})

    @get('/sync-missing', sync_to_thread=False)
    @ours.template('home/index.pt')
    def sync_missing() -> dict[str, Any]:
        ours.not_found()

    @get('/redirect')
    @ours.template('home/index.pt')
    async def redirect() -> Any:
        return Redirect('/sync/1')

    @get('/native')
    @ours.template('home/index.pt')
    async def native() -> Any:
        return ours.Template('home/index.pt', context={'a': 'native'})

    @get('/plain', sync_to_thread=False)
    @ours.template('home/index.pt', 'text/plain', 201)
    def plain() -> Model:
        return Model(5, 'm')

    @get('/mimetype', sync_to_thread=False)
    @ours.template('home/index.pt', mimetype='application/xhtml+xml', status_code=202)
    def mimetype() -> dict[str, Any]:
        return {'a': 6}

    @get('/bare', sync_to_thread=False)
    @ours.template
    def bare() -> dict[str, Any]:
        return {'a': 'b'}

    @post('/form')
    @ours.template('home/index.pt')
    async def form(data: dict[str, Any]) -> dict[str, Any]:
        return {'a': data['x']}

    return Litestar(
        [sync_view, async_view, req, injected, model_wins, missing, sync_missing, redirect, native]
        + [plain, mimetype, bare, form, item, Pages],
        dependencies={'svc': Provide(service, sync_to_thread=False)},
        # The engine without a directory: the configured folder.
        template_config=TemplateConfig(engine=ours.ChameleonEngine()),
        **options,
    )


def test_decorated_handlers(folder: Path) -> None:
    with TestClient(decorator_app()) as client:

        def get_(url: str, **kwargs: Any) -> tuple[int, str, str]:
            r = client.get(url, **kwargs)
            return r.status_code, r.headers.get('content-type', ''), r.text

        html = 'text/html; charset=utf-8'
        assert get_('/sync/3') == (200, html, '<h1>Hello 3 q!</h1>')
        assert get_('/sync/3?b=<x>') == (200, html, '<h1>Hello 3 &lt;x&gt;!</h1>')
        assert get_('/sync/3?c=x')[0] == 400  # Litestar's validation of a query parameter
        assert get_('/sync/x')[0] == 404  # and of the path's
        assert get_('/async/4') == (200, html, '<h1>Hello 4 svc!</h1>')
        assert get_('/req') == (
            200,
            html,
            '<p>/req /items/2 GET [] <input type="hidden" name="_csrf_token" value="" /></p>',
        )
        assert get_('/injected')[2] == (
            '<p>/injected /items/2 no request param [] <input type="hidden" name="_csrf_token" value="" /></p>'
        )
        assert get_('/model-wins')[2].startswith('<p>/model-wins mine2 1')
        assert get_('/missing/1') == (404, html, '<h1>Not here thing /items/4</h1>')
        assert get_('/missing/2') == (503, html, '<h1>Broken 42</h1>')
        assert get_('/missing/3') == (502, html, '<h1>Broken 7</h1>')
        assert get_('/sync-missing') == (404, html, '<h1>Not here ? /items/4</h1>')
        r = client.get('/redirect', follow_redirects=False)
        assert (r.status_code, r.headers['location']) == (302, '/sync/1')
        assert get_('/native') == (200, html, '<h1>Hello native -!</h1>')
        assert get_('/plain') == (201, 'text/plain; charset=utf-8', '<h1>Hello 5 m!</h1>')
        assert get_('/mimetype') == (202, 'application/xhtml+xml', '<h1>Hello 6 -!</h1>')
        assert get_('/bare') == (200, html, '<p>bare b</p>')
        assert get_('/ctrl/8') == (200, html, '<h1>Hello 8 ctrl!</h1>')
        r = client.post('/form', json={'x': 'posted'})
        assert (r.status_code, r.text) == (201, '<h1>Hello posted -!</h1>')


@pytest.mark.skipif(FromPath is None, reason='FromPath / FromQuery are new in Litestar 2.25')
def test_annotated_parameters(folder: Path) -> None:
    @get('/{n:int}', sync_to_thread=False)
    @ours.template('home/index.pt')
    def view(n: FromPath[int], b: FromQuery[str] = 'q') -> dict[str, Any]:
        return {'a': n, 'b': b}

    with TestClient(Litestar([view])) as client:
        assert client.get('/3?b=x').text == '<h1>Hello 3 x!</h1>'
        assert client.get('/3?b=x&n=1').status_code == 200
        assert client.get('/z').status_code == 404


def test_invalid_return_and_not_configured(folder: Path) -> None:
    @ours.template('home/index.pt')
    def view() -> Any:
        return 42

    with pytest.raises(chameleon_rs.web.TemplateError, match=r'Invalid return type .*litestar.Response'):
        view()
    ours.clear()
    with pytest.raises(chameleon_rs.web.TemplateError, match='global_init'):
        ours.render('home/index.pt')


def test_csrf_in_decorated_templates(folder: Path) -> None:
    with TestClient(decorator_app(csrf_config=CSRFConfig(secret='s' * 32))) as client:
        text = client.get('/req').text
    token = text.split('[')[1].split(']')[0]
    assert token
    assert f'value="{token}"' in text


def test_decorated_templates_use_the_apps_engine_callables(folder: Path) -> None:
    (folder / 'calls.pt').write_text('<p>${greet("x")}</p>')

    @get('/')
    @ours.template('calls.pt')
    async def index() -> dict[str, Any]:
        return {'a': 'model'}

    config = TemplateConfig(
        engine=ours.ChameleonEngine,
        directory=folder,
        engine_callback=lambda engine: engine.register_template_callable('greet', greet),
    )
    with TestClient(Litestar([index], template_config=config)) as client:
        # Bound to Litestar's request context (`request`, `csrf_input`), not the model: `greet`
        # reads `context['a']`.
        assert client.get('/').status_code == 500
    (folder / 'calls.pt').write_text('<p>${greet("x")}</p>')
    greet_request = lambda context, name: f'{name} {context["request"].url.path}'
    config = TemplateConfig(
        engine=ours.ChameleonEngine,
        directory=folder,
        engine_callback=lambda engine: engine.register_template_callable('greet', greet_request),
    )
    with TestClient(Litestar([index], template_config=config)) as client:
        assert client.get('/').text == '<p>x /</p>'


def where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return f'thread {threading.get_ident()}'
    return f'loop {threading.get_ident()}'


def test_where_handlers_render(folder: Path) -> None:
    (folder / 'where.pt').write_text('${where()}|${handler}')

    @get('/async')
    @ours.template('where.pt')
    async def on_loop() -> dict[str, Any]:
        return {'where': where, 'handler': where()}

    @get('/thread', sync_to_thread=True)
    @ours.template('where.pt')
    def in_thread() -> dict[str, Any]:
        return {'where': where, 'handler': where()}

    @get('/sync', sync_to_thread=False)
    @ours.template('where.pt')
    def on_loop_sync() -> dict[str, Any]:
        return {'where': where, 'handler': where()}

    with TestClient(Litestar([on_loop, in_thread, on_loop_sync])) as client:
        async_render, async_handler = client.get('/async').text.split('|')
        thread_render, thread_handler = client.get('/thread').text.split('|')
        sync_render, sync_handler = client.get('/sync').text.split('|')
    assert async_render == async_handler and async_render.startswith('loop ')
    assert thread_render == thread_handler and thread_render.startswith('thread ')
    assert sync_render == sync_handler == async_render


def test_async_handlers_do_not_block_the_loop(folder: Path) -> None:
    async def slow(value: str) -> str:
        await asyncio.sleep(0.2)
        return value

    @get('/{n:int}')
    @ours.template('home/index.pt')
    async def index(n: int) -> dict[str, Any]:
        return {'a': slow(str(n)), 'b': slow('b')}

    async def run() -> tuple[list[str], float]:
        # httpx's transport: Litestar's AsyncTestClient sends one request at a time.
        transport = httpx.ASGITransport(app=Litestar([index]))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            start = time.perf_counter()
            responses = await asyncio.gather(*(client.get(f'/{n}') for n in range(5)))
            return [r.text for r in responses], time.perf_counter() - start

    texts, elapsed = asyncio.run(run())
    assert texts == [f'<h1>Hello {n} b!</h1>' for n in range(5)]
    # Serially: 5 x 2 x 0.2 s. Concurrently: the five renders wait together (2 x 0.2 s).
    assert elapsed < 1.0


def test_signature_for_litestar(folder: Path) -> None:
    def view(n: int, b: str = 'q') -> dict[str, Any]:
        return {}

    decorated = ours.template('home/index.pt')(view)
    signature = inspect.signature(decorated)
    assert list(signature.parameters) == ['n', 'b', 'request']
    assert signature.parameters['request'].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters['request'].annotation is Request
    assert signature.return_annotation is Response
    assert decorated.__annotations__ == {'n': 'int', 'b': 'str', 'request': Request, 'return': Response}
    assert decorated.__wrapped__ is view  # ty: ignore[unresolved-attribute]
    # The handler's own `request` is kept, not added again; **kwargs stay last.

    def with_request(request: Request, **extra: Any) -> dict[str, Any]:
        return {}

    assert list(inspect.signature(ours.template('home/index.pt')(with_request)).parameters) == ['request', 'extra']

    def with_kwargs(n: int, **extra: Any) -> dict[str, Any]:
        return {}

    assert list(inspect.signature(ours.template('home/index.pt')(with_kwargs)).parameters) == ['n', 'request', 'extra']


def test_called_directly_without_a_request(folder: Path) -> None:
    @ours.template('home/index.pt')
    def view(n: int) -> dict[str, Any]:
        return {'a': n}

    resp = view(3)
    assert isinstance(resp, Response)
    assert resp.content == '<h1>Hello 3 -!</h1>'


def test_forward_references_resolve_when_the_route_registers(folder: Path) -> None:
    # Annotations naming a class defined after the handler (no `from __future__ import
    # annotations`): Litestar resolves them when the app is built, so @template must not
    # evaluate them.
    module = types.ModuleType('litestar_forward_refs')
    sys.modules[module.__name__] = module
    try:
        exec(  # noqa: S102 - a module whose source has no `from __future__ import annotations`
            'from typing import Any\n'
            'from litestar import get\n'
            'import chameleon_rs.litestar as ours\n'
            '@get("/{n:int}", sync_to_thread=False)\n'
            '@ours.template("home/index.pt")\n'
            'def view(n: int, later: Later | None = None) -> dict[str, Any]:\n'
            '    return {"a": n}\n'
            'class Later:\n'
            '    pass\n',
            module.__dict__,
        )
        with TestClient(Litestar([module.view])) as client:
            assert client.get('/5').text == '<h1>Hello 5 -!</h1>'
    finally:
        del sys.modules[module.__name__]


def test_openapi_parameters_are_the_handlers(folder: Path) -> None:
    @get('/plain/{n:int}', sync_to_thread=False)
    def plain(n: int, q: str = 'z', svc: str = 'x') -> dict[str, Any]:
        return {}

    @get('/html/{n:int}', sync_to_thread=False)
    @ours.template('home/index.pt')
    def html(n: int, q: str = 'z', svc: str = 'x') -> dict[str, Any]:
        return {}

    with TestClient(Litestar([plain, html])) as client:
        paths = client.get('/schema/openapi.json').json()['paths']
    assert paths['/html/{n}']['get']['parameters'] == paths['/plain/{n}']['get']['parameters']
    assert [p['name'] for p in paths['/html/{n}']['get']['parameters']] == ['n', 'q', 'svc']


def test_module_render_and_response(folder: Path) -> None:
    assert ours.render('home/index.pt', a=1) == '<h1>Hello 1 -!</h1>'
    assert asyncio.run(ours.render_async('home/index.pt', a=asyncio.sleep(0, 2))) == '<h1>Hello 2 -!</h1>'
    resp = ours.response('home/index.pt', 'text/plain', 201, a=3)
    assert (resp.content, resp.media_type, resp.status_code) == ('<h1>Hello 3 -!</h1>', 'text/plain', 201)
    resp = asyncio.run(ours.response_async('home/index.pt', a=4))
    # No status code: the route's (as `litestar.Response`).
    assert (resp.content, resp.media_type, resp.status_code) == ('<h1>Hello 4 -!</h1>', 'text/html', None)

    @post('/', sync_to_thread=False)
    def created() -> Response[str]:
        return ours.response('home/index.pt', a=5)

    @get('/', status_code=202, sync_to_thread=False)
    @ours.template('home/index.pt')
    def accepted() -> dict[str, Any]:
        return {'a': 6}

    with TestClient(Litestar([created, accepted])) as client:
        assert (client.post('/').status_code, client.get('/').status_code) == (201, 202)


def test_settings_slots(folder: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    other = tmp_path_factory.mktemp('other')
    assert ours.template_path == str(folder)
    ours.global_init(str(other))  # cache_init: ignored
    assert ours.template_path == str(folder)
    ours.configure(template_folder=str(other))
    slot, partials = chameleon_rs._settings.views['litestar'], chameleon_rs._settings.partials
    assert slot is not None and partials is not None
    assert slot.template_folder == partials.template_folder == str(other)
    assert chameleon_rs._settings.views['starlette'] is None
    ours.clear()
    assert ours.template_path is None
    chameleon_rs.configure(template_folder=str(folder))
    assert ours.template_path == str(folder)
    with pytest.raises(chameleon_rs.web.TemplateError, match='must be a folder'):
        ours.configure(template_folder=str(folder / 'nope'))


# --- The decorator order ---------------------------------------------------------------------


def test_misordered_decorators_fail_at_decoration(folder: Path) -> None:
    with pytest.raises(
        chameleon_rs.web.DecoratorOrderError, match=r'route decorator .* on .*index\(\) at .*test_litestar'
    ):

        @ours.template('home/index.pt')
        @get('/')
        async def index() -> dict[str, Any]:
            return {}


async def raw_view() -> dict[str, Any]:
    return {'a': 'raw'}


def misordered_app() -> tuple[Litestar, Any]:
    # A route given the function before @template wrapped it.
    route = get('/raw')(raw_view)
    wrapped = ours.template('home/index.pt')(raw_view)
    return Litestar([route]), wrapped


def startup_error(client: TestClient[Any]) -> BaseException:
    with pytest.raises(BaseException) as info, client:
        pass
    error = info.value
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error


def test_misordered_route_fails_at_startup(folder: Path) -> None:
    app, _ = misordered_app()
    ours.configure(app=app)
    ours.configure(app=app)  # watched once
    assert sum(isinstance(hook, ours._StartupCheck) for hook in app.on_startup) == 1
    assert isinstance(app.on_startup[0], ours._StartupCheck)
    error = startup_error(TestClient(app))
    assert isinstance(error, chameleon_rs.web.DecoratorOrderError)
    assert 'raw_view() at' in str(error) and '(route GET /raw)' in str(error)


def test_misordered_route_fails_at_the_first_request_without_lifespan(folder: Path) -> None:
    app, _ = misordered_app()
    ours.global_init(str(folder), app=app)
    client = TestClient(app)
    for _ in range(2):
        with pytest.raises(chameleon_rs.web.DecoratorOrderError):
            client.get('/raw')


def test_correct_order_passes_and_unhooks(folder: Path) -> None:
    app = decorator_app()
    ours.configure(app=app)
    guard = app.asgi_handler
    assert isinstance(guard, ours._FirstRequestCheck)
    client = TestClient(app)
    assert client.get('/sync/1').text == '<h1>Hello 1 q!</h1>'
    assert app.asgi_handler is guard.app
    with TestClient(app) as client:
        assert client.get('/ctrl/2').text == '<h1>Hello 2 ctrl!</h1>'


def test_escape_hatches(folder: Path) -> None:
    app, _ = misordered_app()
    ours.configure(app=app, check_order=False)
    assert not app.on_startup
    with TestClient(app) as client:
        assert client.get('/raw').json() == {'a': 'raw'}
    ours.check_views(app, ignore=[raw_view])
    with pytest.raises(chameleon_rs.web.DecoratorOrderError):
        ours.check_views(app)


def test_check_views_covers_routers_and_controllers(folder: Path) -> None:
    router = Router('/r', route_handlers=[get('/raw')(raw_view)])
    ours.template('home/index.pt')(raw_view)
    with pytest.raises(chameleon_rs.web.DecoratorOrderError, match=r'\(route GET /r/raw\)'):
        ours.check_views(Litestar([router, Pages]))
    ours.check_views(Litestar([Pages]))


def test_check_views_covers_asgi_handlers(folder: Path) -> None:
    async def raw(scope: Any, receive: Any, send: Any) -> None: ...

    ours.template('home/index.pt')(raw)
    with pytest.raises(chameleon_rs.web.DecoratorOrderError, match=r'\(route ASGI /raw\)'):
        ours.check_views(Litestar([asgi('/raw')(raw)]))


def test_app_must_be_an_application(folder: Path) -> None:
    with pytest.raises(TypeError, match='takes a Litestar application, not Router'):
        ours.configure(app=Router('/r', route_handlers=[]))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match='application or Router'):
        ours.check_views(object())


def test_exports(folder: Path) -> None:
    assert ours.DecoratorOrderError is chameleon_rs.web.DecoratorOrderError
    assert ours.NotFound is chameleon_rs.web.NotFound
    assert issubclass(ours.Template, LitestarTemplate)


# --- Typing (checked by ty, not run) --------------------------------------------------------


def _typing_checks() -> None:
    @ours.template('home/index.pt')
    def view(n: int) -> dict[str, Any]:
        return {'a': n}

    @ours.template
    async def aview(n: int) -> dict[str, Any]:
        return {'a': n}

    @ours.template('home/index.pt', 'text/plain', 201, concurrent=True)
    async def bview() -> Any:
        return {}

    assert_type(view(1), Response[Any])
    assert_type(aview(1), Coroutine[Any, Any, Response[Any]])
    assert_type(bview(), Coroutine[Any, Any, Response[Any]])
    assert_type(ours.response('x.pt', 'text/plain', 200, a=1), Response[str])
    engine = ours.ChameleonEngine('templates')
    assert_type(engine.get_template('x.pt'), ours.ChameleonTemplate)
    assert_type(engine.get_template('x.pt').render(a=1), str)
    assert_type(ours.Template('x.pt'), ours.Template)
    callback: Callable[[ours.ChameleonEngine], None] = lambda e: e.register_template_callable('g', greet)
    assert_type(
        TemplateConfig(engine=ours.ChameleonEngine, directory='t', engine_callback=callback),
        TemplateConfig[ours.ChameleonEngine],
    )
