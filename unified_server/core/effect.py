"""Effect execution and LIFO disposal primitives (Tier 1).

Implements ``execute()`` driving plain callbacks, async functions, sync
generators, and async generators, returning an optional cleanup inverse that is
prepended onto a fiber's disposable stack so teardown always runs in strict
LIFO order.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any, Callable, List, Optional

logger = logging.getLogger("unified_server.core.effect")


async def _close_sync_gen(gen: Any) -> None:
    try:
        try:
            next(gen)
        except StopIteration:
            return
        else:
            logger.warning("Effect generator yielded more than once; closing early")
    finally:
        gen.close()


async def _close_async_gen(agen: Any) -> None:
    try:
        try:
            await agen.__anext__()
        except StopAsyncIteration:
            return
        else:
            logger.warning("Async effect generator yielded more than once; closing early")
    finally:
        await agen.aclose()


async def execute(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Optional[Callable[[], Any]]:
    """Run an effect setup callable and return its cleanup inverse (if any).

    Supported forms of ``fn``:
      1. Sync function returning ``None`` or a cleanup callable (sync or async).
      2. Async function returning ``None`` or a cleanup callable (sync or async).
      3. Sync generator yielding once; code after ``yield`` runs as the inverse.
      4. Async generator yielding once; code after ``yield`` runs as the inverse.
    """
    if inspect.isasyncgenfunction(fn):
        agen = fn(*args, **kwargs)
        try:
            await agen.__anext__()
        except StopAsyncIteration:
            return None
        return lambda: _close_async_gen(agen)

    if inspect.isgeneratorfunction(fn):
        gen = fn(*args, **kwargs)
        try:
            next(gen)
        except StopIteration:
            return None
        return lambda: _close_sync_gen(gen)

    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        res = await res

    if inspect.isasyncgen(res):
        try:
            await res.__anext__()
        except StopAsyncIteration:
            return None
        return lambda: _close_async_gen(res)

    if inspect.isgenerator(res):
        try:
            next(res)
        except StopIteration:
            return None
        return lambda: _close_sync_gen(res)

    if callable(res):
        return res
    return None


async def dispose_all(disposables: List[Callable[[], Any]]) -> None:
    """Invoke and drain prepended disposables in strict LIFO order.

    ``ctx.effect`` prepends each inverse at index 0, so popping from index 0
    unwinds effects in exact reverse registration order. Every inverse is
    exception-isolated so one failure cannot leak subsequent resources.
    """
    while disposables:
        inv = disposables.pop(0)
        try:
            res = inv()
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception("Error while running effect disposal inverse %r", inv)
