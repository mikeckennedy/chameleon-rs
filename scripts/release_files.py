"""The files a release is made of, for the release workflows (plans/03-release-1.0.md) and for checking them by hand.

    python3 scripts/release_files.py version                    # workspace.package.version from Cargo.toml
    python3 scripts/release_files.py changelog VERSION          # CHANGELOG.md has a dated entry for VERSION
    python3 scripts/release_files.py expected VERSION           # the 25 file names, one per line
    python3 scripts/release_files.py collect BUILT DIR SUMS VERSION  # one file per build job, moved to DIR; write SUMS
    python3 scripts/release_files.py verify DIR SUMS VERSION    # DIR holds exactly those files, as SUMS says
    python3 scripts/release_files.py tag TAG VERSION            # TAG is exactly v + VERSION
    python3 scripts/release_files.py index SUMS VERSION [--index URL]
        # what the index has of VERSION: prints new (nothing), or resume (some of SUMS's very files); else fails

A release is the sdist and a wheel for each of six Pythons on four platforms. The names are those 0.4.61
shipped with; a build that comes out with any other name (a new macOS deployment target, a manylinux tag
that moved) fails `collect`, so the change is a decision and not a surprise on PyPI.

Standard library only, Python 3.11 or later (the runners' system Python).
"""

import argparse
import hashlib
import json
import re
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = 'chameleon-rs'
PYPI = 'https://pypi.org'
PYTHONS = ('cp312-cp312', 'cp313-cp313', 'cp314-cp314', 'cp314-cp314t', 'cp315-cp315', 'cp315-cp315t')
PLATFORMS = ('macosx_11_0_arm64', 'manylinux_2_28_aarch64', 'manylinux_2_28_x86_64', 'win_amd64')


def version() -> str:
    with open(ROOT / 'Cargo.toml', 'rb') as f:
        return tomllib.load(f)['workspace']['package']['version']


def expected(ver: str) -> list[str]:
    wheels = [f'chameleon_rs-{ver}-{py}-{plat}.whl' for plat in PLATFORMS for py in PYTHONS]
    return sorted([f'chameleon_rs-{ver}.tar.gz', *wheels])


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def same_names(directory: Path, ver: str) -> list[str]:
    """The problems with DIR's names: anything missing from the expected list, and anything extra."""
    found = {p.name for p in directory.iterdir() if p.is_file()} | {
        f'{p.name}/' for p in directory.iterdir() if p.is_dir()
    }
    want = set(expected(ver))
    return [f'missing: {n}' for n in sorted(want - found)] + [f'unexpected: {n}' for n in sorted(found - want)]


def sums_text(directory: Path, ver: str) -> str:
    """The format `sha256sum -c` reads: digest, two spaces, name."""
    return ''.join(f'{sha256(directory / n)}  {n}\n' for n in expected(ver))


def check_changelog(ver: str) -> list[str]:
    text = (ROOT / 'CHANGELOG.md').read_text()
    if re.search(rf'^## \[{re.escape(ver)}\] - \d{{4}}-\d{{2}}-\d{{2}}$', text, re.MULTILINE):
        return []
    return [f'CHANGELOG.md has no "## [{ver}] - YYYY-MM-DD" entry']


def check_tag(tag: str, ver: str) -> list[str]:
    if tag == f'v{ver}':
        return []
    return [f'the tag {tag!r} is not v{ver}, the version in Cargo.toml at this commit']


def index_files(index: str) -> dict[str, str]:
    """Every file the index lists for the project, name -> sha256, from its JSON simple API (PEP 691), as pip sees it.

    PyPI's CDN purges this page on upload, usually within seconds but with no promise; the no-cache header is a
    request the CDN may ignore. The real backstop against a stale answer is in the workflow: an upload skips existing
    files only when this found some or when it finishes an earlier attempt, so PyPI itself refuses the first other one."""
    request = urllib.request.Request(
        f'{index}/simple/{PROJECT}/',
        headers={'Accept': 'application/vnd.pypi.simple.v1+json', 'Cache-Control': 'no-cache'},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return {f['filename']: f['hashes'].get('sha256', '') for f in json.load(response)['files']}
    except urllib.error.HTTPError as e:
        # No project yet: possible on TestPyPI or another index, never on PyPI, where the project exists, so a
        # 404 there is an anomaly and fails closed.
        if e.code == 404 and index != PYPI:
            return {}
        raise


def check_index(sums: Path, ver: str, there: dict[str, str]) -> tuple[list[str], str]:
    """What the index (`there`) already has of VERSION, against the build's sums. Nothing: a new upload. Some of these
    very files: an upload that stopped partway, to finish. Anything else would mix two builds in one release."""
    build = {name: digest for digest, name in (line.split() for line in sums.read_text().splitlines())}
    mine = {
        n: digest
        for n, digest in there.items()
        if n == f'chameleon_rs-{ver}.tar.gz' or n.startswith(f'chameleon_rs-{ver}-')
    }
    other = [n for n in sorted(mine) if build.get(n) != mine[n]]
    if other:
        what = f'{len(other)} file(s) of {ver} that are not from this build, e.g. {other[0]}'
        return [f'the index already has {what}: this version is spent, release the next number'], ''
    if len(mine) == len(build):
        return [f'the index already has all {len(mine)} files of {ver}: there is nothing to upload'], ''
    return [], 'resume' if mine else 'new'


def collect(built: Path, directory: Path, sums: Path, ver: str) -> list[str]:
    """BUILT has a folder per build job, with the one file that job made. Merging them blindly would let a job's stray
    file replace another platform's."""
    files = []
    for job in sorted(built.iterdir()):
        inside = sorted(job.iterdir()) if job.is_dir() else []
        if len(inside) != 1 or not inside[0].is_file():
            return [f'{job.name} should hold one file, not {[p.name for p in inside]}']
        files += inside
    if sorted(p.name for p in files) != expected(ver):
        names = {p.name for p in files}
        problems = [f'missing: {n}' for n in expected(ver) if n not in names]
        problems += [f'unexpected: {n}' for n in sorted(names - set(expected(ver)))]
        return problems or ['two jobs made a file of the same name']
    directory.mkdir()
    for path in files:
        path.rename(directory / path.name)
    sums.write_text(sums_text(directory, ver))
    return []


def verify(directory: Path, sums: Path, ver: str) -> list[str]:
    if problems := same_names(directory, ver):
        return problems
    # Exactly the text `collect` writes, so nothing here reads a line differently from sha256sum.
    if sums.read_bytes() == sums_text(directory, ver).encode():
        return []
    return [f'{sums} is not what these files give:\n{sums_text(directory, ver)}']


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('version')
    commands.add_parser('changelog').add_argument('version')
    commands.add_parser('expected').add_argument('version')
    for name in ('collect', 'verify'):
        sub = commands.add_parser(name)
        if name == 'collect':
            sub.add_argument('built', type=Path)
        sub.add_argument('directory', type=Path)
        sub.add_argument('sums', type=Path)
        sub.add_argument('version')
    tag = commands.add_parser('tag')
    tag.add_argument('tag')
    tag.add_argument('version')
    index = commands.add_parser('index')
    index.add_argument('sums', type=Path)
    index.add_argument('version')
    index.add_argument('--index', default=PYPI, help=f'default {PYPI}; https://test.pypi.org for TestPyPI')
    args = parser.parse_args(argv)

    if args.command == 'version':
        print(version())
        return 0
    if args.command == 'expected':
        print('\n'.join(expected(args.version)))
        return 0
    if args.command == 'changelog':
        problems = check_changelog(args.version)
    elif args.command == 'tag':
        problems = check_tag(args.tag, args.version)
    elif args.command == 'index':
        problems, state = check_index(args.sums, args.version, index_files(args.index.rstrip('/')))
        if state:
            print(state)
            return 0
    elif args.command == 'collect':
        problems = collect(args.built, args.directory, args.sums, args.version)
    else:
        problems = verify(args.directory, args.sums, args.version)
    for problem in problems:
        print(f'{args.command}: {problem}', file=sys.stderr)
    if not problems:
        print(f'{args.command}: ok')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
