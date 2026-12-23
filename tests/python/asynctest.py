"""Helpers for the tests of asynchronous renders."""

from __future__ import annotations

import asyncio
import gc
import warnings
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

LOOP = asyncio.new_event_loop()


def run(awaitable: Any) -> Any:
    return LOOP.run_until_complete(awaitable)


async def aw(value: Any) -> Any:
    await asyncio.sleep(0)
    return value


async def aw_raise(exc: BaseException) -> Any:
    await asyncio.sleep(0)
    raise exc


@contextmanager
def no_unawaited_coroutines() -> Generator[None]:
    """Fails if a coroutine made inside was never awaited (collected unawaited)."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        yield
        gc.collect()
    never = [w for w in caught if 'never awaited' in str(w.message)]
    assert not never, never
