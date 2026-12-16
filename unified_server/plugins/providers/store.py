"""Store provider plugin — publishes atomic YAML Store via ctx.set('store', ...)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from core.context import Context, DEFAULT_REALM
from store import Store

NAME = "provider.store"
PROVIDES = ("store",)
INJECT: Dict[str, bool] = {}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    injected = config.get("store_instance")
    if injected is not None:
        store = injected
    else:
        base_dir = Path(config["data_dir"])
        realm = ctx.realm_of("store")
        target_dir = base_dir if realm == DEFAULT_REALM else (base_dir / f"realm_{realm}")
        store = Store(target_dir)
    store.init()
    ctx.set("store", store)
