"""Turns the views of the framework modules' tests into async views."""

from __future__ import annotations

import asyncio
import functools
import types
from collections.abc import Callable
from types import ModuleType
from typing import Any


def as_async(make_view: Callable[[ModuleType], Callable[..., Any]]) -> Callable[[ModuleType], Callable[..., Any]]:
    """The case with every view the decorator gets made an async view."""

    def make(fc: ModuleType) -> Callable[..., Any]:
        real = fc.template

        def template(*args: Any, **kwargs: Any) -> Any:
            if len(args) == 1 and callable(args[0]) and not kwargs:
                return real(async_copy(args[0]))
            decorator = real(*args, **kwargs)
            return lambda f: decorator(async_copy(f))

        proxy = types.SimpleNamespace(**{n: getattr(fc, n) for n in dir(fc) if not n.startswith('__')})
        proxy.template = template
        return make_view(proxy)  # ty: ignore[invalid-argument-type] - a stand-in module

    return make


def async_copy(f: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(f)
    async def view(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        value = f(*args, **kwargs)
        return await value if asyncio.iscoroutine(value) else value

    return view
