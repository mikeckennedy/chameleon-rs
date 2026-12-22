"""
The release's speed check: two installed builds compared, scenario by scenario (listing, macros,
partials, pages, compile, Markdown, async). Each lives in a venv of its own, so what is compared is
the wheels, not this checkout; `bench_ab.py` compares commits instead.

    uv venv old --python 3.14 && uv pip install --python old/bin/python chameleon-rs==0.4.61 -r bench/pgo-requirements.txt
    uv venv new --python 3.14 && uv pip install --python new/bin/python dist/chameleon_rs-...whl -r bench/pgo-requirements.txt
    python3 bench/bench_wheels.py old new [--rounds 15] [--tolerance 5] [--only partials]

The builds take turns, each round in a new process: where a process's memory lands (ASLR) moves a
fast render by several percent, so one process of each compares two addresses, not two builds. A
scenario's figure is the median over the rounds of each process's best repeat. The verdict (exit
status 1) is a scenario slower than the tolerance, by the median of the rounds' ratios, or one whose
output differs between the builds.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import subprocess
import sys
import timeit
from collections.abc import Callable
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
REPEATS = 5
SECONDS = 0.06  # one repeat


def scenarios() -> tuple[dict[str, Callable[[], Any]], dict[str, Callable[[], Any]]]:
    """What to time, and what to compare the output of where that isn't the timed run's."""
    import chameleon_rs
    from bench_macros import CARDS, TRANSLATED
    from bench_markdown_text import DOCUMENT
    from bench_page import TEMPLATES, make_model, make_report_model
    from bench_render import make_videos
    from bench_skeleton import LISTING, PARTIAL_LISTING

    chameleon_rs.configure(template_folder=str(TEMPLATES), markdown=True, markdown_cache=0)
    videos = make_videos(200)
    model, report = make_model(50), make_report_model(300)

    def string(source: str, **kw: Any) -> Callable[[], Any]:
        template = chameleon_rs.PageTemplate(source)
        return lambda: template(**kw)

    def file(name: str, kw: dict[str, Any]) -> Callable[[], Any]:
        template = chameleon_rs.PageTemplateFile(str(TEMPLATES / name))
        return lambda: template(**kw)

    page = chameleon_rs.PageTemplateFile(str(TEMPLATES / 'app' / 'episodes_partials.pt'))
    loop = asyncio.new_event_loop()

    async def pages(count: int) -> str:
        return ''.join([await page.render_async(**model) for _ in range(count)])

    async def soon(value: Any) -> Any:
        await asyncio.sleep(0)
        return value

    awaiting = chameleon_rs.PageTemplate('<ul><li tal:repeat="x items">${x}</li></ul><p>${name}</p>')

    async def waits(count: int) -> str:
        return ''.join([await awaiting.render_async(items=soon(range(20)), name=soon('n')) for _ in range(count)])

    source = (TEMPLATES / 'app' / 'episodes_inline.pt').read_text().replace('load: _layout.pt', 'layout')
    layout = chameleon_rs.PageTemplateFile(str(TEMPLATES / 'app' / '_layout.pt'))
    long = 'Plain text & some <markup> to escape. ' * 2000
    runs = {
        'listing': string(LISTING, videos=videos),
        'macro calls': string(CARDS, videos=videos),
        'translations': string(TRANSLATED, videos=videos),
        'partials': string(PARTIAL_LISTING, videos=videos),
        'page, inline cards': file('app/episodes_inline.pt', model),
        'page, partial cards': file('app/episodes_partials.pt', model),
        'report page': file('app/report.pt', report),
        'small template': string('<p class="${c}">${x}</p>', x=1, c='a&b'),
        'long text': string('<p>${x}</p>', x=long),
        'attributes': string(
            '<a tal:repeat="i items" href="/x/${i}" tal:attributes="class c; id i">x</a>', items=range(200), c='c'
        ),
        'compile': lambda: chameleon_rs.PageTemplate(source),
        'markdown, 5 KB': string('${markdown: x}', x=DOCUMENT),
        'async page': lambda: loop.run_until_complete(pages(4)),
        'async, awaited data': lambda: loop.run_until_complete(waits(20)),
    }
    return runs, {'compile': lambda: chameleon_rs.PageTemplate(source)(layout=layout, **model)}


def worker(only: str) -> None:
    results = {}
    runs, checks = scenarios()
    for name, run in runs.items():
        if only in name:
            output = str(checks.get(name, run)())
            digest = hashlib.sha256(output.encode()).hexdigest()
            timer = timeit.Timer(run)
            once = max(min(timer.repeat(3, 1)), 1e-7)
            number = max(1, round(SECONDS / once))
            results[name] = min(timer.repeat(REPEATS, number)) / number, digest, len(output)
    print(json.dumps(results))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('old', help='a venv, or its python: the build to compare with')
    parser.add_argument('new')
    parser.add_argument('--rounds', type=int, default=15)
    parser.add_argument('--tolerance', type=float, default=5.0, help='percent')
    parser.add_argument('--only', default='', help='scenarios with this in their name')
    args = parser.parse_args()

    def python(venv: str) -> str:
        path = Path(venv).absolute()
        return str(path / 'bin' / 'python' if path.is_dir() else path)

    builds = {'old': python(args.old), 'new': python(args.new)}
    about = 'import sys, chameleon_rs as c; print(sys.version.split()[0], "free-threaded" if "t" in sys.abiflags else "", c.__version__, c.__file__)'
    env = {k: v for k, v in os.environ.items() if not k.startswith(('CHAMELEON_', 'PYTHONPATH'))}
    for name, exe in builds.items():
        print(
            f'{name}: {subprocess.run([exe, "-c", about], check=True, capture_output=True, text=True, env=env).stdout.strip()}'
        )
    print(f'load before: {os.getloadavg()[0]:.1f}', flush=True)
    times: dict[str, list[dict[str, tuple[float, str, int]]]] = {'old': [], 'new': []}
    for n in range(args.rounds):
        # The one that goes first alternates too.
        for name in ('old', 'new') if n % 2 == 0 else ('new', 'old'):
            command = [builds[name], __file__, '--worker', args.only]
            done = subprocess.run(command, check=False, capture_output=True, text=True, env=env)
            if done.returncode:
                raise SystemExit(f'{name} failed:\n{done.stderr}')
            times[name].append(json.loads(done.stdout))
    print(f'load after: {os.getloadavg()[0]:.1f}')
    print(
        f'\n{args.rounds} rounds, microseconds per run\n{"":24}{"old":>10}{"new":>10}{"change":>9}   middle half of the rounds'
    )
    slower, different = [], []
    if not times['old'][0]:
        parser.error(f'no scenario has {args.only!r} in its name')
    for name in times['old'][0]:
        old, new = ([row[name][0] * 1e6 for row in times[k]] for k in ('old', 'new'))
        ratios = [(b / a - 1) * 100 for a, b in zip(old, new, strict=True)]
        change = statistics.median(ratios)
        low, _, high = statistics.quantiles(ratios, n=4) if len(ratios) > 1 else (change, change, change)
        flag = ''
        if len({tuple(row[name][1:]) for rows in times.values() for row in rows}) > 1 or not times['old'][0][name][2]:
            different.append(name)
            flag = '  DIFFERENT OUTPUT'
        if change > args.tolerance:
            slower.append(name)
            flag += '  SLOWER'
        print(
            f'{name:<24}{statistics.median(old):>10.2f}{statistics.median(new):>10.2f}{change:>+8.1f}%   {low:+.1f}% to {high:+.1f}%{flag}'
        )
    print(
        f'\n{len(slower)} scenarios more than {args.tolerance:g}% slower' + (f': {", ".join(slower)}' if slower else '')
    )
    if different:
        print(f'output differs or is empty: {", ".join(different)}')
    return 1 if slower or different else 0


if __name__ == '__main__':
    if sys.argv[1:2] == ['--worker']:
        sys.path.insert(0, str(BENCH))
        worker(sys.argv[2])
    else:
        raise SystemExit(main())
