"""Installs the compat alias at interpreter startup, for processes that chameleon_compat_plugin does
not reach: zope-testrunner's (z3c.pt), and the workers of the multiprocessing pool that
pyramid_chameleon's precompile tests start, each a fresh interpreter (spawn on macOS, forkserver on
Linux)."""

import os

import chameleon_rs.compat

chameleon_rs.compat.install(integrations=os.environ.get('INTEGRATION_MODE', 'original') == 'builtin')
