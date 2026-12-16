"""Declarative entry tree reconciler with incremental per-field diffing (Tier 2)."""
from __future__ import annotations

import copy
import importlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ruamel.yaml import YAML

from core.context import Context, DEFAULT_REALM
from core.fiber import Fiber, FiberState, PluginSpec, normalize_plugin
from .interceptors import resolve_interceptors

logger = logging.getLogger("unified_server.loader.reconciler")


def _yaml() -> YAML:
    y = YAML(typ="safe")
    y.default_flow_style = False
    return y


def _yaml_safe(value: Any) -> Any:
    """Recursively filter out non-YAML-serializable runtime objects (e.g. FastAPI, Store)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_yaml_safe(v) for v in value]
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                continue
            if v is None or isinstance(v, (bool, int, float, str, Path, list, tuple, dict)):
                out[k] = _yaml_safe(v)
        return out
    return None


@dataclass
class EntryConfig:
    id: str
    url: str = ""
    config: Dict[str, Any] = field(default_factory=dict)
    disabled: bool = False
    isolate: Dict[str, str] = field(default_factory=dict)
    intercept: List[str] = field(default_factory=list)
    stage: str = "production"  # "production" | "staging"
    meta: Dict[str, Any] = field(default_factory=dict)
    children: List["EntryConfig"] = field(default_factory=list)

    def to_persistable_dict(self) -> Dict[str, Any]:
        """Return a YAML-safe dict omitting live runtime object references in config."""
        return {
            "id": self.id,
            "url": self.url,
            "config": _yaml_safe(self.config) or {},
            "disabled": self.disabled,
            "isolate": dict(self.isolate),
            "intercept": list(self.intercept),
            "stage": self.stage,
            "meta": _yaml_safe(self.meta) or {},
        }

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "url": self.url,
            "config": dict(self.config),
            "disabled": self.disabled,
            "isolate": dict(self.isolate),
            "intercept": list(self.intercept),
            "stage": self.stage,
            "meta": copy.deepcopy(self.meta),
        }
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "EntryConfig":
        children = [cls.from_dict(c) for c in (raw.get("children") or [])]
        return cls(
            id=str(raw["id"]),
            url=str(raw.get("url") or ""),
            config=dict(raw.get("config") or {}),
            disabled=bool(raw.get("disabled", False)),
            isolate=dict(raw.get("isolate") or {}),
            intercept=list(raw.get("intercept") or []),
            stage=str(raw.get("stage") or "production"),
            meta=dict(raw.get("meta") or {}),
            children=children,
        )


def flatten_entries(
    entries: List[EntryConfig],
    *,
    parent_isolate: Optional[Dict[str, str]] = None,
    parent_intercept: Optional[List[str]] = None,
    parent_disabled: bool = False,
    parent_stage: Optional[str] = None,
) -> List[EntryConfig]:
    """Flatten nested entry groups, inheriting parent isolate/intercept/disabled/stage."""
    out: List[EntryConfig] = []
    for entry in entries:
        iso = dict(parent_isolate or {})
        iso.update(entry.isolate)
        inter = list(parent_intercept or []) + list(entry.intercept)
        disabled = parent_disabled or entry.disabled
        stage = entry.stage if entry.stage != "production" or parent_stage is None else parent_stage

        if entry.url:
            out.append(
                EntryConfig(
                    id=entry.id,
                    url=entry.url,
                    config=dict(entry.config),
                    disabled=disabled,
                    isolate=iso,
                    intercept=inter,
                    stage=stage,
                    meta=copy.deepcopy(entry.meta),
                )
            )
        if entry.children:
            out.extend(
                flatten_entries(
                    entry.children,
                    parent_isolate=iso,
                    parent_intercept=inter,
                    parent_disabled=disabled,
                    parent_stage=stage,
                )
            )
    return out


class Reconciler:
    """Reconciles a declarative entry tree against live Fibers on a root Context."""

    def __init__(
        self,
        root_ctx: Context,
        *,
        entries_path: Optional[Path] = None,
        module_loader: Optional[Callable[[str], Any]] = None,
    ):
        self.root_ctx = root_ctx
        self.entries_path = Path(entries_path) if entries_path else None
        self._module_loader = module_loader or importlib.import_module

        self._entries: Dict[str, EntryConfig] = {}
        self._fibers: Dict[str, Fiber] = {}
        self._errors: Dict[str, str] = {}
        self._order: List[str] = []

    # ---- accessors ---------------------------------------------------------
    @property
    def entries(self) -> Dict[str, EntryConfig]:
        return self._entries

    def get_entry(self, entry_id: str) -> Optional[EntryConfig]:
        return self._entries.get(entry_id)

    def get_fiber(self, entry_id: str) -> Optional[Fiber]:
        return self._fibers.get(entry_id)

    def set_error(self, entry_id: str, error: Optional[str]) -> None:
        if error:
            self._errors[entry_id] = error
        else:
            self._errors.pop(entry_id, None)

    # ---- persistent overrides (entries.yml) --------------------------------
    def load_overrides(self) -> Dict[str, Dict[str, Any]]:
        if self.entries_path is None or not self.entries_path.is_file():
            return {}
        try:
            with open(self.entries_path, "r", encoding="utf-8") as f:
                data = _yaml().load(f)
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return dict(data["entries"])
        except Exception:
            logger.exception("Failed reading overrides from %s", self.entries_path)
        return {}

    def save_overrides(self, overrides: Dict[str, Dict[str, Any]]) -> None:
        if self.entries_path is None:
            return
        self.entries_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.entries_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            _yaml().dump({"entries": overrides}, f)
        os.replace(tmp, self.entries_path)

    def save_entry_override(self, entry_id: str, patch: Dict[str, Any]) -> None:
        overrides = self.load_overrides()
        existing = dict(overrides.get(entry_id) or {})
        existing.update(copy.deepcopy(patch))
        overrides[entry_id] = existing
        self.save_overrides(overrides)

    def delete_entry_override(self, entry_id: str) -> None:
        overrides = self.load_overrides()
        if overrides.pop(entry_id, None) is not None:
            self.save_overrides(overrides)

    def apply_overrides(self, base_entries: List[EntryConfig]) -> List[EntryConfig]:
        """Merge persisted entries.yml overrides (and dynamic QC entries) onto base entries."""
        overrides = self.load_overrides()
        if not overrides:
            return base_entries

        flat = flatten_entries(base_entries)
        by_id: Dict[str, EntryConfig] = {e.id: e for e in flat}
        order = [e.id for e in flat]

        for eid, patch in overrides.items():
            if eid in by_id:
                e = by_id[eid]
                if "disabled" in patch:
                    e.disabled = bool(patch["disabled"])
                if "stage" in patch:
                    e.stage = str(patch["stage"])
                if "isolate" in patch and isinstance(patch["isolate"], dict):
                    e.isolate = dict(patch["isolate"])
                if "intercept" in patch and isinstance(patch["intercept"], list):
                    e.intercept = list(patch["intercept"])
                if "config" in patch and isinstance(patch["config"], dict):
                    e.config.update(patch["config"])
                if "meta" in patch and isinstance(patch["meta"], dict):
                    e.meta.update(patch["meta"])
            elif patch.get("url"):
                entry = EntryConfig.from_dict({"id": eid, **patch})
                by_id[eid] = entry
                order.append(eid)

        return [by_id[eid] for eid in order]

    # ---- cycle detection & topological ordering ----------------------------
    def _detect_cycles_and_sort(
        self,
        specs: Dict[str, Tuple[EntryConfig, PluginSpec]],
    ) -> Tuple[List[str], Dict[str, str]]:
        """Topologically sort enabled entries (providers first) and report dependency cycles."""
        # Map (service, realm) -> provider entry_id
        provider_of: Dict[Tuple[str, str], str] = {}
        for eid, (entry, spec) in specs.items():
            for svc in spec.provides:
                realm = entry.isolate.get(svc, DEFAULT_REALM)
                provider_of[(svc, realm)] = eid

        # Build dependency edges: eid -> set of provider eids it depends on
        deps: Dict[str, Set[str]] = {eid: set() for eid in specs}
        for eid, (entry, spec) in specs.items():
            for svc in spec.inject:
                realm = entry.isolate.get(svc, DEFAULT_REALM)
                prov = provider_of.get((svc, realm))
                if prov is not None and prov != eid:
                    deps[eid].add(prov)

        # DFS cycle detection + topological order
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = {eid: WHITE for eid in specs}
        order: List[str] = []
        cycles: Dict[str, str] = {}
        stack: List[str] = []

        def dfs(node: str) -> None:
            color[node] = GRAY
            stack.append(node)
            for dep in deps[node]:
                if color[dep] == GRAY:
                    idx = stack.index(dep)
                    cycle_path = " -> ".join(stack[idx:] + [dep])
                    for cnode in stack[idx:]:
                        cycles[cnode] = f"Circular dependency detected: {cycle_path}"
                elif color[dep] == WHITE:
                    dfs(dep)
            stack.pop()
            color[node] = BLACK
            order.append(node)

        for eid in specs:
            if color[eid] == WHITE:
                dfs(eid)

        ordered = [eid for eid in order if eid not in cycles]
        return ordered, cycles

    # ---- incremental reconciliation ----------------------------------------
    async def reconcile(self, raw_entries: List[EntryConfig]) -> Dict[str, str]:
        """Reconcile desired entries against running fibers. Returns {entry_id: action}."""
        flat = flatten_entries(raw_entries)
        desired: Dict[str, EntryConfig] = {e.id: e for e in flat}
        actions: Dict[str, str] = {}

        # 1. Remove deleted entries (reverse order so features stop before providers)
        removed_ids = [eid for eid in reversed(self._order) if eid not in desired]
        for eid in removed_ids:
            fiber = self._fibers.pop(eid, None)
            if fiber is not None:
                await fiber.stop()
            self._entries.pop(eid, None)
            self._errors.pop(eid, None)
            actions[eid] = "removed"

        # 2. Load specs for enabled desired entries
        loaded_specs: Dict[str, Tuple[EntryConfig, PluginSpec]] = {}
        for eid, entry in desired.items():
            if entry.disabled:
                continue
            try:
                mod = self._module_loader(entry.url)
                spec = normalize_plugin(mod)
                loaded_specs[eid] = (entry, spec)
                self._errors.pop(eid, None)
            except Exception as exc:
                self._errors[eid] = f"{type(exc).__name__}: {exc}"
                logger.exception("Failed loading plugin entry %s (%s)", eid, entry.url)
                actions[eid] = "load_failed"

        # 3. Cycle detection & provider-first ordering
        ordered_enabled, cycles = self._detect_cycles_and_sort(loaded_specs)
        for eid, msg in cycles.items():
            self._errors[eid] = msg
            logger.error("Entry %s rejected: %s", eid, msg)
            existing = self._fibers.get(eid)
            if existing is not None:
                await existing.stop()
                existing.state = FiberState.FAILED
                existing.last_error = msg
            self._entries[eid] = desired[eid]
            actions[eid] = "cycle_failed"

        # 4. Stop newly-disabled entries first
        for eid, entry in desired.items():
            if not entry.disabled:
                continue
            prev = self._entries.get(eid)
            fiber = self._fibers.get(eid)
            self._entries[eid] = entry
            if fiber is not None and fiber.state in (FiberState.ACTIVE, FiberState.LOADING):
                await fiber.stop()
                actions[eid] = "disabled"
            elif prev is None:
                actions[eid] = "skipped_disabled"
            else:
                actions[eid] = "unchanged"

        # 5. Apply incremental updates to enabled entries in topological order
        for eid in ordered_enabled:
            entry, spec = loaded_specs[eid]
            prev = self._entries.get(eid)
            fiber = self._fibers.get(eid)

            if fiber is None:
                # Brand new fiber
                intercepts = resolve_interceptors(entry.intercept)
                fiber = self.root_ctx.use(
                    spec,
                    entry.config,
                    id=eid,
                    isolate=entry.isolate,
                    intercept=intercepts,
                )
                self._fibers[eid] = fiber
                self._entries[eid] = entry
                await fiber.start()
                actions[eid] = "started"
                continue

            # Existing fiber — incremental per-field diff
            ctx_changed = (
                prev is None
                or prev.url != entry.url
                or prev.isolate != entry.isolate
                or prev.intercept != entry.intercept
            )
            config_changed = prev is None or prev.config != entry.config
            was_disabled = prev is not None and prev.disabled and not entry.disabled

            self._entries[eid] = entry

            if ctx_changed:
                await fiber.stop()
                intercepts = resolve_interceptors(entry.intercept)
                new_fiber = self.root_ctx.use(
                    spec,
                    entry.config,
                    id=eid,
                    isolate=entry.isolate,
                    intercept=intercepts,
                )
                self._fibers[eid] = new_fiber
                await new_fiber.start()
                actions[eid] = "recreated"
            elif was_disabled or fiber.state is FiberState.INACTIVE:
                if config_changed:
                    fiber.ctx._config = dict(entry.config)
                await fiber.start()
                actions[eid] = "enabled"
            elif config_changed:
                await fiber.reload(new_spec=spec, new_config=entry.config)
                actions[eid] = "reloaded_config"
            else:
                actions[eid] = "unchanged"

        self._order = [e.id for e in flat]
        return actions

    def _shallow_clone(self, entry: EntryConfig) -> EntryConfig:
        return EntryConfig(
            id=entry.id,
            url=entry.url,
            config=dict(entry.config),
            disabled=entry.disabled,
            isolate=dict(entry.isolate),
            intercept=list(entry.intercept),
            stage=entry.stage,
            meta=copy.deepcopy(entry.meta),
        )

    async def upsert_entry(self, entry: EntryConfig, *, persist: bool = True) -> Dict[str, str]:
        """Add or update a single entry and reconcile incrementally."""
        current = [self._shallow_clone(self._entries[eid]) for eid in self._order if eid in self._entries]
        replaced = False
        for i, existing in enumerate(current):
            if existing.id == entry.id:
                current[i] = self._shallow_clone(entry)
                replaced = True
                break
        if not replaced:
            current.append(self._shallow_clone(entry))

        if persist:
            self.save_entry_override(entry.id, entry.to_persistable_dict())
        return await self.reconcile(current)

    async def toggle_entry(self, entry_id: str, disabled: bool, *, persist: bool = True) -> Dict[str, str]:
        entry = self._entries.get(entry_id)
        if entry is None:
            raise KeyError(f"Unknown plugin entry: {entry_id!r}")
        updated = self._shallow_clone(entry)
        updated.disabled = disabled
        return await self.upsert_entry(updated, persist=persist)

    async def remove_entry(self, entry_id: str, *, persist: bool = True) -> Dict[str, str]:
        current = [
            self._shallow_clone(self._entries[eid])
            for eid in self._order
            if eid in self._entries and eid != entry_id
        ]
        if persist:
            self.delete_entry_override(entry_id)
        return await self.reconcile(current)

    async def stop_all(self) -> None:
        """Stop all active fibers in reverse load order."""
        for eid in reversed(list(self._order)):
            fiber = self._fibers.get(eid)
            if fiber is not None:
                await fiber.stop()

    def snapshot(self) -> List[Dict[str, Any]]:
        """Return inspection status for every managed entry."""
        rows: List[Dict[str, Any]] = []
        for eid in self._order:
            entry = self._entries.get(eid)
            if entry is None:
                continue
            fiber = self._fibers.get(eid)
            err = self._errors.get(eid) or (fiber.last_error if fiber else None)
            state = (
                fiber.state.value
                if fiber is not None
                else (FiberState.FAILED.value if err else FiberState.INACTIVE.value)
            )
            rows.append({
                "id": entry.id,
                "url": entry.url,
                "stage": entry.stage,
                "disabled": entry.disabled,
                "state": state,
                "committed": fiber.committed if fiber else False,
                "isolate": dict(entry.isolate),
                "intercept": list(entry.intercept),
                "meta": copy.deepcopy(entry.meta),
                "last_error": err,
            })
        return rows
