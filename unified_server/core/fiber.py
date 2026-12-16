"""5-state inertial Fiber lifecycle and PluginSpec normalization (Tier 1)."""
from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .effect import dispose_all, execute

if TYPE_CHECKING:
    from .context import Context

logger = logging.getLogger("unified_server.core.fiber")


class FiberState(str, Enum):
    INACTIVE = "inactive"
    LOADING = "loading"
    ACTIVE = "active"
    UNLOADING = "unloading"
    FAILED = "failed"


def _normalize_inject(raw: Any) -> Dict[str, bool]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k): bool(v) for k, v in raw.items()}
    if isinstance(raw, (list, tuple, set)):
        return {str(k): True for k in raw}
    raise TypeError(f"Unsupported inject specification: {raw!r}")


@dataclass
class PluginSpec:
    name: str
    apply: Callable[..., Any]
    inject: Dict[str, bool] = field(default_factory=dict)
    provides: Tuple[str, ...] = ()
    reusable: bool = False


def normalize_plugin(plugin: Any) -> PluginSpec:
    """Accept a PluginSpec, a plugin module, a class, or a plain callable."""
    if isinstance(plugin, PluginSpec):
        return plugin

    # Module or object with apply()
    if hasattr(plugin, "apply") and callable(getattr(plugin, "apply")):
        name = (
            getattr(plugin, "NAME", None)
            or getattr(plugin, "name", None)
            or getattr(plugin, "__name__", "anonymous")
        )
        inject = _normalize_inject(
            getattr(plugin, "INJECT", None)
            if hasattr(plugin, "INJECT")
            else getattr(plugin, "inject", None)
        )
        provides_raw = (
            getattr(plugin, "PROVIDES", None)
            if hasattr(plugin, "PROVIDES")
            else getattr(plugin, "provides", ())
        )
        provides = tuple(provides_raw or ())
        reusable = bool(
            getattr(plugin, "REUSABLE", getattr(plugin, "reusable", False))
        )
        return PluginSpec(
            name=str(name),
            apply=getattr(plugin, "apply"),
            inject=inject,
            provides=provides,
            reusable=reusable,
        )

    if callable(plugin):
        name = getattr(plugin, "__name__", "anonymous")
        inject = _normalize_inject(getattr(plugin, "inject", None))
        provides = tuple(getattr(plugin, "provides", ()) or ())
        reusable = bool(getattr(plugin, "reusable", False))
        return PluginSpec(
            name=str(name),
            apply=plugin,
            inject=inject,
            provides=provides,
            reusable=reusable,
        )

    raise TypeError(f"Object is not a valid plugin (missing apply): {plugin!r}")


class Fiber:
    """Inertial 5-state lifecycle controller for a mounted plugin."""

    def __init__(
        self,
        *,
        spec: Optional[PluginSpec],
        ctx: "Context",
        parent: Optional["Fiber"] = None,
        fiber_id: Optional[str] = None,
    ):
        self.id: str = fiber_id or f"{spec.name if spec else 'root'}:{uuid.uuid4().hex[:8]}"
        self.spec: Optional[PluginSpec] = spec
        self.ctx: "Context" = ctx
        self.parent: Optional["Fiber"] = parent

        self.state: FiberState = FiberState.INACTIVE
        self.committed: bool = False
        self.last_error: Optional[str] = None

        self._disposables: List[Callable[[], Any]] = []
        self._children: List["Fiber"] = []
        self._provided_keys: Set[Tuple[str, str]] = set()
        self._wanted: bool = False
        # Serialized inertial transition queue (prevents interleaved LOADING/UNLOADING)
        self._inertia: Optional[asyncio.Task] = None

    # ---- disposable management ---------------------------------------------
    def add_disposable(self, inv: Callable[[], Any]) -> None:
        """Prepend inverse onto stack so teardown always runs LIFO."""
        self._disposables.insert(0, inv)

    # ---- dependency resolution ---------------------------------------------
    def _dependencies_ready(self) -> bool:
        if self.spec is None:
            return True
        for name, required in self.spec.inject.items():
            if required and not self.ctx.has(name):
                return False
        return True

    def _watch_dependencies(self) -> None:
        if self.spec is None:
            return
        for name in self.spec.inject:
            self.ctx.root._register_watcher(name, self.ctx.realm_of(name), self)

    def _unwatch_dependencies(self) -> None:
        if self.spec is None:
            return
        for name in self.spec.inject:
            self.ctx.root._unregister_watcher(name, self.ctx.realm_of(name), self)

    # ---- inertial scheduler ------------------------------------------------
    def _enqueue(self, coro_fn: Callable[[], Any]) -> asyncio.Task:
        prev = self._inertia

        async def _runner() -> Any:
            if prev is not None and not prev.done():
                try:
                    await prev
                except Exception:
                    pass
            return await coro_fn()

        task = asyncio.create_task(_runner())
        self._inertia = task
        return task

    # ---- public transitions ------------------------------------------------
    async def start(self) -> FiberState:
        """Transition INACTIVE/FAILED -> LOADING -> ACTIVE once dependencies are ready."""
        return await self._enqueue(self._do_start)

    async def stop(self, *, keep_watching: bool = False) -> FiberState:
        """Transition ACTIVE/LOADING -> UNLOADING -> INACTIVE (draining dependents first)."""
        return await self._enqueue(lambda: self._do_stop(keep_watching=keep_watching))

    async def reload(
        self,
        *,
        new_spec: Optional[PluginSpec] = None,
        new_config: Optional[Dict[str, Any]] = None,
    ) -> FiberState:
        """Atomically stop, optionally swap spec/config, and restart."""
        async def _do() -> FiberState:
            await self._do_stop(keep_watching=False)
            if new_spec is not None:
                self.spec = new_spec
            if new_config is not None:
                self.ctx._config = dict(new_config)
            return await self._do_start()

        return await self._enqueue(_do)

    # ---- internal transition implementations -------------------------------
    async def _do_start(self) -> FiberState:
        if self.state is FiberState.ACTIVE:
            return self.state

        self._wanted = True
        self._watch_dependencies()

        if not self._dependencies_ready():
            self.state = FiberState.INACTIVE
            self.committed = False
            return self.state

        self.state = FiberState.LOADING
        self.committed = False
        self.last_error = None

        try:
            if self.spec is not None:
                sig = inspect.signature(self.spec.apply)
                params = list(sig.parameters.values())
                if len(params) >= 2:
                    inv = await execute(self.spec.apply, self.ctx, self.ctx.config)
                elif len(params) == 1:
                    inv = await execute(self.spec.apply, self.ctx)
                else:
                    inv = await execute(self.spec.apply)
                if inv is not None:
                    self.add_disposable(inv)

            self.state = FiberState.ACTIVE
            self.committed = True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("Fiber %s failed during LOADING", self.id)
            self.state = FiberState.UNLOADING
            self.committed = False
            await self._drain_own_provided()
            await dispose_all(self._disposables)
            self._children.clear()
            self.state = FiberState.FAILED
            return self.state

        # Notify dependents waiting on any services we just provided
        for name, realm in list(self._provided_keys):
            await self.ctx.root.notify(name, realm)

        return self.state

    async def _drain_own_provided(self) -> None:
        for name, realm in list(self._provided_keys):
            await self.ctx.root._drain_dependents(name, realm, exclude=self)

    async def _do_stop(self, *, keep_watching: bool = False) -> FiberState:
        if not keep_watching:
            self._wanted = False
            self._unwatch_dependencies()

        if self.state in (FiberState.INACTIVE, FiberState.FAILED) and not self._disposables:
            self.committed = False
            if self.state is FiberState.FAILED and not keep_watching:
                self.state = FiberState.INACTIVE
            return self.state

        self.state = FiberState.UNLOADING
        self.committed = False

        # Drain dependents BEFORE running our own disposables so providers stay intact during drain
        await self._drain_own_provided()
        await dispose_all(self._disposables)
        self._children.clear()
        self._provided_keys.clear()
        self.state = FiberState.INACTIVE
        return self.state
