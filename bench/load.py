"""
The release's load check: `load_app.py` on Granian under `wrk`, one build after another, in turns.

    python3 bench/load.py old=VENV new=VENV [chameleon=VENV] [--rounds 4] [--seconds 6]

Each venv has the build to test, `quart`, `granian` and `bench/pgo-requirements.txt`. The one named
`chameleon` renders with stock Chameleon, so it says what the right answer is; it needs
`chameleon-flask` too, and still a build of chameleon_rs, which the page's data modules import.

Prints requests per second, the 50th and 99th percentile latency per route and peak memory, as
medians over the rounds. Exit status 1: the wrong status under load, builds that answer differently,
or `new` more than `--tolerance` percent behind `old` in throughput or p99.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROUTES = {'/page': 200, '/awaited': 200, '/sync': 200, '/fragment/7': 200, '/error': 500}
UNITS = {'us': 0.001, 'ms': 1.0, 's': 1000.0}


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def measure(url: str, seconds: int, connections: int, status: int) -> tuple[float, float, float]:
    """(requests per second, p50 ms, p99 ms)"""
    command = ['wrk', '-t2', f'-c{connections}', f'-d{seconds}s', '--latency', url]
    out = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    errors = re.search(r'Non-2xx or 3xx responses: (\d+)', out)
    requests = re.search(r'(\d+) requests in', out)
    wanted = 0 if status == 200 else int(requests[1]) if requests else -1
    if 'Socket errors' in out or (int(errors[1]) if errors else 0) != wanted:
        raise SystemExit(f'{url}: unexpected responses\n{out}')
    rate = re.search(r'Requests/sec:\s+([\d.]+)', out)
    p50, p99 = (re.search(rf'{p}%\s+([\d.]+)(us|ms|s)\b', out) for p in (50, 99))
    if not (rate and p50 and p99):
        raise SystemExit(f'{url}: no figures in\n{out}')
    return float(rate[1]), float(p50[1]) * UNITS[p50[2]], float(p99[1]) * UNITS[p99[2]]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('builds', nargs='+', help='name=venv')
    parser.add_argument('--rounds', type=int, default=4)
    parser.add_argument('--seconds', type=int, default=6)
    parser.add_argument('--connections', type=int, default=16)
    parser.add_argument('--tolerance', type=float, default=5)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    builds = {name: Path(venv).absolute() for name, _, venv in (b.partition('=') for b in args.builds)}
    if not {'old', 'new'} <= set(builds):
        parser.error('the builds to compare must be named old and new')
    base = f'http://127.0.0.1:{args.port}'
    figures: dict[tuple[str, str], list[tuple[float, float, float]]] = {}
    memory: dict[str, list[int]] = {name: [] for name in builds}
    bodies: dict[str, dict[str, str]] = {route: {} for route in ROUTES}
    print(f'load before: {os.getloadavg()[0]:.1f}', flush=True)
    for n in range(args.rounds):
        for name in list(builds) if n % 2 == 0 else reversed(builds):
            env = {k: v for k, v in os.environ.items() if not k.startswith(('CHAMELEON_', 'PYTHONPATH'))}
            env |= {'ENGINE': name, 'PYTHONPATH': str(BENCH)}
            command = [str(builds[name] / 'bin' / 'granian'), '--interface', 'asgi', '--runtime-mode', 'st']
            command += ['--loop', 'asyncio', '--workers', '1', '--port', str(args.port), '--no-ws', 'load_app:app']
            with tempfile.TemporaryFile() as log:
                server = subprocess.Popen(command, env=env, stdout=log, stderr=log, start_new_session=True)
                try:
                    for _ in range(100):
                        try:
                            answered = json.loads(get(f'{base}/memory')[1])
                            break
                        except OSError:
                            time.sleep(0.1)
                    else:
                        log.seek(0)
                        raise SystemExit(f'{name} did not start:\n{log.read().decode()[-3000:]}')
                    if not Path(answered['build']).resolve().is_relative_to(builds[name].resolve()):
                        raise SystemExit(f'port {args.port} is served by {answered}, not by {name}')
                    for route, status in ROUTES.items():
                        got, body = get(base + route)
                        if got != status:
                            log.seek(0)
                            raise SystemExit(f'{name} {route}: status {got}\n{log.read().decode()[-3000:]}')
                        bodies[route][name] = body
                        measure(base + route, 1, args.connections, status)  # warm
                        figures.setdefault((route, name), []).append(
                            measure(base + route, args.seconds, args.connections, status)
                        )
                        if get(base + route) != (status, body):
                            raise SystemExit(f'{name} {route}: answers differently after the load')
                    memory[name].append(json.loads(get(f'{base}/memory')[1])['kib'] // 1024)
                finally:
                    if server.poll() is None:
                        os.killpg(server.pid, signal.SIGTERM)
                    server.wait(20)
    print(f'load after: {os.getloadavg()[0]:.1f}')
    problems = [f'{route}: the builds answer differently' for route, by in bodies.items() if len(set(by.values())) > 1]
    print(f'\n{args.rounds} rounds of {args.seconds} s, {args.connections} connections\n')
    print(f'{"route":<14}{"build":<12}{"requests/s":>11}{"p50 ms":>9}{"p99 ms":>9}')
    for route in ROUTES:
        medians = {
            name: [statistics.median(column) for column in zip(*figures[route, name], strict=True)] for name in builds
        }
        by = [(b / a - 1) * 100 for a, b in zip(medians['old'], medians['new'], strict=True)]
        change = f'   {by[0]:+.1f}% requests, {by[2]:+.1f}% p99'
        if by[0] < -args.tolerance or by[2] > args.tolerance:
            problems.append(f'{route}:{change}')
        for name, (rate, p50, p99) in medians.items():
            print(f'{route:<14}{name:<12}{rate:>11.0f}{p50:>9.2f}{p99:>9.2f}{change if name == "new" else ""}')
    print('\npeak memory, MiB: ' + ', '.join(f'{name} {statistics.median(m):.0f}' for name, m in memory.items()))
    print('\n'.join(['', 'FAILED', *problems]) if problems else '\npassed')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
