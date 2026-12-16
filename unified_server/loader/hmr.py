"""3-Phase Transactional Hot Module Replacement (classify -> detect -> reload/rollback) (Tier 2)."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import sys
import types
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from core.fiber import FiberState, PluginSpec, normalize_plugin
from .reconciler import Reconciler

logger = logging.getLogger("unified_server.loader.hmr")


def _file_sha256(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class HMRController:
    """Watches plugin files and runs 3-phase transactional reloads with rollback."""

    def __init__(
        self,
        reconciler: Reconciler,
        root_dir: Path,
        *,
        watch_dirs: Optional[List[Path]] = None,
        entries_path: Optional[Path] = None,
        poll_interval: float = 0.5,
        debounce_sec: float = 0.3,
        module_prefix: str = "plugins",
    ):
        self.reconciler = reconciler
        self.root_dir = Path(root_dir).resolve()
        self.watch_dirs = [
            Path(d).resolve() for d in (watch_dirs or [self.root_dir / "plugins"])
        ]
        self.entries_path = Path(entries_path).resolve() if entries_path else None
        self.poll_interval = poll_interval
        self.debounce_sec = debounce_sec
        self.module_prefix = module_prefix

        self._hashes: Dict[Path, str] = {}
        self._lock = asyncio.Lock()

    # ---- Phase 1: Classify -------------------------------------------------
    def classify(self, path: Path) -> str:
        """Classify a changed file path into qc_plugin | plugin | entries_config | ignored."""
        resolved = Path(path).resolve()
        if self.entries_path is not None and resolved == self.entries_path:
            return "entries_config"
        if resolved.suffix != ".py" or resolved.name == "__init__.py":
            return "ignored"
        if "__pycache__" in resolved.parts:
            return "ignored"
        try:
            rel = resolved.relative_to(self.root_dir)
        except ValueError:
            return "ignored"
        parts = rel.parts
        if len(parts) >= 3 and parts[0] == self.module_prefix and parts[1] == "qc":
            return "qc_plugin"
        if len(parts) >= 2 and parts[0] == self.module_prefix:
            return "plugin"
        return "ignored"

    def path_to_module(self, path: Path) -> Optional[str]:
        resolved = Path(path).resolve()
        if resolved.suffix != ".py":
            return None
        try:
            rel = resolved.relative_to(self.root_dir)
        except ValueError:
            return None
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        return ".".join(parts) if parts else None

    # ---- Phase 2: Detect stale entries & reverse-import closure ------------
    def _reverse_import_closure(self, seed_modules: Iterable[str]) -> List[str]:
        """Find loaded modules under ``module_prefix`` that import any seed module."""
        seeds = set(seed_modules)
        prefix = self.module_prefix + "."

        # Build reverse graph: imported_mod -> set of importing_mods (within plugins.*)
        rev: Dict[str, Set[str]] = {}
        for mod_name, mod in list(sys.modules.items()):
            if not (mod_name == self.module_prefix or mod_name.startswith(prefix)):
                continue
            if mod is None or not isinstance(mod, types.ModuleType):
                continue
            for attr in vars(mod).values():
                if isinstance(attr, types.ModuleType):
                    target = getattr(attr, "__name__", "")
                    if target.startswith(prefix):
                        rev.setdefault(target, set()).add(mod_name)
                else:
                    target = getattr(attr, "__module__", "")
                    if isinstance(target, str) and target.startswith(prefix):
                        rev.setdefault(target, set()).add(mod_name)

        visited: Set[str] = set()
        queue = list(seeds)
        order: List[str] = []
        while queue:
            cur = queue.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            order.append(cur)
            for importer in sorted(rev.get(cur, ())):
                if importer not in visited:
                    queue.append(importer)
        return order

    def detect_affected(self, changed_paths: Iterable[Path]) -> Tuple[List[str], List[str]]:
        """Return (affected_module_names, affected_entry_ids) for changed file paths."""
        seed_mods: List[str] = []
        for p in changed_paths:
            kind = self.classify(p)
            if kind in ("plugin", "qc_plugin"):
                m = self.path_to_module(p)
                if m:
                    seed_mods.append(m)

        if not seed_mods:
            return [], []

        affected_mods = self._reverse_import_closure(seed_mods)
        affected_set = set(affected_mods)
        affected_entries = [
            eid
            for eid, entry in self.reconciler.entries.items()
            if not entry.disabled and entry.url in affected_set
        ]
        return affected_mods, affected_entries

    # ---- Phase 3: Transactional Reload with Rollback -----------------------
    async def reload_modules(
        self,
        module_names: List[str],
        entry_ids: List[str],
    ) -> Dict[str, Any]:
        """Evict, re-import, and reload affected entries; rollback cleanly on any error."""
        async with self._lock:
            if not module_names and not entry_ids:
                return {"ok": True, "rolled_back": False, "reloaded": [], "error": None}

            # Backup sys.modules and previous Fiber specs
            backup_modules: Dict[str, types.ModuleType] = {
                m: sys.modules[m] for m in module_names if m in sys.modules
            }
            backup_specs: Dict[str, Optional[PluginSpec]] = {}
            for eid in entry_ids:
                fiber = self.reconciler.get_fiber(eid)
                if fiber is not None:
                    backup_specs[eid] = fiber.spec

            # Stop affected fibers (draining dependents cleanly)
            for eid in reversed(entry_ids):
                fiber = self.reconciler.get_fiber(eid)
                if fiber is not None:
                    await fiber.stop()

            # Evict old modules (and stale .pyc caches so same-second, same-size edits recompile)
            for m in module_names:
                old_mod = sys.modules.pop(m, None)
                cached = getattr(old_mod, "__cached__", None) if old_mod is not None else None
                if cached:
                    try:
                        Path(cached).unlink(missing_ok=True)
                    except OSError:
                        pass
            importlib.invalidate_caches()

            error_msg: Optional[str] = None
            new_specs: Dict[str, PluginSpec] = {}
            newly_loaded_mods: List[str] = []

            try:
                # Re-import all affected modules first (catches SyntaxError/ImportError before activation)
                for m in module_names:
                    importlib.import_module(m)
                    newly_loaded_mods.append(m)

                for eid in entry_ids:
                    entry = self.reconciler.get_entry(eid)
                    if entry is None:
                        continue
                    mod = sys.modules.get(entry.url) or importlib.import_module(entry.url)
                    new_specs[eid] = normalize_plugin(mod)

                # Start/reload each affected fiber with new spec
                for eid in entry_ids:
                    fiber = self.reconciler.get_fiber(eid)
                    spec = new_specs.get(eid)
                    if fiber is not None and spec is not None:
                        state = await fiber.reload(new_spec=spec)
                        if state is FiberState.FAILED:
                            raise RuntimeError(
                                fiber.last_error or f"Fiber {eid} failed during HMR reload"
                            )
                        self.reconciler.set_error(eid, None)
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                logger.error("HMR reload failed (%s); rolling back %s", error_msg, entry_ids)

                # Rollback: stop any newly started fibers
                for eid in reversed(entry_ids):
                    fiber = self.reconciler.get_fiber(eid)
                    if fiber is not None:
                        await fiber.stop()

                # Restore sys.modules snapshot
                for m in set(module_names) | set(newly_loaded_mods):
                    sys.modules.pop(m, None)
                for m, old_mod in backup_modules.items():
                    sys.modules[m] = old_mod
                importlib.invalidate_caches()

                # Restart previous healthy fibers and record error
                for eid in entry_ids:
                    fiber = self.reconciler.get_fiber(eid)
                    old_spec = backup_specs.get(eid)
                    if fiber is not None and old_spec is not None:
                        await fiber.reload(new_spec=old_spec)
                    self.reconciler.set_error(eid, f"HMR rolled back: {error_msg}")

                return {
                    "ok": False,
                    "rolled_back": True,
                    "reloaded": [],
                    "error": error_msg,
                }

            logger.info("HMR reloaded entries: %s", entry_ids)
            return {
                "ok": True,
                "rolled_back": False,
                "reloaded": list(entry_ids),
                "error": None,
            }

    async def reload_paths(self, changed_paths: Iterable[Path]) -> Dict[str, Any]:
        """Run Phase 1 -> 2 -> 3 for a set of file paths."""
        mods, eids = self.detect_affected(changed_paths)
        return await self.reload_modules(mods, eids)

    async def reload_entry(self, entry_id: str) -> Dict[str, Any]:
        """Explicitly trigger transactional reload for one managed entry ID."""
        entry = self.reconciler.get_entry(entry_id)
        if entry is None:
            return {"ok": False, "rolled_back": False, "reloaded": [], "error": f"Unknown entry: {entry_id}"}
        mods = self._reverse_import_closure([entry.url])
        eids = [
            eid
            for eid, e in self.reconciler.entries.items()
            if not e.disabled and e.url in set(mods)
        ]
        if entry_id not in eids and not entry.disabled:
            eids.insert(0, entry_id)
        return await self.reload_modules(mods, eids)

    # ---- Background file watcher (pure-stdlib, Windows-safe debounce) ------
    def _scan_files(self) -> Dict[Path, str]:
        snapshot: Dict[Path, str] = {}
        for d in self.watch_dirs:
            if not d.is_dir():
                continue
            for p in d.rglob("*.py"):
                if self.classify(p) == "ignored":
                    continue
                digest = _file_sha256(p)
                if digest is not None:
                    snapshot[p.resolve()] = digest
        if self.entries_path is not None and self.entries_path.is_file():
            digest = _file_sha256(self.entries_path)
            if digest is not None:
                snapshot[self.entries_path] = digest
        return snapshot

    async def poll_once(self) -> Optional[Dict[str, Any]]:
        """Check watched directories once; reload any changed plugins."""
        current = self._scan_files()
        if not self._hashes:
            self._hashes = current
            return None

        changed: List[Path] = [
            p for p, h in current.items() if self._hashes.get(p) != h
        ]
        if not changed:
            self._hashes = current
            return None

        # Debounce for Windows two-step editor writes
        if self.debounce_sec > 0:
            await asyncio.sleep(self.debounce_sec)
            current = self._scan_files()
            changed = [p for p, h in current.items() if self._hashes.get(p) != h]

        self._hashes = current
        if not changed:
            return None

        return await self.reload_paths(changed)

    async def watch_loop(self) -> None:
        self._hashes = self._scan_files()
        while True:
            try:
                await asyncio.sleep(self.poll_interval)
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("HMR watch tick failed")
