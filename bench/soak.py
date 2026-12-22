"""
The release's endurance test: every kind of work at once in one process, each result checked,
memory watched. Minutes of it look for races (on a free-threaded Python, or under
ThreadSanitizer), hours for leaks.

    venv/bin/python bench/soak.py --minutes 1                # a try
    python bench/soak.py --minutes 480 --out soak-314t       # overnight, on the wheel in that venv

Threads render shared templates (pages, macros, partials, translations), compile templates never
seen before, reload files another thread replaces, convert Markdown past the cache's size, and
raise errors through macros and `tal:on-error`, while one thread calls `configure()` again and
again and another runs an event loop with async renders: awaited data, `@concurrent` helpers,
`offload=True`, and renders cancelled partway.

It fails on a wrong result, an unexpected exception, a thread that makes no progress for
`--stall` seconds (every thread's traceback is printed), or memory that keeps growing. `--out DIR` gets
`status.txt` (rewritten each interval), `timeline.csv` and `summary.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import faulthandler
import gc
import json
import os
import random
import re
import shutil
import statistics
import subprocess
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

LAYOUT = """<html metal:define-macro="page"><head><title metal:define-slot="title">none</title></head>
<body><div metal:define-slot="content">nothing</div><p tal:repeat="n nav" class="${n}">${n.upper()}</p></body></html>"""
PAGE = """<div metal:use-macro="load: layout.pt"><title metal:fill-slot="title">${title} - ${site}</title>
<div metal:fill-slot="content"><div tal:repeat="card cards" class="${'odd' if repeat.card.odd else 'even'}"
 tal:attributes="data-id card['id']; hidden card['id'] == 3">${render_partial('shared/card.pt', card=card)}</div>
<b tal:condition="len(cards) &gt; 5" tal:define="total sum(c['id'] for c in cards)">${total}</b>
<i i18n:translate="">Hello <u i18n:name="who">${title}</u></i></div></div>"""
CARD = """<a tal:define="url card['url']" href=${url} title="${card['title']}">${card['title']}</a><span tal:replace="structure card['html']"/>"""
FAILING = """<div metal:use-macro="load: layout.pt"><div metal:fill-slot="content"><p tal:repeat="x items">${10 // x}</p></div></div>"""
HANDLED = """<ul><li tal:repeat="x items"><b tal:on-error="string:bad ${type(error.value).__name__}">${10 // x}</b></li></ul>"""
ASYNC = """<h1>${name}</h1><ul><li tal:repeat="x items">${x}</li></ul><p>${slow(1)}</p><p>${slow(2)}</p>${render_partial('shared/card.pt', card=card)}"""
BLOCK = """<?python
def twice(n):
    return n * 2
class Item:
    size = 3
?><p tal:repeat="i range(4)">${twice(i)}-${Item.size}</p>"""


def card(n: int) -> dict[str, Any]:
    return {'id': n, 'url': f'/x y/{n}?a=1&b="2"', 'title': f'Card <{n}> & "more"', 'html': f'<em>{n}</em>'}


class Wrong(Exception):
    """A result that isn't the one expected."""


def expect(got: object, wanted: object, what: str) -> None:
    if got != wanted:
        raise Wrong(f'{what}: got {got!r:.400}, wanted {wanted!r:.400}')


class Soak:
    def __init__(self, folders: list[Path]) -> None:
        self.folders = folders
        self.done: Counter[str] = Counter()  # each key has one writer thread
        self.failures: list[str] = []
        self.stop = threading.Event()
        self.beats: dict[str, float] = {}
        self.configure(0)
        self.model: dict[str, Any] = {
            'title': 'T & <t>',
            'cards': [card(n) for n in range(12)],
            'nav': ['home', 'about'],
        }
        loader = chameleon_rs.PageTemplateLoader(str(folders[0]))
        self.page, self.failing = loader['page.pt'], loader['failing.pt']
        self.page.cook_check()
        self.wanted = self.page(site='S', **self.model)
        for part in (
            '<title>T &amp; &lt;t&gt; - S</title>',
            '<em>11</em>',
            '<b>66</b>',
            'href="/x y/3?a=1&amp;b=&quot;2&quot;"',
            'HOME',
        ):
            if part not in self.wanted:
                raise Wrong(f'the page itself is wrong, no {part!r} in {self.wanted}')
        self.handled = chameleon_rs.PageTemplate(HANDLED)
        self.block = chameleon_rs.PageTemplate(BLOCK)
        self.reloading = chameleon_rs.PageTemplateFile(str(folders[0] / 'reload.pt'), auto_reload=True)
        self.awaiting = chameleon_rs.PageTemplateFile(str(folders[0] / 'async.pt'))
        self.markdown = chameleon_rs.PageTemplate('<div>${markdown: text}</div>')

    def configure(self, n: int) -> None:
        chameleon_rs.configure(
            template_folder=str(self.folders[n % 2]),
            builtins={'site': 'S'},
            markdown=True,
            markdown_cache=64,
            strict_tags=bool(n % 3),
        )

    # --- The work: each returns after one checked unit -----------------------------------------

    def shared_page(self, n: int, rng: random.Random) -> None:
        expect(self.page(site='S', **self.model), self.wanted, 'page')

    def configured_partial(self, n: int, rng: random.Random) -> None:
        # The folders hold the same files, and `configure()` moves between them all the time.
        i = rng.randrange(1000)
        html = chameleon_rs.render_partial('shared/card.pt', card=card(i)).html_text
        if f'Card &lt;{i}&gt; &amp;' not in html or not html.endswith(f'<em>{i}</em>'):
            raise Wrong(f'partial {i}: {html}')

    def new_template(self, n: int, rng: random.Random) -> None:
        tag = rng.randrange(10**12)
        source = (
            f'<p id="{tag}" tal:define="a {tag}; f lambda v: v + a" tal:repeat="i items">${{f(i)}}:${{"{tag}"}}</p>'
        )
        expect(
            chameleon_rs.PageTemplate(source)(items=[1, 2]),
            f'<p id="{tag}">{tag + 1}:{tag}</p>\n<p id="{tag}">{tag + 2}:{tag}</p>',
            'new template',
        )

    def broken_template(self, n: int, rng: random.Random) -> None:
        try:
            chameleon_rs.PageTemplate(f'<p>\n${{{rng.randrange(10**9)} +}}</p>')
        except chameleon_rs.TemplateError as e:
            expect(e.location[0], 2, 'line of a compile error')
        else:
            raise Wrong('a broken template compiled')

    def reload(self, n: int, rng: random.Random) -> None:
        html = self.reloading(x='&')
        versions = set(re.findall(r'\d+', html.replace('&amp;', '')))
        if len(versions) != 1 or html.count('&amp;') != 1:
            raise Wrong(f'a mixture of two versions of a file: {html}')

    def convert(self, n: int, rng: random.Random) -> None:
        # Mostly a few texts, so the cache is hit, and sometimes one never seen.
        i = rng.randrange(40) if n % 4 else rng.randrange(10**9)
        html = self.markdown(text=f'# Title {i}\n\n- *a{i}*\n- <b>\n\n[x](javascript:{i})')
        expect(
            html.replace('\n', ''),
            f'<div><h1>Title {i}</h1><ul><li><em>a{i}</em></li><li>&lt;b&gt;</li></ul><p><a href="">x</a></p></div>',
            'markdown',
        )

    def error(self, n: int, rng: random.Random) -> None:
        try:
            self.failing(items=[1, 2, 0], nav=[], secret=rng.random())
        except ZeroDivisionError as e:
            if '10 // x' not in str(e) or 'failing.pt' not in str(e):
                raise Wrong(f"the error doesn't say where: {e}") from None
        else:
            raise Wrong('an error went missing')
        expect(
            self.handled(items=[5, 0, 2]),
            '<ul><li><b>2</b></li>\n<li><b>bad ZeroDivisionError</b></li>\n<li><b>5</b></li></ul>',
            'on-error',
        )

    def code_block(self, n: int, rng: random.Random) -> None:
        expect(self.block(), '<p>0-3</p>\n<p>2-3</p>\n<p>4-3</p>\n<p>6-3</p>', 'code block')

    # --- The threads ---------------------------------------------------------------------------

    def run(self, name: str, work: Callable[[], None]) -> None:
        self.beats[name] = time.monotonic()
        while not self.stop.is_set():
            try:
                work()
            except Exception as e:  # noqa: BLE001 - whatever it is, it's the finding
                self.fail(name, e)
            self.beats[name] = time.monotonic()
        del self.beats[name]

    def fail(self, name: str, error: BaseException) -> None:
        text = f'{name}: ' + ''.join(traceback.format_exception(error))[-3000:]
        self.failures.append(text)
        print(text, file=sys.stderr, flush=True)
        if len(self.failures) >= 20:
            self.stop.set()

    def mixed(self, index: int) -> Callable[[], None]:
        rng = random.Random(index)
        jobs = [
            self.shared_page,
            self.configured_partial,
            self.new_template,
            self.broken_template,
            self.reload,
            self.convert,
            self.error,
            self.code_block,
        ]
        n = 0

        def work() -> None:
            nonlocal n
            n += 1
            job = rng.choice(jobs)
            job(n, rng)
            self.done[f'{index} {job.__name__}'] += 1

        return work

    def changes(self) -> Callable[[], None]:
        n = 0

        def work() -> None:
            nonlocal n
            n += 1
            self.configure(n)
            new = self.folders[0] / 'reload.tmp'
            new.write_text(f'<p>{n}</p><i>${{x}}</i><p tal:content="{n}"/>')
            new.replace(self.folders[0] / 'reload.pt')
            self.done['configure and replace a file'] += 1
            time.sleep(0.02)

        return work

    def event_loop(self) -> Callable[[], None]:
        rng = random.Random(99)

        async def value(v: Any) -> Any:
            await asyncio.sleep(rng.random() * 0.003)
            return v

        @chameleon_rs.concurrent
        async def slow(v: int) -> str:
            await asyncio.sleep(rng.random() * 0.003)
            return f'slow {v}'

        async def one(i: int) -> None:
            html = await self.awaiting.render_async(
                name=value(f'<{i}>'), items=value(range(3)), slow=slow, card=card(i)
            )
            if f'<h1>&lt;{i}&gt;</h1><ul><li>0</li>' not in html or 'slow 1</p><p>slow 2' not in html:
                raise Wrong(f'async {i}: {html}')

        async def cancelled(i: int) -> None:
            task = asyncio.ensure_future(one(i))
            await asyncio.sleep(rng.random() * 0.004)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                self.done['async, cancelled'] += 1

        async def offloaded() -> None:
            expect(await self.page.render_async(offload=True, site='S', **self.model), self.wanted, 'offloaded page')

        async def round_of_work() -> None:
            work = [one(rng.randrange(10**6)) for _ in range(12)] + [cancelled(i) for i in range(6)]
            for result in await asyncio.gather(*work, offloaded(), offloaded(), return_exceptions=True):
                if isinstance(result, BaseException):
                    self.fail('event loop', result)
            self.done['async'] += len(work) + 2

        loop = asyncio.new_event_loop()
        return lambda: loop.run_until_complete(round_of_work())


def resident() -> float:
    """This process's memory now, in MiB."""
    try:
        return int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 2**20
    except OSError:
        done = subprocess.run(['ps', '-o', 'rss=', '-p', str(os.getpid())], capture_output=True, text=True, check=True)
        return int(done.stdout) / 1024


def growth(rows: list[dict[str, float]], key: str) -> tuple[float, float]:
    """How much ``key`` grew over the second half of the run, and per hour by a fitted line (the
    first half fills caches and the allocator's free lists)."""
    late = rows[len(rows) // 2 :]
    if len(late) < 6:
        return 0.0, 0.0
    third = max(1, len(late) // 3)
    grew = statistics.median(r[key] for r in late[-third:]) - statistics.median(r[key] for r in late[:third])
    slope = statistics.linear_regression([r['hours'] for r in late], [r[key] for r in late]).slope
    return grew, slope


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--minutes', type=float, default=1)
    parser.add_argument(
        '--threads', type=int, default=4, help='the mixed ones; two more change settings and run asyncio'
    )
    parser.add_argument('--interval', type=float, help='seconds between memory samples (default: 60, or 100 a run)')
    parser.add_argument('--stall', type=float, default=60)
    parser.add_argument('--grow', type=float, default=8, help='MiB the second half of the run may add')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    faulthandler.enable()
    # A cancelled render leaves the coroutines it hadn't come to: that's what cancelling does.
    warnings.filterwarnings('ignore', message='.*was never awaited')
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    interval = args.interval or min(60.0, args.minutes * 60 / 100)

    base = Path(tempfile.mkdtemp(prefix='chameleon-soak-'))
    folders = [base / 'a', base / 'b']
    for folder in folders:
        (folder / 'shared').mkdir(parents=True)
        files = {'layout': LAYOUT, 'page': PAGE, 'shared/card': CARD, 'failing': FAILING, 'async': ASYNC}
        for name, text in {**files, 'reload': '<p>0</p><i>${x}</i><p tal:content="0"/>'}.items():
            (folder / f'{name}.pt').write_text(text)
    gil = getattr(sys, '_is_gil_enabled', lambda: True)()
    about = f'Python {sys.version.split()[0]}{"" if gil else ", free-threaded"}, chameleon-rs {chameleon_rs.__version__} at {Path(chameleon_rs.__file__).parent}'
    print(f'{about}\n{args.threads} mixed threads, {args.minutes:g} minutes, pid {os.getpid()}', flush=True)

    soak = Soak(folders)
    threads = [
        threading.Thread(target=soak.run, args=(f'mixed {i}', soak.mixed(i)), daemon=True) for i in range(args.threads)
    ]
    threads.append(threading.Thread(target=soak.run, args=('changes', soak.changes()), daemon=True))
    threads.append(threading.Thread(target=soak.run, args=('event loop', soak.event_loop()), daemon=True))
    start = time.monotonic()
    for t in threads:
        t.start()

    rows: list[dict[str, float]] = []
    problem: Optional[str] = None
    while not soak.stop.wait(min(interval, max(0.0, start + args.minutes * 60 - time.monotonic()))):
        now = time.monotonic()
        gc.collect()
        done = sum(soak.done.copy().values())
        rows.append(
            {
                'hours': (now - start) / 3600,
                'rss': resident(),
                'blocks': sys.getallocatedblocks(),
                'threads': threading.active_count(),
                'rate': (done - (rows[-1]['done'] if rows else 0))
                / max(1e-9, now - start - (rows[-1]['hours'] * 3600 if rows else 0)),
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
        stuck = [name for name, beat in soak.beats.copy().items() if now - beat > args.stall]
        if stuck:
            problem = f'no progress for {args.stall:g} s: {", ".join(stuck)}'
            faulthandler.dump_traceback(all_threads=True)
            break
        if now - start >= args.minutes * 60:
            break
    soak.stop.set()
    for t in threads:
        t.join(args.stall)
        if t.is_alive() and problem is None:
            problem = f'a thread did not stop: {t.name}'
            faulthandler.dump_traceback(all_threads=True)
    chameleon_rs.clear()
    shutil.rmtree(base, ignore_errors=True)

    work: Counter[str] = Counter()
    for name, count in soak.done.items():
        work[re.sub(r'^\d+ ', '', name)] += count
    grew, slope = growth(rows, 'rss')
    blocks, _ = growth(rows, 'blocks')
    problems = [problem] if problem else []
    if soak.failures:
        problems.append(f'{len(soak.failures)} wrong results or errors')
    if grew > args.grow:
        problems.append(f'memory grew by {grew:.1f} MiB over the second half (limit {args.grow:g})')
    summary = {
        'about': about,
        'minutes': round((time.monotonic() - start) / 60, 1),
        'work': dict(sorted(work.items())),
        'rss_mib': [round(rows[0]['rss'], 1), round(rows[-1]['rss'], 1)] if rows else [],
        'rss_grew_mib': round(grew, 2),
        'rss_slope_mib_per_hour': round(slope, 2),
        'python_blocks_grew': round(blocks),
        'problems': problems,
        'failures': soak.failures,
    }
    if args.out:
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=1) + '\n')
    print(json.dumps({k: v for k, v in summary.items() if k != 'failures'}, indent=1))
    print('FAILED' if problems else 'passed', flush=True)
    # A stuck thread would keep a normal exit waiting.
    if problem:
        os._exit(1)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
