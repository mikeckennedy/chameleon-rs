"""
Runs Chameleon's own test suite (vendored, unmodified, from malthe/chameleon at commit
71e32cc4d7598aa0fe7525062be835a2152659f7) against a selectable engine.

    CHAMELEON_ENGINE=python  -> the reference Chameleon (the baseline)
    CHAMELEON_ENGINE=rust    -> chameleon_rs, aliased in as the `chameleon` package

The tests import `chameleon.*`, so the Rust engine is tested by installing chameleon_rs's
compatibility package under that name before collection starts.

The Rust ratchet (expected_failures_rust.txt) is strict: a listed test that starts passing
fails the run, so the list always matches reality. The environmental failures are not strict,
because they depend on the machine: they fail on the maintainer's Mac and pass on CI runners.
"""

import os
import sys
import types
from pathlib import Path

import pytest

# Chameleon's settings are read from the environment when the engine is imported; a
# developer's shell (for example `CHAMELEON_EAGER=1`) must not change what the suite sees.
for _name in ('CHAMELEON_EAGER', 'CHAMELEON_DEBUG', 'CHAMELEON_CACHE', 'CHAMELEON_RELOAD'):
    os.environ.pop(_name, None)

ENGINE = os.environ.get('CHAMELEON_ENGINE', 'python')
HERE = Path(__file__).parent

if ENGINE == 'rust':
    from chameleon_rs import compat

    compat.install()
elif ENGINE != 'python':
    pytest.exit(f'Unknown CHAMELEON_ENGINE={ENGINE!r}; use "python" or "rust".', returncode=2)

try:
    # A name for Activity Monitor and `ps` (see bench/procname.py); `setproctitle` is a dev tool.
    import setproctitle

    setproctitle.setproctitle(f'chameleon-rs-upstream-{ENGINE}')
except ImportError:
    pass


def _alias_vendored_test_module() -> None:
    # Fixture 079 does `import:chameleon.tests.test_templates.Message` and the test's
    # translate() checks isinstance(msgid, Message). Point that dotted path at the vendored
    # module so both sides see the same class, without editing the fixture.
    import chameleon
    from chameleon_tests import test_templates

    tests_pkg = sys.modules.get('chameleon.tests')
    if tests_pkg is None:
        tests_pkg = types.ModuleType('chameleon.tests')
        sys.modules['chameleon.tests'] = tests_pkg
    chameleon.tests = tests_pkg  # ty: ignore[unresolved-attribute]
    tests_pkg.test_templates = test_templates  # ty: ignore[unresolved-attribute]
    sys.modules['chameleon.tests.test_templates'] = test_templates


_alias_vendored_test_module()


def _alias_vendored_test_resources() -> None:
    # Fixtures 081, 082 and 089 load `chameleon:tests/inputs/hello_world.pt`, a resource of the
    # package named `chameleon`, which stock Chameleon ships its tests in. Under the Rust
    # engine that package is chameleon_rs; as for the module alias above, resources of the
    # package `chameleon` are looked up in a directory whose `tests` is the vendored suite.
    import atexit
    import contextlib
    import shutil
    import tempfile

    import chameleon_rs.loader
    import chameleon_rs.template

    root = Path(tempfile.mkdtemp(prefix='chameleon-resources-'))
    (root / 'tests').symlink_to(HERE / 'chameleon_tests', target_is_directory=True)
    atexit.register(shutil.rmtree, root, ignore_errors=True)  # removes the link, not its target
    original = chameleon_rs.loader.import_package_resource

    @contextlib.contextmanager
    def import_package_resource(name):
        if name == 'chameleon':
            yield root
        else:
            with original(name) as path:
                yield path

    chameleon_rs.loader.import_package_resource = import_package_resource
    chameleon_rs.template.import_package_resource = import_package_resource


if ENGINE == 'rust':
    _alias_vendored_test_resources()

# Fail on the reference Chameleon too, in this environment; excluded from the compatibility
# score. See tests/upstream/README.md for why each one fails.
ENVIRONMENTAL_FAILURES = {
    'test_loader.py::LoadPageTests::test_load_egg',
    'test_loader.py::LoadPageTests::test_load_wheel',
    'test_loader.py::ZPTLoadPageTests::test_load_egg',
    'test_loader.py::ZPTLoadPageTests::test_load_wheel',
    'test_templates.py::TestTemplateFile::test_relative_is_expanded_to_cwd',
    'test_templates.py::TestZopePageTemplates::test_package_name_cook_check',
}


def _load_rust_expected_failures() -> dict[str, str]:
    """Reads expected_failures_rust.txt: `<test id>  # <reason>` per line."""
    failures = {}
    for line in (HERE / 'expected_failures_rust.txt').read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        test_id, sep, reason = line.partition('#')
        if not sep or not reason.strip():
            raise pytest.UsageError(f'expected_failures_rust.txt: every entry needs a "# reason": {line!r}')
        failures[test_id.strip()] = reason.strip()
    return failures


def pytest_collection_modifyitems(config, items):
    rust_failures = _load_rust_expected_failures() if ENGINE == 'rust' else {}
    for item in items:
        key = item.nodeid.split('chameleon_tests/', 1)[-1]
        if key in ENVIRONMENTAL_FAILURES:
            item.add_marker(pytest.mark.xfail(reason='fails on reference Chameleon in some environments', strict=False))
        elif key in rust_failures:
            item.add_marker(pytest.mark.xfail(reason=rust_failures[key], strict=True))


def pytest_report_header(config):
    import chameleon

    return f'chameleon engine: {ENGINE} ({chameleon.__file__})'
