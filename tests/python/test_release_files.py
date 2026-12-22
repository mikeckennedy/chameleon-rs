"""`scripts/release_files.py`, which decides what a release may upload: exactly the files of one
build, over nothing or over files of that same build."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

import release_files

VERSION = '9.8.7'


@pytest.fixture
def built(tmp_path: Path) -> Path:
    """What the build jobs upload: a folder each, with one file."""
    folder = tmp_path / 'built'
    for i, name in enumerate(release_files.expected(VERSION)):
        (folder / f'build-{i}').mkdir(parents=True)
        (folder / f'build-{i}' / name).write_text(name)
    return folder


def test_collect_and_verify(built: Path, tmp_path: Path) -> None:
    release, sums = tmp_path / 'release', tmp_path / 'SHA256SUMS'
    assert release_files.collect(built, release, sums, VERSION) == []
    assert len(list(release.iterdir())) == 25
    assert release_files.verify(release, sums, VERSION) == []
    text = sums.read_text()
    for changed in (text.replace('  ', ' *', 1), text + text.splitlines()[0] + '\n', text.replace('\n', '\r\n')):
        sums.write_bytes(changed.encode())
        assert release_files.verify(release, sums, VERSION) != []
    sums.write_text(text)
    (release / release_files.expected(VERSION)[3]).write_text('replaced')
    assert release_files.verify(release, sums, VERSION) != []


def test_collect_refuses_what_a_job_should_not_have_made(built: Path, tmp_path: Path) -> None:
    release, sums = tmp_path / 'release', tmp_path / 'SHA256SUMS'
    stray = built / 'build-1' / release_files.expected(VERSION)[2]
    stray.write_text('another job makes this one')
    assert 'one file' in release_files.collect(built, release, sums, VERSION)[0]
    (built / 'build-1' / release_files.expected(VERSION)[1]).unlink()
    problems = release_files.collect(built, release, sums, VERSION)
    assert problems == [f'missing: {release_files.expected(VERSION)[1]}']
    stray.unlink()
    stray.mkdir()
    assert 'one file' in release_files.collect(built, release, sums, VERSION)[0]
    assert not release.exists()


def test_an_upload_starts_over_nothing_or_over_its_own_files(built: Path, tmp_path: Path) -> None:
    release, sums = tmp_path / 'release', tmp_path / 'SHA256SUMS'
    release_files.collect(built, release, sums, VERSION)
    ours = {name: digest for digest, name in (line.split() for line in sums.read_text().splitlines())}
    some = dict(list(ours.items())[:4])
    old = {'chameleon_rs-9.8.70.tar.gz': 'x', 'chameleon_rs-9.8.6.tar.gz': 'x'}
    check = release_files.check_index
    assert check(sums, VERSION, old) == ([], 'new')
    assert check(sums, VERSION, {**old, **some}) == ([], 'resume')
    assert 'nothing to upload' in check(sums, VERSION, ours)[0][0]
    for other in ({next(iter(some)): 'another build'}, {f'chameleon_rs-{VERSION}-cp311-cp311-win_amd64.whl': 'x'}):
        problems, state = check(sums, VERSION, {**some, **other})
        assert (state, 'not from this build' in problems[0]) == ('', True)


def test_tag_and_changelog() -> None:
    assert release_files.check_tag('v9.8.7', VERSION) == []
    assert release_files.check_tag('v9.8.7rc1', VERSION) != []
    assert release_files.check_changelog('0.4.61') == []
    assert release_files.check_changelog(VERSION) != []
