"""Runs code in an interpreter of its own: for settings read at import, and for crashes that would
take the tests down with them."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap


def run_python(code: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Runs `code` with `args` in `sys.argv`. Of the `CHAMELEON_*` settings it sees only those in `env`."""
    environ = {k: v for k, v in os.environ.items() if not k.upper().startswith('CHAMELEON_')}
    environ.update(env)
    return subprocess.run(
        [sys.executable, '-c', textwrap.dedent(code), *args],
        capture_output=True,
        text=True,
        env=environ,
        check=False,
        timeout=300,
    )
