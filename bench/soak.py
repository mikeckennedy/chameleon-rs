"""
The release's endurance test: every kind of work at once in one process, each result checked,
memory watched. Minutes of it look for races (on a free-threaded Python, or under
ThreadSanitizer), hours for leaks.

    venv/bin/python bench/soak.py --minutes 1                # a try
    python bench/soak.py --minutes 480 --web --out soak-314t # overnight, on the wheel in that venv

Threads render pages through a shared loader (macros, slots, partials from the configured folder and
from beside the page, translations), `extend-macro`, text templates and code blocks, compile
templates never seen before, convert Markdown past the cache's size, and raise errors through macros,
partials and `tal:on-error`. One thread calls `configure()` and replaces the files the others use, and
checks that the next render shows it; now and then it calls `clear()` first, and another thread's
render that overlaps that may say that nothing is configured, but nothing else. Two run event loops
with async renders: awaited data, `@concurrent` helpers that work and that fail, `offload=True`, and
renders cancelled partway. With `--web`, two more serve overlapping requests for pages and error
pages from the same Flask, Starlette and Litestar apps, called in this process. Every render has data of its own, and the whole of what it
returns is compared.

It fails on a wrong result, any exception (a Rust panic, and those in background tasks, included), a
kind of work that never ran, a thread that dies or makes no progress for `--stall` seconds (every
thread's traceback is printed, also when a native hang holds the GIL), memory that keeps growing, and
over an hour or more, work that slows down. `--out DIR` gets `status.txt` (rewritten each interval),
`timeline.csv` and `summary.json`; a run that ends without the last one failed.
Not exercised: servers (`load.py`), and `compat`, which gives the same classes other names.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import ctypes
import faulthandler
import gc
import json
import os
import random
import re
import shutil
import statistics
import sys
import tempfile
import threading
import time
import traceback
import warnings
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

import chameleon_rs

# Files that get replaced carry their version (`Lv7;`, `Cv7;`), and the configured folder its name (`Fa;`).
LAYOUT = """<html metal:define-macro="page"><head><title metal:define-slot="title">none</title></head>
<body>Lv0;<div metal:define-slot="content">nothing</div><p tal:repeat="n nav" class="${n}">${n.upper()} ${who}</p>Lv0;</body></html>"""
CARD = """<a tal:define="url card['url']" href=${url} title="${card['title']}">Cv0;F?;${site} ${card['title']}</a><span tal:replace="structure card['html']"/>"""
NEAR = """<small tal:define="mine who">${mine}</small>"""
PAGE = """<div metal:use-macro="load: layout.pt"><title metal:fill-slot="title">${title}</title>
<div metal:fill-slot="content"><div tal:repeat="card cards" class="${'odd' if repeat.card.odd else 'even'}"
 tal:attributes="data-id card['id']; hidden repeat.card.index == 1">${render_partial('shared/card.pt', card=card)}</div>
<b tal:condition="len(cards) &gt; 2" tal:define="same min(c['id'] for c in cards)">${same}</b>${render_partial('near.pt', who=who)}
<i i18n:translate="">Hello <u i18n:name="who">${title}</u></i></div></div>"""
MACROS = """<x><m metal:define-macro="base"><a metal:define-slot="one">1</a>${who}</m>
<m metal:define-macro="more" metal:extend-macro="template.macros['base']"><a metal:fill-slot="one">${who}!</a></m></x>"""
USE = """<z metal:use-macro="library.macros['more']"/>"""
FAILING = """<div metal:use-macro="load: layout.pt"><div metal:fill-slot="content">${render_partial('fails.pt', who=who)}</div></div>"""
FAILS = """<p tal:define="mine who" tal:repeat="x [1, 0]">${mine // x}</p>"""
HANDLED = """<ul><li tal:repeat="x items"><b tal:on-error="string:bad ${who} ${type(error.value).__name__}">${who // x}</b></li></ul>"""
ASYNC = """<div metal:use-macro="load: layout.pt"><div metal:fill-slot="content"><h1>${name}</h1><ul><li tal:repeat="x items">${x}</li></ul>
<p>${slow(who)}</p><p>${slow(who + 1)}</p><b tal:on-error="string:handled ${who}">${broken(who)}</b>${render_partial('shared/card.pt', card=card)}</div></div>"""
ASYNC_FAILS = """<p tal:define="mine who">${slow(mine)}${broken(mine)}</p>"""
TEXT = 'Dear ${who}, <b> & ${who}'
BLOCK = """<?python
seen = [who]
def twice(n):
    return n * 2
def first():
    return seen[0]
class Item:
    size = who
?><p tal:repeat="i range(3)">${twice(i)}-${Item.size}-${first()}</p>"""
WEB = """<main><h1>${title}</h1>${render_partial('shared/card.pt', card=card)}<p tal:repeat="n nav">${n} ${who}</p></main>"""
GONE = """<p>no ${who}</p>"""
SITE = {'layout': LAYOUT, 'page': PAGE, 'near': NEAR, 'macros': MACROS, 'use': USE, 'failing': FAILING, 'fails': FAILS}
SITE |= {'handled': HANDLED, 'async': ASYNC, 'async_fails': ASYNC_FAILS, 'block': BLOCK}
CLEARED = 'renders that a clear() left unconfigured'
CHANGES = 'changes'  # the thread that configures and clears
RAISED = 'soak.error'  # where a request's scope has the error its view raised
SMALL_CACHE = 64  # of Markdown conversions, so that it fills up and evicts between two clears
UNCONFIGURED = re.compile(
    r'^Template not found: shared/card\.pt\.|^You must call (register_extensions|global_init)\(\) before'
)
SAMPLE = 1234567  # the id of the renders the others are compared with


def card(n: int) -> dict[str, Any]:
    return {'id': n, 'url': f'/x y/{n}?a=1&b="2"', 'title': f'Card <{n}> & "more"', 'html': f'<em>{n}</em>'}


def shown_card(n: int, versions: str = '') -> str:
    """What the card partial renders, with what is left of its version and folder."""
    return (
        f'<a href="/x y/{n}?a=1&amp;b=&quot;2&quot;" title="Card &lt;{n}&gt; &amp; &quot;more&quot;">'
        f'{versions}S Card &lt;{n}&gt; &amp; "more"</a><em>{n}</em>'
    )


def model(who: int) -> dict[str, Any]:
    return {'title': f'T & <{who}>', 'cards': [card(who)] * 3, 'nav': ['home', 'about'], 'who': who}


def translate(
    msgid: Any,
    domain: Any = None,
    mapping: Any = None,
    context: Any = None,
    target_language: Any = None,
    default: Any = None,
) -> Any:
    if not isinstance(msgid, str):
        return msgid  # an attribute's True or False comes here too
    text = str(msgid if default is None else default)
    for name, value in (mapping or {}).items():
        text = text.replace(f'${{{name}}}', value)
    return f'[{target_language}] {text}'


class Wrong(Exception):
    """A result that isn't the one expected."""


def expect(got: object, wanted: object, what: str) -> None:
    if got != wanted:
        raise Wrong(f'{what}: got {got!r:.1500}, wanted {wanted!r:.1500}')


def put(path: Path, text: str) -> None:
    new = path.with_suffix('.tmp')
    new.write_text(text)
    new.replace(path)


class Soak:
    def __init__(self, base: Path) -> None:
        self.site, self.folders = base / 'site', [base / 'a', base / 'b']
        self.done: Counter[str] = Counter()  # each key has one writer thread
        self.failures: list[str] = []
        self.stop = threading.Event()
        self.beats: dict[str, float] = {}
        self.clears = 0  # odd while nothing is configured
        for folder in [self.site, *(f / 'shared' for f in self.folders)]:
            folder.mkdir(parents=True)
        for name, text in SITE.items():
            put(self.site / f'{name}.pt', text)
        put(self.site / 'text.txt', TEXT)
        for folder in self.folders:
            self.put_card(folder, 0)
            put(folder / 'web.pt', WEB)
            put(folder / 'gone.pt', GONE)
        self.configure(0, SMALL_CACHE)
        self.loader = chameleon_rs.PageTemplateLoader(str(self.site), auto_reload=True, translate=translate)
        self.text = chameleon_rs.PageTextTemplateFile(str(self.site / 'text.txt'))
        self.markdown = chameleon_rs.PageTemplate('<div>${markdown: text}</div>')
        self.wanted: dict[str, str] = {}
        layout = '<html><head><title>{}</title></head>\n<body>L<div>{}</div>'
        nav = f'<p class="home">HOME {SAMPLE}</p>\n       <p class="about">ABOUT {SAMPLE}</p>L</body></html>'
        shown = shown_card(SAMPLE, 'CF')
        # As stock Chameleon renders them. Written out here, not rendered: a render that is wrong every time must fail too.
        title = f'T &amp; &lt;{SAMPLE}&gt;'
        self.wanted['page'] = (
            layout.format(
                title,
                f'<div class="even" data-id="{SAMPLE}" hidden="False">{shown}</div>\n<div class="odd" data-id="{SAMPLE}" hidden="True">{shown}</div>\n'
                f'<div class="even" data-id="{SAMPLE}" hidden="False">{shown}</div>\n<b>{SAMPLE}</b><small>{SAMPLE}</small>\n'
                f'<i>[l{SAMPLE}] Hello <u>{title}</u></i>',
            )
            + nav
        )
        self.wanted['async'] = (
            layout.format(
                'none',
                f'<h1>&lt;{SAMPLE}&gt;</h1><ul><li>{SAMPLE}</li>\n       <li>1</li></ul>\n<p>slow {SAMPLE}</p><p>slow {SAMPLE + 1}</p>'
                f'<b>handled {SAMPLE}</b>{shown}',
            )
            + nav
        )

    def put_card(self, folder: Path, version: int) -> None:
        put(folder / 'shared' / 'card.pt', CARD.replace('Cv0;F?;', f'Cv{version};F{folder.name};'))

    def configure(self, n: int, markdown_cache: Optional[int] = None) -> None:
        chameleon_rs.configure(
            template_folder=str(self.folders[n % 2]),
            auto_reload=n % 5 < 3,
            builtins={'site': 'S'},
            markdown=True,
            strict_tags=bool(n % 3),
            markdown_cache=markdown_cache,
        )

    def clear(self, n: int) -> None:
        self.clears += 1
        chameleon_rs.clear()
        time.sleep(0.002)
        self.configure(n, SMALL_CACHE)
        self.clears += 1

    def unconfigured(self, error: BaseException, clears: int) -> bool:
        """Whether `error` only says that nothing is configured, and another thread's `clear()` can
        be why: `clears` is the count when the work began."""
        if threading.current_thread().name == CHANGES:
            return False
        return bool(clears % 2 or clears != self.clears) and bool(UNCONFIGURED.search(str(error)))

    def compare(self, name: str, html: str, who: int) -> None:
        if len(set(re.findall(r'Lv(\d+);', html))) != 1:
            raise Wrong(f'{name} {who}: not one version of the layout: {html}')
        # In one pass: an id can contain SAMPLE itself.
        ids = {str(SAMPLE): str(who), str(SAMPLE + 1): str(who + 1)}
        wanted = re.sub('|'.join(ids), lambda found: ids[found[0]], self.wanted[name])
        expect(re.sub(r'([LC])v\d+;|(F)[ab];', r'\1\2', html), wanted, name)

    def compare_error(self, error: BaseException, who: int, *parts: str) -> None:
        text = str(error)
        strangers = set(re.findall(r'(?<![\w.])\d{7,}(?![\w.])', text)) - {str(who)}
        if strangers or not all(part in text for part in parts):
            raise Wrong(f'the report of an error with {who}, {parts}: {text}') from None

    # --- The work: each returns after one checked unit -----------------------------------------

    def page(self, who: int, rng: random.Random) -> None:
        self.compare('page', self.loader['page.pt'](target_language=f'l{who}', **model(who)), who)

    def partial(self, who: int, rng: random.Random) -> None:
        html = chameleon_rs.render_partial('shared/card.pt', card=card(who)).html_text
        expect(re.sub(r'Cv\d+;F[ab];', '', html), shown_card(who), 'partial')

    def extended_macro(self, who: int, rng: random.Random) -> None:
        html = self.loader['use.pt'](library=self.loader['macros.pt'], who=who)
        expect(html, f'<m><a>{who}!</a>{who}</m>', 'extended macro')

    def text_template(self, who: int, rng: random.Random) -> None:
        template = self.text if who % 5 else chameleon_rs.PageTextTemplateFile(str(self.site / 'text.txt'))
        html = template(who=who)
        expect(html.decode() if isinstance(html, bytes) else html, f'Dear {who}, <b> & {who}', 'text template')

    def new_template(self, who: int, rng: random.Random) -> None:
        source = (
            f'<p id="{who}" tal:define="a {who}; f lambda v: v + a" tal:repeat="i items">${{f(i)}}:${{"{who}"}}</p>'
        )
        expect(
            chameleon_rs.PageTemplate(source)(items=[1, 2]),
            f'<p id="{who}">{who + 1}:{who}</p>\n<p id="{who}">{who + 2}:{who}</p>',
            'new template',
        )

    def broken_template(self, who: int, rng: random.Random) -> None:
        try:
            chameleon_rs.PageTemplate(f'<p>\n${{{who} +}}</p>')
        except chameleon_rs.TemplateError as e:
            expect(e.location[0], 2, 'line of a compile error')
            self.compare_error(e, who, f'{who} +')
        else:
            raise Wrong('a broken template compiled')

    def convert(self, who: int, rng: random.Random) -> None:
        # Mostly a few texts, so the cache is hit, and sometimes one never seen.
        i = who if who % 4 == 0 else who % 40
        html = self.markdown(text=f'# Title {i}\n\n- *a{i}*\n- <b>\n\n[x](javascript:{i})')
        expect(
            html.replace('\n', ''),
            f'<div><h1>Title {i}</h1><ul><li><em>a{i}</em></li><li>&lt;b&gt;</li></ul><p><a href="">x</a></p></div>',
            'markdown',
        )

    def error(self, who: int, rng: random.Random) -> None:
        try:
            self.loader['failing.pt'](who=who, nav=[])
        except ZeroDivisionError as e:
            self.compare_error(e, who, 'mine // x', 'fails.pt', str(who))
        else:
            raise Wrong('an error went missing')

    def handled_error(self, who: int, rng: random.Random) -> None:
        wanted = (
            f'<ul><li><b>{who}</b></li>\n<li><b>bad {who} ZeroDivisionError</b></li>\n<li><b>{who // 2}</b></li></ul>'
        )
        expect(self.loader['handled.pt'](items=[1, 0, 2], who=who), wanted, 'on-error')

    def code_block(self, who: int, rng: random.Random) -> None:
        wanted = '\n'.join(f'<p>{n}-{who}-{who}</p>' for n in (0, 2, 4))
        expect(self.loader['block.pt'](who=who), wanted, 'code block')

    # --- The threads ---------------------------------------------------------------------------

    def run(self, name: str, work: Callable[[], None]) -> None:
        self.beats[name] = time.monotonic()
        while not self.stop.is_set():
            clears = self.clears
            try:
                work()
            except BaseException as e:  # noqa: BLE001 - whatever it is, it's the finding (a panic is a BaseException)
                if self.unconfigured(e, clears):
                    self.done[f'{name} {CLEARED}'] += 1
                else:
                    self.fail(name, e)
            self.beats[name] = time.monotonic()
        del self.beats[name]

    def fail(self, name: str, error: Optional[BaseException], message: str = '') -> None:
        text = f'{name}: {message}' + (''.join(traceback.format_exception(error))[-3000:] if error else '')
        self.failures.append(text)
        print(text, file=sys.stderr, flush=True)
        if len(self.failures) >= 20:
            self.stop.set()

    def mixed(self, index: int) -> Callable[[], None]:
        rng = random.Random(index)
        jobs = [
            self.page,
            self.partial,
            self.extended_macro,
            self.text_template,
            self.new_template,
            self.broken_template,
            self.convert,
            self.error,
            self.handled_error,
            self.code_block,
        ]

        def work() -> None:
            job = rng.choice(jobs)
            job(rng.randrange(10**7, 10**12), rng)
            self.done[f'{index} {job.__name__}'] += 1

        return work

    def changes(self) -> Callable[[], None]:
        n = 0

        def work() -> None:
            nonlocal n
            n += 1
            folder = self.folders[n % 2]
            self.put_card(folder, n)
            put(self.site / 'layout.pt', LAYOUT.replace('Lv0;', f'Lv{n};'))
            if n % 20 == 0:
                self.clear(n)
            else:
                self.configure(n)
            partial = chameleon_rs.render_partial('shared/card.pt', card=card(1)).html_text
            page = self.loader['page.pt'](**model(1))
            for html, what in (partial, 'partial'), (page, 'page'):
                if f'Cv{n};F{folder.name};' not in html:
                    raise Wrong(f"{what}: configure() or a replaced card didn't show, change {n}: {html}")
            if f'Lv{n};' not in page:
                raise Wrong(f"a replaced layout didn't show, change {n}: {page}")
            self.done['configure and replace files'] += 1
            time.sleep(0.02)

        return work

    def event_loop(self, index: int) -> Callable[[], None]:
        rng = random.Random(99 + index)

        async def value(v: Any) -> Any:
            await asyncio.sleep(rng.random() * 0.003)
            return v

        @chameleon_rs.concurrent
        async def slow(v: int) -> str:
            await asyncio.sleep(rng.random() * 0.003)
            return f'slow {v}'

        @chameleon_rs.concurrent
        async def broken(v: int) -> str:
            await asyncio.sleep(rng.random() * 0.003)
            raise LookupError(f'broken {v}')

        async def one(who: int) -> None:
            html = await self.loader['async.pt'].render_async(
                name=value(f'<{who}>'),
                items=value([who, 1]),
                nav=value(['home', 'about']),
                slow=slow,
                broken=broken,
                card=card(who),
                who=who,
            )
            self.compare('async', html, who)

        async def failing(who: int) -> None:
            try:
                await self.loader['async_fails.pt'].render_async(slow=slow, broken=broken, who=who)
            except LookupError as e:
                self.compare_error(e, who, f'broken {who}', 'async_fails.pt')
            else:
                raise Wrong('an error in an async render went missing')

        async def cancelled(who: int) -> None:
            task = asyncio.ensure_future(one(who))
            await asyncio.sleep(rng.random() * 0.006)
            asked = task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                self.done[f'{index} async, cancelled'] += 1
            else:
                if asked:
                    raise Wrong('a render ignored its cancellation')

        async def offloaded(who: int) -> None:
            template = self.loader['page.pt']
            html = await template.render_async(offload=True, encoding=None, target_language=f'l{who}', **model(who))
            self.compare('page', html, who)

        async def round_of_work() -> None:
            kinds = [one] * 10 + [failing] * 2 + [cancelled] * 6 + [offloaded] * 2
            work = [kind(rng.randrange(10**7, 10**12)) for kind in kinds]
            clears = self.clears
            for result in await asyncio.gather(*work, return_exceptions=True):
                if isinstance(result, BaseException) and self.unconfigured(result, clears):
                    self.done[f'{index} async {CLEARED}'] += 1
                elif isinstance(result, BaseException):
                    self.fail('event loop', result)
            left = asyncio.all_tasks() - {asyncio.current_task()}
            if left:
                # A cancelled helper needs a turn of the loop to finish.
                await asyncio.wait(left, timeout=5)
            left = asyncio.all_tasks() - {asyncio.current_task()}
            if left:
                raise Wrong(f'tasks left behind by the renders: {left}')
            self.done[f'{index} async'] += len(work)

        loop = asyncio.new_event_loop()
        loop.set_exception_handler(
            lambda _, context: self.fail('event loop', context.get('exception'), context['message'] + ' ')
        )

        def work() -> None:
            loop.run_until_complete(round_of_work())
            if self.stop.is_set():
                loop.close()

        return work

    def web(self, index: int, apps: dict[str, Callable[[str], Any]]) -> Callable[[], None]:
        rng = random.Random(7 + index)
        loop = asyncio.new_event_loop()

        async def request(name: str, get: Callable[[str], Any], who: int) -> None:
            clears = self.clears
            try:
                status, html = await get(f'/{who}')
            except Exception as e:
                if not self.unconfigured(e, clears):
                    raise
                self.done[f'{index} web {CLEARED}'] += 1
                return
            if who % 5 == 0:
                expect((status, html), (404, f'<p>no {who}</p>'), f'{name}, not found')
            else:
                wanted = f'<main><h1>&lt;{who}&gt;</h1>{shown_card(who)}<p>home {who}</p>\n<p>about {who}</p></main>'
                got = re.sub(r'Cv\d+;F[ab];', '', html)
                expect((status, re.sub(r'</p>\s+<p>', '</p>\n<p>', got)), (200, wanted), name)
            self.done[f'{index} {name}'] += 1

        async def round_of_requests() -> None:
            requests = [request(name, get, rng.randrange(10**7, 10**12)) for name, get in apps.items() for _ in 'ab']
            await asyncio.gather(*requests)

        def work() -> None:
            loop.run_until_complete(round_of_requests())
            if self.stop.is_set():
                loop.close()

        return work


def web_apps() -> dict[str, Callable[[str], Any]]:
    """One app per framework, each as a coroutine function: a path to the status and the page. An
    error in a view comes out of it. Every fifth number's page is a 404."""
    import chameleon_rs.flask
    import chameleon_rs.litestar
    import chameleon_rs.starlette
    import flask
    import litestar
    import starlette.applications
    import starlette.requests
    import starlette.routing

    def data(ui: Any, who: int) -> dict[str, Any]:
        if who % 5 == 0:
            ui.not_found('gone.pt', who=who)
        return {'title': f'<{who}>', 'card': card(who), 'nav': ['home', 'about'], 'who': who}

    async def later(value: Any) -> Any:
        await asyncio.sleep(0)
        return value

    flask_app = flask.Flask('soak')
    flask_app.testing = True

    @flask_app.get('/<int:who>')
    @chameleon_rs.flask.template('web.pt')
    def flask_page(who: int) -> Any:
        return data(chameleon_rs.flask, who)

    async def get_flask(path: str) -> tuple[int, str]:
        response = flask_app.test_client().get(path)
        return response.status_code, response.text

    @chameleon_rs.starlette.template('web.pt')
    async def starlette_page(request: starlette.requests.Request) -> Any:
        found = data(chameleon_rs.starlette, request.path_params['who'])
        return found | {'title': later(found['title'])}

    starlette_app = starlette.applications.Starlette(routes=[starlette.routing.Route('/{who:int}', starlette_page)])

    @litestar.get('/{who:int}')
    @chameleon_rs.litestar.template('web.pt')
    async def litestar_page(who: int) -> Any:
        found = data(chameleon_rs.litestar, who)
        return found | {'title': later(found['title'])}

    def keep(request: Any, error: Exception) -> Any:
        request.scope[RAISED] = error
        return litestar.Response(content='', status_code=500)

    litestar_app = litestar.Litestar([litestar_page], exception_handlers={Exception: keep}, openapi_config=None)

    return {
        'Flask': get_flask,
        'Starlette': lambda path: asgi_get(starlette_app, path),
        'Litestar': lambda path: asgi_get(litestar_app, path),
    }


async def asgi_get(app: Any, path: str) -> tuple[int, str]:
    sent: list[Any] = []

    async def receive() -> Any:
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message: Any) -> None:
        sent.append(message)

    scope: dict[str, Any] = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': 'GET',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'root_path': '',
        'headers': [(b'host', b'soak')],
        'client': ('127.0.0.1', 1),
        'server': ('soak', 80),
        'state': {},
    }
    await app(scope, receive, send)
    if RAISED in scope:
        raise scope[RAISED]
    return sent[0]['status'], b''.join(m.get('body', b'') for m in sent[1:]).decode()


def lost_warning(unraisable: Any) -> bool:
    """Whether this is a "never awaited" warning, ignored in `main`, that CPython couldn't give. It imports
    `warnings` with the running frame's builtins, and `namedtuple` makes its `__new__` with none: a garbage
    collection in there that drops such a coroutine reports `KeyError: '__import__'` instead."""
    error, trace = unraisable.exc_value, unraisable.exc_traceback
    if not isinstance(error, KeyError) or error.args != ('__import__',) or trace is None:
        return False
    while trace.tb_next:
        trace = trace.tb_next
    return str(trace.tb_frame.f_globals.get('__name__')).startswith('namedtuple_')


class Usage(ctypes.Structure):
    """macOS's `rusage_info_v0`."""

    _fields_ = [('uuid', ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            'user',
            'system',
            'idle',
            'interrupts',
            'pageins',
            'wired',
            'resident',
            'footprint',
            'start',
            'exit',
        )
    ]


def memory() -> float:
    """This process's memory now, in MiB: on macOS its footprint, which counts compressed pages too."""
    if sys.platform == 'darwin':
        usage = Usage()
        if ctypes.CDLL(None).proc_pid_rusage(os.getpid(), 0, ctypes.byref(usage)) != 0:
            raise OSError('proc_pid_rusage')
        return usage.footprint / 2**20
    return int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 2**20


def middle(rows: list[dict[str, float]], key: str) -> float:
    return statistics.median(row[key] for row in rows)


def judge(rows: list[dict[str, float]], grow: float) -> tuple[dict[str, float], list[str]]:
    """What the samples say about memory and speed, and what is wrong with it. The start doesn't
    count (it fills caches and the allocator's free lists): half an hour, or a quarter of a shorter run."""
    if len(rows) < 24:
        return {}, [f'only {len(rows)} samples: too few to judge the memory']
    warm = [row for row in rows if row['hours'] >= min(0.5, rows[-1]['hours'] / 4)]
    late = rows[len(rows) // 2 :]
    third, tenth = len(late) // 3, max(3, len(warm) // 10)
    facts = {
        'late_growth_mib': middle(late[-third:], 'memory') - middle(late[:third], 'memory'),
        'growth_since_warm_mib': middle(warm[-tenth:], 'memory') - middle(warm[:tenth], 'memory'),
        'peak_over_warm_mib': max(row['memory'] for row in warm) - middle(warm[:tenth], 'memory'),
        'late_slope_mib_per_hour': statistics.linear_regression(
            [row['hours'] for row in late], [row['memory'] for row in late]
        ).slope,
        'late_blocks_growth': middle(late[-third:], 'blocks') - middle(late[:third], 'blocks'),
        'speed_kept': middle(warm[-tenth:], 'rate') / max(1e-9, middle(warm[:tenth], 'rate')),
    }
    problems = []
    if facts['late_growth_mib'] > grow:
        problems.append(f'memory grew by {facts["late_growth_mib"]:.1f} MiB in the second half (limit {grow:g})')
    for key in ('growth_since_warm_mib', 'peak_over_warm_mib'):
        if facts[key] > 5 * grow:
            problems.append(f'{key}: {facts[key]:.1f} (limit {5 * grow:g})')
    if rows[-1]['hours'] >= 1 and facts['speed_kept'] < 0.7:
        problems.append(f'the work slowed down to {facts["speed_kept"]:.0%} of its rate')
    return {key: round(value, 2) for key, value in facts.items()}, problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--minutes', type=float, default=1)
    parser.add_argument(
        '--threads', type=int, default=4, help='the mixed ones; three more change things and run asyncio'
    )
    parser.add_argument('--interval', type=float, help='seconds between memory samples (default: 60, or 100 a run)')
    parser.add_argument('--stall', type=float, default=60)
    parser.add_argument(
        '--grow',
        type=float,
        help='MiB the second half may add; 5 times it since the start (default: 8, or 32 in a run under half an hour, which is still settling)',
    )
    parser.add_argument(
        '--web', action='store_true', help='Flask, Starlette and Litestar pages too (all three installed)'
    )
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    grow = args.grow or (8.0 if args.minutes >= 30 else 32.0)
    # A cancelled or failed render never awaits the coroutines it hadn't come to yet.
    warnings.filterwarnings('ignore', message='.*was never awaited')
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / 'summary.json').unlink(missing_ok=True)
    faulthandler.enable()
    interval = args.interval or min(60.0, args.minutes * 60 / 100)

    base = Path(tempfile.mkdtemp(prefix='chameleon-soak-'))
    gil = getattr(sys, '_is_gil_enabled', lambda: True)()
    about = f'Python {sys.version.split()[0]}{"" if gil else ", free-threaded"}, chameleon-rs {chameleon_rs.__version__} at {Path(chameleon_rs.__file__).parent}'
    print(f'{about}\n{args.threads} mixed threads, {args.minutes:g} minutes, pid {os.getpid()}', flush=True)

    soak = Soak(base)
    sys.unraisablehook = lambda u: (
        None if lost_warning(u) else soak.fail('unraisable', u.exc_value, f'{u.err_msg} {u.object!r} ')
    )
    threading.excepthook = lambda a: soak.fail('thread', a.exc_value)
    works = {f'mixed {i}': soak.mixed(i) for i in range(args.threads)}
    works |= {CHANGES: soak.changes(), 'event loop 0': soak.event_loop(0), 'event loop 1': soak.event_loop(1)}
    if args.web:
        apps = web_apps()
        works |= {f'web {i}': soak.web(i, apps) for i in range(2)}
    threads = [
        threading.Thread(target=soak.run, args=(name, work), name=name, daemon=True) for name, work in works.items()
    ]
    start = time.monotonic()
    for t in threads:
        t.start()

    rows: list[dict[str, float]] = []
    problems: list[str] = []
    stuck = False
    while True:
        # From a C thread: this loop can't run either while a native call that hangs holds the GIL.
        faulthandler.dump_traceback_later(interval + 2 * args.stall, exit=True)
        if soak.stop.wait(min(interval, max(0.0, start + args.minutes * 60 - time.monotonic()))):
            break
        now = time.monotonic()
        gc.collect()
        done, last = sum(soak.done.copy().values()), rows[-1] if rows else {'done': 0, 'hours': 0.0}
        rows.append(
            {
                'hours': (now - start) / 3600,
                'memory': memory(),
                'blocks': sys.getallocatedblocks(),
                'threads': threading.active_count(),
                'rate': (done - last['done']) / max(1e-9, now - start - last['hours'] * 3600),
                'done': done,
                'failures': len(soak.failures),
            }
        )
        line = '  '.join(f'{k} {v:,.4g}' if isinstance(v, float) else f'{k} {v:,}' for k, v in rows[-1].items())
        if args.out:
            (args.out / 'status.txt').write_text(f'{about}\n{time.ctime()}\n{line}\n')
            with (args.out / 'timeline.csv').open('w', newline='') as f:
                writer = csv.DictWriter(f, rows[-1])
                writer.writeheader()
                writer.writerows(rows)
        late = [name for name, beat in soak.beats.copy().items() if now - beat > args.stall]
        dead = [t.name for t in threads if not t.is_alive()]
        if late or dead:
            stuck = bool(late)
            problems.append(f'no progress for {args.stall:g} s: {late}; dead: {dead}')
            faulthandler.dump_traceback(all_threads=True)
            break
        if now - start >= args.minutes * 60:
            break
    faulthandler.dump_traceback_later((len(threads) + 2) * args.stall, exit=True)
    soak.stop.set()
    for t in threads:
        t.join(args.stall)
        if t.is_alive() and not stuck:
            stuck = True
            problems.append(f'a thread did not stop: {t.name}')
            faulthandler.dump_traceback(all_threads=True)
    chameleon_rs.clear()
    gc.collect()
    faulthandler.cancel_dump_traceback_later()
    shutil.rmtree(base, ignore_errors=True)

    work: Counter[str] = Counter()
    for name, count in soak.done.items():
        work[CLEARED if name.endswith(CLEARED) else re.sub(r'^\d+ ', '', name)] += count
    kinds = 10 + 3 + 3 * args.web
    ran = len(work.keys() - {CLEARED})
    if ran != kinds:
        problems.append(f'{ran} kinds of work ran, not {kinds}')
    if args.minutes >= 30 and not work[CLEARED]:
        problems.append('no render overlapped a clear()')
    if soak.failures:
        problems.append(f'{len(soak.failures)} wrong results or errors')
    facts, wrong = judge(rows, grow)
    problems += wrong
    summary = {
        'about': about,
        'minutes': round((time.monotonic() - start) / 60, 1),
        'work': dict(sorted(work.items())),
        'memory_mib': [round(rows[0]['memory'], 1), round(rows[-1]['memory'], 1)] if rows else [],
        **facts,
        'problems': problems,
        'failures': soak.failures,
    }
    if args.out:
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=1) + '\n')
    print(json.dumps({k: v for k, v in summary.items() if k != 'failures'}, indent=1))
    print('FAILED' if problems else 'passed', flush=True)
    # A stuck thread would keep a normal exit waiting.
    if stuck:
        os._exit(1)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
