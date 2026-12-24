"""`ChameleonEngine`, Litestar's template engine in `chameleon_rs.litestar`, and its `Template`
response.

The engine is compared with Litestar's own Jinja engine, on equivalent templates, where the
behaviour does not depend on the engine; its HTML with litestar-chameleon's on stock Chameleon."""

from __future__ import annotations

import asyncio
import mimetypes
import os
from pathlib import Path
from typing import Any, Optional

import pytest

pytest.importorskip('litestar')
pytest.importorskip('httpx')
pytest.importorskip('jinja2')

import chameleon_rs
import chameleon_rs._settings
import chameleon_rs.litestar as ours
import chameleon_rs.web
from fresh_python import run_python
from litestar import Litestar, MediaType, get, post
from litestar.background_tasks import BackgroundTask
from litestar.config.csrf import CSRFConfig
from litestar.datastructures import Cookie
from litestar.exceptions import ImproperlyConfiguredException, TemplateNotFoundException
from litestar.response import Template as LitestarTemplate
from litestar.template import TemplateConfig
from litestar.testing import TestClient

# Older Litestar 2.x: the Jinja engine in `contrib`.
try:
    from litestar.plugins.jinja import JinjaTemplateEngine
except ImportError:  # pragma: no cover - Litestar before 2.22
    from litestar.contrib.jinja import JinjaTemplateEngine


# Litestar 2.25 deprecates parameters declared without `FromPath` / `FromQuery`. Most tests keep
# the older style, which every Litestar 2.x accepts.
pytestmark = pytest.mark.filterwarnings('ignore::DeprecationWarning:litestar')


# The same pages for Jinja and for chameleon-rs: equal output for these contexts.
PAGES = {
    'page.html': (
        (
            '<h1>Hello {{ a }} {{ request.method }} <a href="{{ url_for(\'item\', n=3) }}">i</a>'
            ' [{{ csrf_token() }}] {{ csrf_input|safe }}</h1>'
        ),
        (
            '<h1>Hello ${a} ${request.method} <a href="${url_for(\'item\', n=3)}">i</a>'
            ' [${csrf_token()}] ${structure: csrf_input}</h1>'
        ),
    ),
    'greet.html': ('<p>{{ greet("bob") }}</p>', '<p>${greet("bob")}</p>'),
}


STRINGS = ('<b>{{ x }} {{ url_for("item", n=1) }}</b>', '<b>${x} ${url_for("item", n=1)}</b>')


TEMPLATES = {
    'home/index.pt': '<h1>Hello ${a} ${b|"-"}!</h1>',
    'shared/_p.pt': '<i>${v}</i>',
    'partial.pt': '<div>${render_partial("shared/_p.pt", v=a)}</div>',
    'plain.txt': 'text ${a}',
    'feed.xml': '<feed>${a}</feed>',
    'rich.pt': (
        '<html><body><ul><li tal:repeat="i items" class="${\'odd\' if repeat.i.odd else \'even\'}">${i}</li></ul>'
        "<p tal:condition=\"request.query_params.get('q')\">q=${request.query_params['q']}</p>"
        '<a href="${url_for(\'item\', n=7)}" title="${title}">seven</a>'
        '<div tal:replace="structure html"/><span tal:content="title" tal:attributes="data-x title"/>'
        '</body></html>'
    ),
}


@pytest.fixture
def folder(tmp_path: Path) -> Any:
    for name, body in TEMPLATES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    for name, (_, body) in PAGES.items():
        (tmp_path / name).write_text(body)
    ours.global_init(str(tmp_path), cache_init=False)
    yield tmp_path
    ours.clear()
    chameleon_rs._settings.clear()


@pytest.fixture
def jinja_folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp('jinja')
    for name, (body, _) in PAGES.items():
        (folder / name).write_text(body)
    return folder


def require_litestar_chameleon() -> Any:
    """litestar-chameleon. Skips the test where it is not installed, or fails it when
    `CHAMELEON_RS_REQUIRE_LITESTAR_CHAMELEON=1` (`make test` sets it)."""
    try:
        import litestar_chameleon
    except ImportError:
        if os.environ.get('CHAMELEON_RS_REQUIRE_LITESTAR_CHAMELEON') == '1':
            pytest.fail('litestar-chameleon is not installed in this environment: run `make dev`')
        pytest.skip('litestar-chameleon is not installed')
    return litestar_chameleon


def greet(context: Any, name: str) -> str:
    return f'hi {name} {context["a"]}'


@get('/items/{n:int}', name='item', sync_to_thread=False)
def item(n: int) -> str:
    return str(n)


# --- ChameleonEngine against Litestar's Jinja engine, and litestar-chameleon ----------------


def native_app(config: TemplateConfig[Any], template_str: str, ran: list[str], **options: Any) -> Litestar:
    @get('/')
    async def page(a: str = 'x<&>y') -> LitestarTemplate:
        return LitestarTemplate('page.html', context={'a': a})

    @get('/status')
    async def status() -> LitestarTemplate:
        return LitestarTemplate(
            'page.html', context={'a': 1}, status_code=201, headers={'x-test': 'yes'}, media_type='text/plain'
        )

    @get('/cookies')
    async def cookies() -> LitestarTemplate:
        return LitestarTemplate('page.html', context={'a': 2}, cookies=[Cookie(key='k', value='v')])

    @get('/background')
    async def background() -> LitestarTemplate:
        return LitestarTemplate('page.html', context={'a': 3}, background=BackgroundTask(ran.append, 'bg'))

    @get('/string')
    async def string() -> LitestarTemplate:
        return LitestarTemplate(template_str=template_str, context={'x': '<x>'})

    @get('/greet')
    async def greeting() -> LitestarTemplate:
        return LitestarTemplate('greet.html', context={'a': 5})

    @get('/missing')
    async def missing() -> LitestarTemplate:
        return LitestarTemplate('nope.html', context={})

    @post('/form')
    async def form() -> LitestarTemplate:
        return LitestarTemplate('page.html', context={'a': 'posted'})

    return Litestar(
        [page, status, cookies, background, string, greeting, missing, form, item],
        template_config=config,
        **options,
    )


def engines(folder: Path, jinja_folder: Path) -> list[tuple[TemplateConfig[Any], str]]:
    def callback(engine: Any) -> None:
        engine.register_template_callable('greet', greet)

    return [
        (TemplateConfig(engine=JinjaTemplateEngine, directory=jinja_folder, engine_callback=callback), STRINGS[0]),
        (TemplateConfig(engine=ours.ChameleonEngine, directory=folder, engine_callback=callback), STRINGS[1]),
    ]


def test_engine_matches_jinja(folder: Path, jinja_folder: Path) -> None:
    results = []
    for config, template_str in engines(folder, jinja_folder):
        ran: list[str] = []
        with TestClient(native_app(config, template_str, ran)) as client:
            out = []
            for method, url in [
                ('GET', '/'),
                ('GET', '/?a=hello'),
                ('GET', '/status'),
                ('GET', '/cookies'),
                ('GET', '/background'),
                ('GET', '/string'),
                ('GET', '/greet'),
                ('GET', '/missing'),
                ('POST', '/form'),
            ]:
                r = client.request(method, url)
                out.append((url, r.status_code, dict(r.headers), r.text))
            results.append((out, ran))
    assert results[0] == results[1]
    out, ran = results[1]
    assert ran == ['bg']
    assert out[0][1:] == (
        200,
        {'content-type': 'text/html; charset=utf-8', 'content-length': '114'},
        (
            '<h1>Hello x&lt;&amp;&gt;y GET <a href="/items/3">i</a> [] '
            '<input type="hidden" name="_csrf_token" value="" /></h1>'
        ),
    )
    assert out[5][3] == '<b>&lt;x&gt; /items/1</b>'
    assert out[6][3] == '<p>hi bob 5</p>'
    assert out[7][1] == 500


def test_csrf_token_and_input(folder: Path, jinja_folder: Path) -> None:
    for config, template_str in engines(folder, jinja_folder):
        app = native_app(config, template_str, [], csrf_config=CSRFConfig(secret='s' * 32))
        with TestClient(app) as client:
            text = client.get('/').text
            token = text.split('[')[1].split(']')[0]
            assert token
            assert f'name="_csrf_token" value="{token}"' in text


def test_engine_html_matches_litestar_chameleon_on_stock_chameleon(folder: Path) -> None:
    litestar_chameleon = require_litestar_chameleon()
    import chameleon

    assert not getattr(chameleon, '__name__', '').startswith('chameleon_rs')

    @get('/')
    async def rich(q: str = '') -> ours.Template:
        return ours.Template(
            'rich.pt', context={'items': ['a', 'b<', 'c'], 'title': 'T "q" <&>', 'html': '<em>raw</em>'}
        )

    bodies = []
    for engine in (litestar_chameleon.ChameleonTemplateEngine, ours.ChameleonEngine):
        app = Litestar([rich, item], template_config=TemplateConfig(engine=engine, directory=folder))
        with TestClient(app) as client:
            bodies.append([(r.headers['content-type'], r.text) for r in (client.get('/'), client.get('/?q=yes'))])
    assert bodies[0] == bodies[1]
    assert 'q=yes' in bodies[1][1][1]


def test_litestar_chameleon_runs_on_chameleon_rs_through_compat(folder: Path) -> None:
    require_litestar_chameleon()
    result = run_python(f"""
        import sys
        import chameleon_rs, chameleon_rs.compat
        chameleon_rs.compat.install()
        from pathlib import Path
        from litestar import Litestar, get
        from litestar.response import Template
        from litestar.template import TemplateConfig
        from litestar.testing import TestClient
        from litestar_chameleon import ChameleonTemplateEngine
        import chameleon

        @get('/')
        async def index() -> Template:
            return Template('partial.pt', context={{'a': 'hi <b>'}}, media_type='text/html')

        app = Litestar([index], template_config=TemplateConfig(engine=ChameleonTemplateEngine, directory=Path({str(folder)!r})))
        with TestClient(app) as client:
            r = client.get('/')
        print(r.status_code, r.headers['content-type'], r.text)
        print(chameleon is chameleon_rs, type(app.template_engine.engine).__module__)
    """)
    assert result.stdout == (
        '200 text/html; charset=utf-8 <div><i>hi &lt;b&gt;</i></div>\nTrue chameleon_rs.zpt.loader\n'
    ), result.stderr


# --- The engine's API -----------------------------------------------------------------------


@pytest.mark.parametrize(
    'name',
    [
        '../secret/s.pt',
        'home/../../secret/s.pt',
        ' ../secret/s.pt',
        'SECRET_ABSOLUTE',
        '/etc/hosts',
        '..\\secret\\s.pt',
        'home\\index.pt',
        'C:/secret/s.pt',
        'chameleon_rs:zpt/loader.py',
        '',
        'nope.pt',
    ],
)
def test_engine_refuses_names_outside_the_folder(folder: Path, name: str) -> None:
    secret = folder.parent / 'secret'
    secret.mkdir(exist_ok=True)
    (secret / 's.pt').write_text('<p>secret ${1 + 1}</p>')
    if name == 'SECRET_ABSOLUTE':
        name = str(secret / 's.pt')
    with pytest.raises(TemplateNotFoundException) as info:
        ours.ChameleonEngine(folder).get_template(name)
    assert info.value.detail == f'Template {name} not found.'


def test_jinja_engine_refuses_parent_names_too(jinja_folder: Path) -> None:
    with pytest.raises(TemplateNotFoundException) as info:
        JinjaTemplateEngine(jinja_folder).get_template('../x.html')
    assert info.value.detail == 'Template ../x.html not found.'


def test_names_inside_the_folder_still_load(folder: Path) -> None:
    engine = ours.ChameleonEngine(folder)
    for name in ('home/index.pt', './home/index.pt', 'home/./index.pt'):
        assert engine.get_template(name).render(a=1) == '<h1>Hello 1 -!</h1>'


@pytest.mark.parametrize('name', [' home/index.pt', 'home/index.pt ', '\thome/index.pt'])
def test_names_with_surrounding_whitespace_are_not_found_as_in_jinja(
    folder: Path, jinja_folder: Path, name: str
) -> None:
    # Chameleon's loader strips names; Jinja looks for that exact file, as the engine does.
    (jinja_folder / 'home').mkdir(exist_ok=True)
    (jinja_folder / 'home' / 'index.pt').write_text('<h1>{{ a }}</h1>')
    assert JinjaTemplateEngine(jinja_folder).get_template('home/index.pt')
    for engine in (JinjaTemplateEngine(jinja_folder), ours.ChameleonEngine(folder)):
        with pytest.raises(TemplateNotFoundException):
            engine.get_template(name)


def test_the_loaders_own_lookup_decides(folder: Path) -> None:
    # A loader with a default extension: `home/index` is `home/index.pt`.
    engine = ours.ChameleonEngine(engine_instance=chameleon_rs.PageTemplateLoader(str(folder), default_extension='.pt'))
    assert engine.get_template('home/index').render(a=1) == '<h1>Hello 1 -!</h1>'
    with pytest.raises(TemplateNotFoundException) as info:
        engine.get_template('home/nope')
    assert info.value.detail == 'Template home/nope not found.'
    # Only the lookup's "not found" becomes TemplateNotFoundException: a template that fails to
    # compile raises its own error.
    (folder / 'broken.pt').write_text('<p tal:content="1 +">x</p>')
    with pytest.raises(Exception) as broken:
        ours.ChameleonEngine(folder).get_template('broken.pt').render()
    assert not isinstance(broken.value, TemplateNotFoundException)
    assert 'Template not found' not in str(broken.value)


SPELLINGS = ['home/index.pt', './home/index.pt', 'home//index.pt', './/home/./index.pt', 'home/./././index.pt']


def test_every_spelling_of_a_name_is_one_template(folder: Path) -> None:
    # Security: a copy compiled and cached per spelling would be memory without bound.
    engine = ours.ChameleonEngine(folder)
    pages = {id(engine.get_template(name).template) for name in SPELLINGS}
    assert len(pages) == 1
    assert len(engine.loader.registry) == 1


def test_case_spellings_and_folders(folder: Path) -> None:
    engine = ours.ChameleonEngine(folder)
    for name in ['home', 'home/', '.']:
        with pytest.raises(TemplateNotFoundException):
            engine.get_template(name)
    probe = folder / 'CaseProbe'
    probe.write_text('')
    insensitive = (folder / 'caseprobe').exists()
    probe.unlink()
    if insensitive:
        for name in ['home/index.pt', 'HOME/index.pt', 'home/INDEX.PT']:
            engine.get_template(name)
        assert len(engine.loader.registry) == 1


def test_engine_construction(folder: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    other = tmp_path_factory.mktemp('other')
    (other / 'only.pt').write_text('<p>other ${a}</p>')
    # Several folders, searched in order; str or Path.
    engine = ours.ChameleonEngine([str(other), folder])
    assert engine.get_template('only.pt').render(a=1) == '<p>other 1</p>'
    assert engine.get_template('home/index.pt').render(a=2) == '<h1>Hello 2 -!</h1>'
    # A loader of one's own.
    loader = chameleon_rs.PageTemplateLoader(str(folder))
    assert ours.ChameleonEngine.from_loader(loader).loader is loader
    assert ours.ChameleonEngine(engine_instance=loader).loader is loader
    with pytest.raises(ImproperlyConfiguredException):
        ours.ChameleonEngine(folder, loader)
    # Loader options.
    engine = ours.ChameleonEngine(folder, auto_reload=True, restricted_namespace=False, strict_names=False)
    assert engine.loader.kwargs == {'auto_reload': True, 'restricted_namespace': False}
    with pytest.raises(TypeError, match='loader options'):
        ours.ChameleonEngine(auto_reload=True)
    # Neither: the configuration, read at each render.
    engine = ours.ChameleonEngine()
    assert engine.get_template('home/index.pt').render(a=3) == '<h1>Hello 3 -!</h1>'
    chameleon_rs.configure(template_folder=str(other))
    assert engine.get_template('only.pt').render(a=4) == '<p>other 4</p>'
    ours.clear()
    with pytest.raises(chameleon_rs.web.TemplateError, match='needs chameleon_rs.configure'):
        engine.get_template('only.pt')
    # As Litestar builds it, and as an instance.
    assert isinstance(
        TemplateConfig(engine=ours.ChameleonEngine, directory=folder).engine_instance, ours.ChameleonEngine
    )
    instance = ours.ChameleonEngine(folder)
    assert TemplateConfig(engine=instance).engine_instance is instance


def test_template_callables(folder: Path) -> None:
    engine = ours.ChameleonEngine(folder)
    assert set(engine.template_callables) == {'url_for', 'csrf_token', 'url_for_static_asset'}
    (folder / 'calls.pt').write_text('<p>${greet("ann")} ${url_for("x")}</p>')
    template = engine.get_template('calls.pt')
    engine.register_template_callable('greet', greet)
    # A template already handed out keeps the callables it had; a new one has the new callable.
    assert 'greet' not in template.template_callables
    # The context's own keys win over the callables (Jinja's globals are below its context).
    page = engine.get_template('calls.pt')
    assert page.render(a=1, url_for=lambda name: f'mine:{name}') == '<p>hi ann 1 mine:x</p>'
    with pytest.raises(TypeError, match='keyword'):
        page.render({'a': 1})


def test_a_render_leaves_no_reference_cycle_holding_its_context(folder: Path) -> None:
    # Callables bound to the variables dict that holds them would keep the context (the model, the
    # request) alive until the next garbage collection.
    import gc
    import weakref

    class Model:
        pass

    (folder / 'plain.pt').write_text('<p>${model.__class__.__name__}</p>')
    page = ours.ChameleonEngine(folder).get_template('plain.pt')
    model = Model()
    ref = weakref.ref(model)
    gc.disable()
    try:
        assert page.render(model=model) == '<p>Model</p>'
        del model
        assert ref() is None
    finally:
        gc.enable()


def test_render_async_awaits_values(folder: Path) -> None:
    page = ours.ChameleonEngine(folder).get_template('home/index.pt')

    async def later() -> str:
        await asyncio.sleep(0.01)
        return 'later'

    assert asyncio.run(page.render_async(a=later())) == '<h1>Hello later -!</h1>'


def test_render_string_caches_and_uses_loader_options(folder: Path) -> None:
    engine = ours.ChameleonEngine(folder, restricted_namespace=False)
    assert engine.render_string('<p x-on:click="go" @click="go">${a}</p>', {'a': 1}) == (
        '<p x-on:click="go" @click="go">1</p>'
    )
    engine.render_string('<i>${a}</i>', {'a': 1})
    first = engine._strings[engine.loader, '<i>${a}</i>']
    engine.render_string('<i>${a}</i>', {'a': 2})
    assert engine._strings[engine.loader, '<i>${a}</i>'] is first
    for n in range(200):
        engine.render_string(f'<i>{n}</i>', {})
    assert len(engine._strings) == 128


def test_render_string_compiles_with_the_loaders_options(folder: Path) -> None:
    # Every template option of the loader (here `translate`), as `get_template`'s templates.
    (folder / 'tr.pt').write_text('<p i18n:translate="">hello</p>')
    loader = chameleon_rs.PageTemplateLoader(str(folder), translate=lambda msgid, **kw: 'BONJOUR')
    engine = ours.ChameleonEngine.from_loader(loader)
    assert engine.get_template('tr.pt').render() == '<p>BONJOUR</p>'
    assert engine.render_string('<p i18n:translate="">hello</p>', {}) == '<p>BONJOUR</p>'


def test_render_string_cache_follows_the_configuration(folder: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    engine = ours.ChameleonEngine()
    assert engine.render_string('<p>${a}</p>', {'a': 1}) == '<p>1</p>'
    first = engine._strings[engine.loader, '<p>${a}</p>']
    # A later configure() makes a new loader: the string is compiled again, with its options.
    chameleon_rs.configure(template_folder=str(tmp_path_factory.mktemp('other')), restricted_namespace=False)
    assert engine.render_string('<p>${a}</p>', {'a': 2}) == '<p>2</p>'
    second = engine._strings[engine.loader, '<p>${a}</p>']
    assert second is not first
    assert len(engine._strings) == 2


def test_render_string_is_thread_safe(folder: Path) -> None:
    import concurrent.futures

    engine = ours.ChameleonEngine(folder)

    def work(offset: int) -> list[str]:
        return [engine.render_string(f'<i>${{a}} {n % 150}</i>', {'a': offset}) for n in range(300)]

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results = list(pool.map(work, range(8)))
    assert results[3][7] == '<i>3 7</i>'
    assert len(engine._strings) == 128


def test_a_string_compiled_by_two_threads_at_once_is_kept_once(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two threads that miss the same string both compile it. The second to finish must use the
    # first one's template, not evict another to store its own: that shrinks a full cache.
    engine = ours.ChameleonEngine(folder)
    for n in range(128):
        engine.render_string(f'<i>{n}</i>', {})
    compile_template = ours.PageTemplate

    def other_thread_finishes_first(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(ours, 'PageTemplate', compile_template)
        engine.render_string('<i>new</i>', {})
        return compile_template(*args, **kwargs)

    monkeypatch.setattr(ours, 'PageTemplate', other_thread_finishes_first)
    assert engine.render_string('<i>new</i>', {}) == '<i>new</i>'
    kept = [string for _, string in engine._strings]
    assert len(kept) == 128
    assert kept[0] == '<i>1</i>'
    assert kept[-1] == '<i>new</i>'


def test_partials_render_inside_engine_templates(folder: Path) -> None:
    chameleon_rs._settings.clear()
    assert ours.ChameleonEngine(folder).get_template('partial.pt').render(a='p') == '<div><i>p</i></div>'


# --- The media type: Template serves .pt as text/html ---------------------------------------


@pytest.mark.parametrize('system_type', [None, 'application/vnd.snesdev-page-table'])
def test_template_media_type(folder: Path, monkeypatch: pytest.MonkeyPatch, system_type: Optional[str]) -> None:
    # Debian's and Ubuntu's MIME table knows `.pt` as a Super Nintendo file, which a browser
    # downloads instead of showing.
    mimetypes.init()
    if system_type:
        monkeypatch.setitem(mimetypes.types_map, '.pt', system_type)
    else:
        monkeypatch.delitem(mimetypes.types_map, '.pt', raising=False)

    @get('/ours')
    async def ours_pt() -> ours.Template:
        return ours.Template('home/index.pt', context={'a': 1})

    @get('/stock')
    async def stock_pt() -> LitestarTemplate:
        return LitestarTemplate('home/index.pt', context={'a': 1})

    @get('/text')
    async def text() -> ours.Template:
        return ours.Template('plain.txt', context={'a': 1})

    @get('/xml')
    async def xml() -> ours.Template:
        return ours.Template('feed.xml', context={'a': 1})

    @get('/explicit')
    async def explicit() -> ours.Template:
        return ours.Template('home/index.pt', context={'a': 1}, media_type=MediaType.TEXT)

    @get('/route', media_type='application/xhtml+xml')
    async def route() -> ours.Template:
        return ours.Template('home/index.pt', context={'a': 1})

    @get('/string')
    async def string() -> ours.Template:
        return ours.Template(template_str='<p>${a}</p>', context={'a': 1})

    app = Litestar(
        [ours_pt, stock_pt, text, xml, explicit, route, string],
        template_config=TemplateConfig(engine=ours.ChameleonEngine, directory=folder),
    )
    with TestClient(app) as client:
        types_ = {url: client.get(url).headers['content-type'] for url in ('/ours', '/stock', '/text', '/xml')}
        types_ |= {url: client.get(url).headers['content-type'] for url in ('/explicit', '/route', '/string')}
        assert client.get('/ours').text == '<h1>Hello 1 -!</h1>'
    xml_type = mimetypes.guess_type('feed.xml')[0] or ''  # `text/xml` where the system has no table
    assert types_ == {
        '/ours': 'text/html; charset=utf-8',
        '/stock': system_type or 'text/plain; charset=utf-8',  # Litestar's guess: the reason for ours.Template
        '/text': 'text/plain; charset=utf-8',
        '/xml': xml_type if xml_type.startswith('application/') else f'{xml_type}; charset=utf-8',
        '/explicit': 'text/plain; charset=utf-8',
        '/route': 'application/xhtml+xml',
        '/string': 'text/html; charset=utf-8',
    }


def test_the_media_type_of_a_name(monkeypatch: pytest.MonkeyPatch) -> None:
    mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, '.pt', 'application/vnd.snesdev-page-table')
    xml = mimetypes.guess_type('feed.xml')[0]
    names = ('a.pt', 'a/b.PT', 'a.cpt', 'a.zpt', 'a', 'a.v2.pt', 'a.html', 'a.txt', 'feed.xml.pt', 'a.pt.xml')
    html = 'text/html'
    assert [ours.page_type(name) for name in names] == [html] * 7 + ['text/plain', xml, xml]
