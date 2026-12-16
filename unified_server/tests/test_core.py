"""Tier 1 Core Runtime unit tests: effect, Context, ServiceRef, and 5-state Fiber."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import (
    Context,
    FiberState,
    InactiveFiberError,
    PluginSpec,
    ServiceRef,
    UndeclaredServiceError,
    dispose_all,
    execute,
)


def test_execute_and_lifo_disposal():
    async def _run():
        events = []

        def sync_eff():
            events.append("sync_start")
            return lambda: events.append("sync_end")

        async def async_eff():
            events.append("async_start")
            async def _cleanup():
                events.append("async_end")
            return _cleanup

        def gen_eff():
            events.append("gen_start")
            yield
            events.append("gen_end")

        async def agen_eff():
            events.append("agen_start")
            yield
            events.append("agen_end")

        def failing_cleanup():
            events.append("fail_cleanup")
            raise RuntimeError("boom during cleanup")

        disposables = []
        for fn in (sync_eff, async_eff, gen_eff, agen_eff):
            inv = await execute(fn)
            assert inv is not None
            disposables.insert(0, inv)
        # Insert a failing cleanup in the middle to verify exception isolation
        disposables.insert(2, failing_cleanup)

        await dispose_all(disposables)
        assert disposables == []
        assert events == [
            "sync_start",
            "async_start",
            "gen_start",
            "agen_start",
            "agen_end",
            "gen_end",
            "fail_cleanup",
            "async_end",
            "sync_end",
        ]

    asyncio.run(_run())


def test_context_isolate_intercept_and_guards():
    async def _run():
        root = Context()
        seen = {}

        def prod_provider(ctx, _cfg):
            ctx.set("db", {"env": "prod", "val": 10})

        def staging_provider(ctx, _cfg):
            ctx.set("db", {"env": "staging", "val": 99})

        def consumer(ctx, _cfg):
            seen["db"] = ctx.db
            # Undeclared access must raise UndeclaredServiceError
            with pytest.raises(UndeclaredServiceError):
                _ = ctx.secret_service

        p_prod = root.use(PluginSpec(name="prod_db", apply=prod_provider, provides=("db",)))
        p_stag = root.use(
            PluginSpec(name="stag_db", apply=staging_provider, provides=("db",)),
            isolate={"db": "staging"},
        )
        c_stag = root.use(
            PluginSpec(name="consumer", apply=consumer, inject={"db": True}),
            isolate={"db": "staging"},
            intercept={"db": [lambda d: {**d, "wrapped": True}]},
        )

        await p_prod.start()
        await p_stag.start()
        await c_stag.start()

        assert seen["db"] == {"env": "staging", "val": 99, "wrapped": True}
        assert root.get("db") == {"env": "prod", "val": 10}

        # ServiceRef descriptor check while ACTIVE vs after stop
        ref = ServiceRef("db")
        assert ref.__get__(c_stag.ctx) == {"env": "staging", "val": 99, "wrapped": True}

        await c_stag.stop()
        assert c_stag.state is FiberState.INACTIVE
        assert c_stag.committed is False
        with pytest.raises(InactiveFiberError):
            _ = c_stag.ctx.db

    asyncio.run(_run())


def test_fiber_dependent_drainage_and_reactivation():
    async def _run():
        root = Context()
        log = []

        def provider_apply(ctx, cfg):
            ver = cfg.get("ver", 1)
            log.append(f"provider:start:{ver}")
            ctx.set("svc", f"v{ver}")
            ctx.on_dispose(lambda: log.append(f"provider:stop:{ver}"))

        def dependent_apply(ctx, _cfg):
            val = ctx.svc
            log.append(f"dep:start:{val}")
            ctx.on_dispose(lambda: log.append(f"dep:stop:{val}"))

        # Start dependent BEFORE provider -> waits INACTIVE
        dep = root.use(PluginSpec(name="dep", apply=dependent_apply, inject={"svc": True}))
        prov = root.use(PluginSpec(name="prov", apply=provider_apply, provides=("svc",)), config={"ver": 1})

        assert await dep.start() is FiberState.INACTIVE
        assert await prov.start() is FiberState.ACTIVE
        assert dep.state is FiberState.ACTIVE

        # Reload provider -> dependent MUST drain before provider stops, then re-activate on v2
        await prov.reload(new_config={"ver": 2})
        assert prov.state is FiberState.ACTIVE
        assert dep.state is FiberState.ACTIVE

        assert log == [
            "provider:start:1",
            "dep:start:v1",
            "dep:stop:v1",
            "provider:stop:1",
            "provider:start:2",
            "dep:start:v2",
        ]

        await prov.stop()
        assert dep.state is FiberState.INACTIVE

    asyncio.run(_run())


def test_optional_dependency_toggle_and_inertial_serialization():
    async def _run():
        root = Context()
        seen_opt = []

        def opt_provider(ctx, _cfg):
            ctx.set("opt", "enabled")

        def worker_plugin(ctx, _cfg):
            seen_opt.append(ctx.opt)

        worker = root.use(PluginSpec(name="worker", apply=worker_plugin, inject={"opt": False}))
        prov = root.use(PluginSpec(name="opt_prov", apply=opt_provider, provides=("opt",)))

        await worker.start()
        assert worker.state is FiberState.ACTIVE
        assert seen_opt == [None]

        # When optional provider starts, worker reloads with "enabled"
        await prov.start()
        assert worker.state is FiberState.ACTIVE
        assert seen_opt == [None, "enabled"]

        # When optional provider stops, worker restarts with None instead of staying INACTIVE
        await prov.stop()
        assert worker.state is FiberState.ACTIVE
        assert seen_opt == [None, "enabled", None]

        # Concurrent reloads serialize cleanly via fiber.inertia
        results = await asyncio.gather(
            worker.reload(),
            worker.reload(),
            worker.reload(),
        )
        assert all(s is FiberState.ACTIVE for s in results)

    asyncio.run(_run())


def test_failed_fiber_unwinds_partial_effects():
    async def _run():
        root = Context()
        cleaned = []

        def broken_plugin(ctx, _cfg):
            ctx.on_dispose(lambda: cleaned.append("partial_resource"))
            raise ValueError("init exploded")

        fiber = root.use(PluginSpec(name="broken", apply=broken_plugin))
        state = await fiber.start()
        assert state is FiberState.FAILED
        assert fiber.committed is False
        assert "ValueError: init exploded" in (fiber.last_error or "")
        assert cleaned == ["partial_resource"]

    asyncio.run(_run())
