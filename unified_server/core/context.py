"""First-class Context with @@store, @@isolate, @@intercept and descriptor guards (Tier 1)."""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from .effect import execute

if TYPE_CHECKING:
    from .fiber import Fiber, FiberState

logger = logging.getLogger("unified_server.core.context")

DEFAULT_REALM = "default"


class UndeclaredServiceError(RuntimeError):
    """Raised when a plugin accesses a service not declared in its inject spec."""


class InactiveFiberError(RuntimeError):
    """Raised when a callback accesses a service through an uncommitted/disposed fiber."""


@dataclass
class _ServiceEntry:
    value: Any
    provider_fiber: Optional["Fiber"]


class ServiceRef:
    """Descriptor implementing ``__get__`` for guarded typed service access on Context subclasses."""

    def __init__(self, name: str):
        self.name = name

    def __get__(self, instance: Optional["Context"], owner: Any = None) -> Any:
        if instance is None:
            return self
        return instance._guarded_get(self.name)


class Context:
    """Scoped capability context carrying @@store, @@isolate, and @@intercept slots."""

    def __init__(
        self,
        *,
        root: Optional["Context"] = None,
        fiber: Optional["Fiber"] = None,
        store: Optional[Dict[Tuple[str, str], _ServiceEntry]] = None,
        isolate: Optional[Dict[str, str]] = None,
        intercept: Optional[Dict[str, Tuple[Callable[[Any], Any], ...]]] = None,
        config: Optional[Dict[str, Any]] = None,
    ):
        self._root: Context = root if root is not None else self
        self._fiber: Optional["Fiber"] = fiber
        # @@store is shared across the entire context tree via the root
        self._store: Dict[Tuple[str, str], _ServiceEntry] = (
            self._root._store if root is not None else (store if store is not None else {})
        )
        # @@isolate maps service_name -> realm key
        self._isolate: Dict[str, str] = dict(isolate or {})
        # @@intercept maps service_name -> tuple of wrapper callables
        self._intercept: Dict[str, Tuple[Callable[[Any], Any], ...]] = {
            k: tuple(v) for k, v in (intercept or {}).items()
        }
        self._config: Dict[str, Any] = dict(config or {})
        # Watchers live on the root: (service_name, realm) -> list[Fiber]
        if root is None:
            self._watchers: Dict[Tuple[str, str], List["Fiber"]] = {}
            self._all_fibers: Dict[str, "Fiber"] = {}

    # ---- properties --------------------------------------------------------
    @property
    def root(self) -> "Context":
        return self._root

    @property
    def fiber(self) -> Optional["Fiber"]:
        return self._fiber

    @property
    def config(self) -> Dict[str, Any]:
        return self._config

    # ---- realm & interceptor derivation ------------------------------------
    def realm_of(self, name: str) -> str:
        return self._isolate.get(name, DEFAULT_REALM)

    def fork(
        self,
        *,
        fiber: Optional["Fiber"] = None,
        isolate: Optional[Dict[str, str]] = None,
        intercept: Optional[Dict[str, List[Callable[[Any], Any]]]] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> "Context":
        merged_iso = dict(self._isolate)
        if isolate:
            merged_iso.update(isolate)

        merged_int: Dict[str, Tuple[Callable[[Any], Any], ...]] = dict(self._intercept)
        if intercept:
            for key, fns in intercept.items():
                prev = merged_int.get(key, ())
                if callable(fns):
                    merged_int[key] = prev + (fns,)
                else:
                    merged_int[key] = prev + tuple(fns)

        return Context(
            root=self._root,
            fiber=fiber if fiber is not None else self._fiber,
            isolate=merged_iso,
            intercept=merged_int,
            config=config if config is not None else self._config,
        )

    def isolate(self, service_or_mapping: Any, realm: Optional[str] = None) -> "Context":
        """Return a derived Context isolating one or more services to a named realm."""
        if isinstance(service_or_mapping, dict):
            return self.fork(isolate=service_or_mapping)
        if not isinstance(service_or_mapping, str) or realm is None:
            raise TypeError("isolate expects (service_name, realm) or a dict mapping")
        return self.fork(isolate={service_or_mapping: realm})

    def intercept(self, service_name: str, wrapper: Callable[[Any], Any]) -> "Context":
        """Return a derived Context applying ``wrapper`` when ``service_name`` is resolved."""
        return self.fork(intercept={service_name: [wrapper]})

    # ---- service store (@@store) -------------------------------------------
    def has(self, name: str) -> bool:
        return (name, self.realm_of(name)) in self._store

    def get(self, name: str, default: Any = None) -> Any:
        """Resolve ``name`` through @@isolate and apply @@intercept wrappers."""
        realm = self.realm_of(name)
        entry = self._store.get((name, realm))
        if entry is None:
            return default
        value = entry.value
        for wrapper in self._intercept.get(name, ()):
            value = wrapper(value)
        return value

    def set(self, name: str, value: Any) -> Callable[[], Any]:
        """Publish ``value`` under ``(name, realm)`` bound to the owning fiber's LIFO disposal."""
        realm = self.realm_of(name)
        key = (name, realm)
        fiber = self._fiber
        self._store[key] = _ServiceEntry(value=value, provider_fiber=fiber)
        if fiber is not None:
            fiber._provided_keys.add(key)

        async def _remove() -> None:
            await self._root._drain_dependents(name, realm, exclude=fiber)
            cur = self._store.get(key)
            if cur is not None and cur.provider_fiber is fiber:
                self._store.pop(key, None)
            if fiber is not None:
                fiber._provided_keys.discard(key)
            await self._root._restart_optional_dependents(name, realm, exclude=fiber)

        if fiber is not None:
            fiber.add_disposable(_remove)
            # If the fiber is already ACTIVE (dynamic set after apply), notify immediately.
            from .fiber import FiberState
            if fiber.state is FiberState.ACTIVE:
                self._root._schedule_notify_added(name, realm)
        return _remove

    # ---- effect registration -----------------------------------------------
    async def effect(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Optional[Callable[[], Any]]:
        """Execute an effect setup and prepend its cleanup inverse onto the owning fiber."""
        inv = await execute(fn, *args, **kwargs)
        if inv is not None and self._fiber is not None:
            self._fiber.add_disposable(inv)
        return inv

    def on_dispose(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        """Register a cleanup callback directly onto the owning fiber's LIFO stack."""
        if self._fiber is not None:
            self._fiber.add_disposable(fn)
        return fn

    def spawn_task(self, coro_or_fn: Any, *, name: Optional[str] = None) -> asyncio.Task:
        """Spawn a background asyncio.Task automatically cancelled & awaited on disposal."""
        coro = coro_or_fn() if callable(coro_or_fn) else coro_or_fn
        task = asyncio.create_task(coro, name=name)

        async def _cancel() -> None:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        self.on_dispose(_cancel)
        return task

    # ---- plugin mounting ---------------------------------------------------
    def use(
        self,
        plugin: Any,
        config: Optional[Dict[str, Any]] = None,
        *,
        id: Optional[str] = None,
        isolate: Optional[Dict[str, str]] = None,
        intercept: Optional[Dict[str, List[Callable[[Any], Any]]]] = None,
    ) -> "Fiber":
        """Create and register a child Fiber attached to this Context."""
        from .fiber import Fiber, normalize_plugin

        spec = normalize_plugin(plugin)
        child_ctx = self.fork(isolate=isolate, intercept=intercept, config=config or {})
        fiber = Fiber(
            spec=spec,
            ctx=child_ctx,
            parent=self._fiber,
            fiber_id=id,
        )
        child_ctx._fiber = fiber
        if self._fiber is not None:
            self._fiber._children.append(fiber)
            self._fiber.add_disposable(fiber.stop)
        self._root._all_fibers[fiber.id] = fiber
        return fiber

    # ---- watcher & notification plumbing (on root) -------------------------
    def _register_watcher(self, name: str, realm: str, fiber: "Fiber") -> None:
        watchers = self._root._watchers.setdefault((name, realm), [])
        if fiber not in watchers:
            watchers.append(fiber)

    def _unregister_watcher(self, name: str, realm: str, fiber: "Fiber") -> None:
        watchers = self._root._watchers.get((name, realm))
        if watchers and fiber in watchers:
            watchers.remove(fiber)
            if not watchers:
                self._root._watchers.pop((name, realm), None)

    async def _drain_dependents(
        self,
        name: str,
        realm: str,
        *,
        exclude: Optional["Fiber"] = None,
    ) -> None:
        """Drain all active/loading dependent fibers watching (name, realm) before provider unloads."""
        from .fiber import FiberState

        watchers = list(self._root._watchers.get((name, realm), ()))
        for dep in watchers:
            if dep is exclude:
                continue
            if dep.state in (FiberState.ACTIVE, FiberState.LOADING):
                await dep.stop(keep_watching=True)

    async def _restart_optional_dependents(
        self,
        name: str,
        realm: str,
        *,
        exclude: Optional["Fiber"] = None,
    ) -> None:
        """Restart fibers that declared ``name`` optional after the service is removed."""
        from .fiber import FiberState

        watchers = list(self._root._watchers.get((name, realm), ()))
        for dep in watchers:
            if dep is exclude or dep.spec is None:
                continue
            if (
                dep.spec.inject.get(name) is False
                and dep._wanted
                and dep.state is FiberState.INACTIVE
                and dep._dependencies_ready()
            ):
                await dep.start()

    async def notify(self, name: str, realm: str) -> None:
        """Activate waiting fibers (or reload active optional-inject fibers) after publication."""
        from .fiber import FiberState

        watchers = list(self._root._watchers.get((name, realm), ()))
        for dep in watchers:
            if dep.state is FiberState.INACTIVE and dep._wanted:
                if dep._dependencies_ready():
                    await dep.start()
            elif dep.state is FiberState.ACTIVE and dep.spec.inject.get(name) is False:
                # Optional dependency appeared while dependent was running: reload cleanly
                await dep.reload()

    def _schedule_notify_added(self, name: str, realm: str) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.notify(name, realm))
        except RuntimeError:
            pass

    # ---- guarded attribute access (__getattr__) ----------------------------
    def _guarded_get(self, name: str) -> Any:
        from .fiber import FiberState

        fiber = self._fiber
        if fiber is not None and fiber.spec is not None:
            declared = (
                name in fiber.spec.inject
                or (name, self.realm_of(name)) in fiber._provided_keys
                or name in fiber.spec.provides
            )
            if not declared:
                raise UndeclaredServiceError(
                    f"Plugin {fiber.spec.name!r} accessed undeclared service {name!r}; "
                    f"declare it in inject={list(fiber.spec.inject.keys())}"
                )
            if fiber.state not in (FiberState.LOADING, FiberState.ACTIVE):
                raise InactiveFiberError(
                    f"Plugin {fiber.spec.name!r} accessed service {name!r} while fiber is "
                    f"{fiber.state.value!r} (committed={fiber.committed})"
                )
            if fiber.state is FiberState.ACTIVE and not fiber.committed:
                raise InactiveFiberError(
                    f"Plugin {fiber.spec.name!r} accessed service {name!r} before commit"
                )
        return self.get(name)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._guarded_get(name)
