"""Test-wide setup. Both engines read their `CHAMELEON_*` settings from the environment when they are
imported, so a developer's shell could change what the tests see: the settings are cleared before
anything imports either engine. A test that needs one sets it in a subprocess."""

import os

for _name in ('CHAMELEON_EAGER', 'CHAMELEON_DEBUG', 'CHAMELEON_CACHE', 'CHAMELEON_RELOAD'):
    os.environ.pop(_name, None)


import pytest


def name_process(title: str) -> None:
    """Names this process for Activity Monitor and `ps`, where the dev tool `setproctitle` is installed."""
    try:
        import setproctitle
    except ImportError:
        return
    setproctitle.setproctitle(title)


@pytest.fixture(autouse=True, scope='module')
def process_title(request):
    module = request.module.__name__.rpartition('.')[2]
    role = 'race' if module == 'test_threads' else 'fuzz' if module.endswith('_fuzz') else 'test'
    name_process(f'chameleon-rs-{role}')


@pytest.fixture
def configured(tmp_path):
    """`tmp_path`, configured as the template folder for the test."""
    import chameleon_rs
    import chameleon_rs._settings

    chameleon_rs.configure(template_folder=str(tmp_path))
    yield tmp_path
    chameleon_rs._settings.clear()


@pytest.fixture(autouse=True)
def slot_error_sites_like_chameleon(request):
    """Errors through slot bodies recorded as Chameleon records them, so the differential tests
    compare whole error messages. chameleon_rs's default records the slot body's own failing
    expression and drops the stale one Chameleon adds (malthe/chameleon#447); tests of that
    default are marked `own_slot_error_sites`."""
    from chameleon_rs._native import _testing

    previous = _testing.set_slot_error_sites_like_chameleon('own_slot_error_sites' not in request.keywords)
    yield
    _testing.set_slot_error_sites_like_chameleon(previous)
