"""What a render gives, described so that the two engines' can be compared."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

ADDRESS = re.compile(r'0x[0-9a-fA-F]+')
GENERATED = re.compile(r'__(backup_\w+?|cache)_\d+')


def canon(text: str) -> str:
    """`text` without what differs between the engines: object addresses and the package name."""
    return ADDRESS.sub('0x?', text).replace('chameleon_rs.', 'chameleon.')


def canon_ids(text: str) -> str:
    """`canon`, also without the id in a variable of the generated code: a name's backup, a
    switch's value."""
    return GENERATED.sub(r'__\1_?', canon(text))


def outcome_of(render: Callable[[], str], clean: Callable[[str], str] = canon) -> tuple[str, ...]:
    """What `render()` gives: its output, or its exception's type and whole message."""
    try:
        return ('ok', clean(render()))
    except Exception as e:  # noqa: BLE001 - comparing exceptions across engines
        return ('raise', type(e).__name__, clean(str(e)))


def brief_outcome(template_class: Any, source: str, /, **variables: Any) -> Any:
    """What a template gives: its output, or its exception's type and the first line of its message."""
    try:
        return template_class(source)(**variables)
    except Exception as e:  # noqa: BLE001 - comparing exceptions across engines
        return f'{type(e).__name__}: {str(e).splitlines()[0]}'
