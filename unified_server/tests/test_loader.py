"""Tier 2 Loader unit tests: Reconciler incremental diffing, cycles, overrides, and 3-phase HMR."""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import Context, FiberState
from loader import EntryConfig, HMRController, Reconciler


def _make_mem_module(name: str, apply_fn, *, inject=None, provides=()):
    mod = types.ModuleType(name)
    mod.NAME = name
    mod.INJECT = inject or {}
    mod.PROVIDES = tuple(provides)
    mod.apply = apply_fn
    return mod


def test_reconciler_incremental_diff_and_persistence(tmp_path):
    async def _run():
        calls = []

        def prov_apply(ctx, cfg):
            calls.append(("prov", cfg.get("tag")))
            ctx.set("p", cfg.get("tag"))

        def feat_apply(ctx, cfg):
            calls.append(("feat", ctx.p, cfg.get("mode")))

        mods = {
            "mem.prov": _make_mem_module("mem.prov", prov_apply, provides=("p",)),
            "mem.feat": _make_mem_module("mem.feat", feat_apply, inject={"p": True}),
        }

        root = Context()
        entries_yml = tmp_path / "entries.yml"
        rec = Reconciler(root, entries_path=entries_yml, module_loader=lambda u: mods[u])

        tree = [
            EntryConfig(id="e.prov", url="mem.prov", config={"tag": "a"}),
            EntryConfig(id="e.feat", url="mem.feat", config={"mode": 1}),
        ]
        actions1 = await rec.reconcile(tree)
        assert actions1 == {"e.prov": "started", "e.feat": "started"}
        assert calls == [("prov", "a"), ("feat", "a", 1)]

        # Change only feat config -> prov MUST be unchanged (no reload)
        tree2 = [
            EntryConfig(id="e.prov", url="mem.prov", config={"tag": "a"}),
            EntryConfig(id="e.feat", url="mem.feat", config={"mode": 2}),
        ]
        actions2 = await rec.reconcile(tree2)
        assert actions2 == {"e.prov": "unchanged", "e.feat": "reloaded_config"}
        assert calls == [("prov", "a"), ("feat", "a", 1), ("feat", "a", 2)]

        # Toggle feat disabled -> persisted to entries.yml
        await rec.toggle_entry("e.feat", disabled=True, persist=True)
        assert rec.get_fiber("e.feat").state is FiberState.INACTIVE
        assert entries_yml.is_file()

        # Re-apply overrides onto fresh base tree -> disabled flag survives restart
        merged = rec.apply_overrides(tree2)
        feat_merged = next(e for e in merged if e.id == "e.feat")
        assert feat_merged.disabled is True

        await rec.stop_all()

    asyncio.run(_run())


def test_reconciler_cycle_detection():
    async def _run():
        mods = {
            "cyc.a": _make_mem_module("cyc.a", lambda ctx, cfg: ctx.set("sa", 1), inject={"sb": True}, provides=("sa",)),
            "cyc.b": _make_mem_module("cyc.b", lambda ctx, cfg: ctx.set("sb", 1), inject={"sa": True}, provides=("sb",)),
        }
        root = Context()
        rec = Reconciler(root, module_loader=lambda u: mods[u])
        actions = await rec.reconcile([
            EntryConfig(id="a", url="cyc.a"),
            EntryConfig(id="b", url="cyc.b"),
        ])
        assert actions["a"] == "cycle_failed"
        assert actions["b"] == "cycle_failed"
        snap = {s["id"]: s for s in rec.snapshot()}
        assert "Circular dependency" in (snap["a"]["last_error"] or "")

    asyncio.run(_run())


def test_hmr_transactional_reload_and_syntax_error_rollback(tmp_path):
    async def _run():
        pkg = tmp_path / "tmp_plugins"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        plug_file = pkg / "greeter.py"

        plug_file.write_text(
            "NAME = 'greeter'\n"
            "PROVIDES = ('greeting',)\n"
            "def apply(ctx, cfg):\n"
            "    ctx.set('greeting', 'hello-v1')\n",
            encoding="utf-8",
        )

        sys.path.insert(0, str(tmp_path))
        try:
            root = Context()
            rec = Reconciler(root)
            hmr = HMRController(
                rec,
                root_dir=tmp_path,
                watch_dirs=[pkg],
                module_prefix="tmp_plugins",
                debounce_sec=0.0,
            )

            await rec.reconcile([EntryConfig(id="p.greeter", url="tmp_plugins.greeter")])
            assert root.get("greeting") == "hello-v1"

            # Valid edit -> hot-swaps to v2
            plug_file.write_text(
                "NAME = 'greeter'\n"
                "PROVIDES = ('greeting',)\n"
                "def apply(ctx, cfg):\n"
                "    ctx.set('greeting', 'hello-v2')\n",
                encoding="utf-8",
            )
            res_ok = await hmr.reload_paths([plug_file])
            assert res_ok["ok"] is True
            assert res_ok["rolled_back"] is False
            assert root.get("greeting") == "hello-v2"

            # Broken syntax edit -> rolls back cleanly to v2 and records last_error
            plug_file.write_text(
                "def apply(ctx, cfg:\n    broken syntax here\n",
                encoding="utf-8",
            )
            res_bad = await hmr.reload_paths([plug_file])
            assert res_bad["ok"] is False
            assert res_bad["rolled_back"] is True
            assert "SyntaxError" in (res_bad["error"] or "")
            # Previous healthy version MUST remain active
            assert root.get("greeting") == "hello-v2"
            snap = next(s for s in rec.snapshot() if s["id"] == "p.greeter")
            assert "HMR rolled back" in (snap["last_error"] or "")

            await rec.stop_all()
        finally:
            sys.path.remove(str(tmp_path))
            for m in list(sys.modules):
                if m == "tmp_plugins" or m.startswith("tmp_plugins."):
                    sys.modules.pop(m, None)

    asyncio.run(_run())
