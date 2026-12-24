"""A fake template engine for Kitewing's tests (plan 014, T35): a `kitewing.TemplateEngine` that renders the small
syntax of `tests/contract_templates/fake/`, records every call with its thread, loop and context, counts its compiles,
and fails on demand.

The syntax: `{{ name }}` or `{{ name.attr }}` writes a model value (`{{ req.path }}` reads the request), escaped with
`html.escape`; `{% include other.html %}` renders another template with the same model and request; `{% raise %}` raises
`ValueError`. The async render awaits an awaitable value where it is written; the sync render raises `TypeError` there
(T40) and closes nothing (plan 018, W1): the app made the awaitable, and a task may already hold it.

`start` compiles each name and what it includes, once per engine object: a repeat compiles nothing (`compiles` counts
each name's compiles), `dev=True` sets `reloading` for good, and a name in `failing` raises as a missing one does. A
`start_hook` runs at the top of each `start`, so a test can block or record there.
"""

import asyncio
import contextvars
import html
import inspect
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional

import pytest

FAKE = Path(__file__).parent / 'contract_templates' / 'fake'

# A field, an include or a raise; the text between them is written as it is.
TOKEN = re.compile(r'\{\{\s*([\w.]+)\s*\}\}|\{%\s*include\s+(\S+)\s*%\}|\{%\s*raise\s*%\}')

type Part = tuple[Literal['text', 'field', 'include', 'raise'], str]


@dataclass(frozen=True)
class Call:
    """One call into the engine: the method, the names (`start`) or the name (a render), `dev` for `start`, the thread
    and the running loop it was made on, and the context variables it saw."""

    method: str
    names: tuple[str, ...]
    dev: Optional[bool]
    thread: str
    loop: Optional[asyncio.AbstractEventLoop]
    context: Mapping[contextvars.ContextVar[Any], Any]


def running_loop() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class FakeEngine:
    template_api: ClassVar[int] = 1

    def __init__(
        self,
        folder: Path = FAKE,
        *,
        returns: Literal['str', 'bytes'] = 'str',
        failing: Iterable[str] = (),
        start_hook: Optional[Callable[[tuple[str, ...], bool], None]] = None,
    ) -> None:
        self.folder = folder
        self.returns = returns
        self.failing = set(failing)
        self.start_hook = start_hook
        self.calls: list[Call] = []
        self.compiles: Counter[str] = Counter()
        self.reloading = False
        self.compiled: dict[str, list[Part]] = {}
        # One lock over compiling, reentrant for includes, so two threads starting at once compile each name once.
        self.lock = threading.RLock()

    def record(self, method: str, names: tuple[str, ...], dev: Optional[bool] = None) -> None:
        context = dict(contextvars.copy_context())
        self.calls.append(Call(method, names, dev, threading.current_thread().name, running_loop(), context))

    def starts(self) -> list[Call]:
        return [call for call in self.calls if call.method == 'start']

    def start(self, names: tuple[str, ...], *, dev: bool) -> None:
        self.record('start', names, dev)
        if self.start_hook is not None:
            self.start_hook(names, dev)
        if dev:
            self.reloading = True
        for name in names:
            self.compile(name)

    def compile(self, name: str) -> list[Part]:
        with self.lock:
            found = self.compiled.get(name)
            if found is not None:
                return found
            path = self.folder / name
            if name in self.failing or not path.is_file():
                raise ValueError(f'Template not found: {name}.')
            parts = parse(path.read_text())
            for kind, value in parts:
                if kind == 'include':
                    self.compile(value)
            self.compiles[name] += 1
            self.compiled[name] = parts
            return parts

    def out(self, text: str) -> str | bytes:
        return text.encode() if self.returns == 'bytes' else text

    def render_page(self, name: str, model: dict[str, Any], req: Any, options: Mapping[str, Any]) -> str | bytes:
        self.record('render_page', (name,))
        return self.out(self.render_sync(name, model, req))

    def render_page_async(self, name: str, model: dict[str, Any], req: Any, options: Mapping[str, Any]) -> Any:
        self.record('render_page_async', (name,))
        return self.rendered_async(name, model, req)

    async def rendered_async(self, name: str, model: dict[str, Any], req: Any) -> str | bytes:
        return self.out(await self.render_async(name, model, req))

    def render_sync(self, name: str, model: dict[str, Any], req: Any) -> str:
        written: list[str] = []
        for kind, value in self.compile(name):
            if kind == 'text':
                written.append(value)
            elif kind == 'include':
                written.append(self.render_sync(value, model, req))
            elif kind == 'raise':
                raise ValueError(f'{name} raised')
            else:
                found = lookup(value, model, req)
                if inspect.isawaitable(found):
                    # Never closed (plan 018, W1): the app owns it, and a task may already hold it.
                    raise TypeError(
                        f'{name}: {value} is awaitable, and a def view renders without awaiting; make it async def'
                    )
                written.append(html.escape(str(found)))
        return ''.join(written)

    async def render_async(self, name: str, model: dict[str, Any], req: Any) -> str:
        written: list[str] = []
        for kind, value in self.compile(name):
            if kind == 'text':
                written.append(value)
            elif kind == 'include':
                written.append(await self.render_async(value, model, req))
            elif kind == 'raise':
                raise ValueError(f'{name} raised')
            else:
                found = lookup(value, model, req)
                if inspect.isawaitable(found):
                    found = await found
                written.append(html.escape(str(found)))
        return ''.join(written)


def parse(source: str) -> list[Part]:
    parts: list[Part] = []
    at = 0
    for match in TOKEN.finditer(source):
        if match.start() > at:
            parts.append(('text', source[at : match.start()]))
        field, include = match.group(1), match.group(2)
        if field is not None:
            parts.append(('field', field))
        elif include is not None:
            parts.append(('include', include))
        else:
            parts.append(('raise', ''))
        at = match.end()
    if at < len(source):
        parts.append(('text', source[at:]))
    return parts


def lookup(path: str, model: Mapping[str, Any], req: Any) -> Any:
    first, *rest = path.split('.')
    found = req if first == 'req' else model[first]
    for attr in rest:
        found = getattr(found, attr)
    return found


# `unkept_log` lives here, beside the fake engine, so the contract suite and this file are vendored as they are
# (chameleon-rs runs both); `tests/conftest.py` imports it, so every test can use it.


class Unkept(logging.Filter):
    """Makes each `kitewing` record's text as a handler would, its traceback included, then drops it before any
    handler sees it: Kitewing's logging runs as in production, and nothing keeps the record."""

    def filter(self, record: logging.LogRecord) -> bool:
        logging.Formatter().format(record)
        return False


@pytest.fixture
def unkept_log() -> Iterator[None]:
    """Kitewing's log records made and dropped, for the tests of what a request leaves alive (plan 015, steps 1 and 2).
    pytest's capture keeps every record, so a logged exception's traceback, the view's frame and what the frame holds
    live until the test ends, as under any handler that keeps records. pytest attaches its capture handlers, at the
    start of each phase, to the root logger and to every logger that doesn't propagate, so no arrangement of handlers
    made in a fixture keeps a record from them; a filter on the `kitewing` logger drops it before any handler runs."""
    log = logging.getLogger('kitewing')
    unkept = Unkept()
    log.addFilter(unkept)
    try:
        yield
    finally:
        log.removeFilter(unkept)
