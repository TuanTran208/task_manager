"""Built-in named service interceptors for @@intercept policy enforcement (Tier 2)."""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Tuple

logger = logging.getLogger("unified_server.loader.interceptors")

_STORE_MUTATING_METHODS = frozenset({
    "init",
    "create_job",
    "delete_job",
    "archive_job",
    "cancel_job",
    "fail_job",
    "retry_failed",
    "finish_job_if_complete",
    "add_event",
    "bump_spawn_attempts",
    "claim",
    "heartbeat",
    "complete",
    "requeue_dead",
    "register_worker",
    "touch_worker",
    "set_spawning",
    "clear_spawning",
    "_save_job",
})


class ReadOnlyStoreProxy:
    """Wraps a Store instance, allowing reads and blocking all mutating methods."""

    def __init__(self, target: Any):
        self._target = target

    def __getattr__(self, name: str) -> Any:
        if name in _STORE_MUTATING_METHODS:
            def _blocked(*_args: Any, **_kwargs: Any) -> Any:
                raise PermissionError(
                    f"Store mutation '{name}' is blocked by read_only_store interceptor"
                )
            return _blocked
        return getattr(self._target, name)


class NoopSpawnerProxy:
    """Wraps SpawnerService so staging/sandboxed realms never spawn real DCC processes."""

    def __init__(self, target: Any):
        self._target = target

    def spawn_maya(self, *args: Any, **kwargs: Any) -> int:
        logger.info("noop_spawner blocked spawn_maya(%s, %s)", args, kwargs)
        return -1

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


class NoopNotifierProxy:
    """Wraps NotifierService so staging/sandboxed realms never fire desktop toasts or write reports."""

    def __init__(self, target: Any):
        self._target = target

    def toast(self, title: str, body: str, *args: Any, **kwargs: Any) -> None:
        logger.info("noop_notifier suppressed toast: %s", title)

    def write_report(self, job: dict, path: Any) -> Any:
        logger.info("noop_notifier suppressed write_report for %s", job.get("id"))
        return path

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


# Maps interceptor name -> (target_service_name, wrapper_callable)
INTERCEPTOR_REGISTRY: Dict[str, Tuple[str, Callable[[Any], Any]]] = {
    "read_only_store": ("store", ReadOnlyStoreProxy),
    "noop_spawner": ("spawner", NoopSpawnerProxy),
    "noop_notifier": ("notifier", NoopNotifierProxy),
}


def resolve_interceptors(
    names: Iterable[str],
) -> Dict[str, List[Callable[[Any], Any]]]:
    """Convert a list of named interceptors into a Context.use(intercept=...) mapping."""
    out: Dict[str, List[Callable[[Any], Any]]] = {}
    for name in names:
        spec = INTERCEPTOR_REGISTRY.get(name)
        if spec is None:
            raise KeyError(f"Unknown interceptor name: {name!r}")
        service_name, wrapper = spec
        out.setdefault(service_name, []).append(wrapper)
    return out
