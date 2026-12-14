"""Pydantic request/response schemas for the unified task server."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class WorkerRegisterIn(BaseModel):
    pid: int
    app_name: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class TaskIn(BaseModel):
    type: str
    app_name: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = 2


class JobIn(BaseModel):
    kind: str
    title: str
    project: str = "default"
    user: str = "artist"
    config: Dict[str, Any] = Field(default_factory=dict)
    tasks: List[TaskIn]


class ClaimIn(BaseModel):
    pid: int
    app_name: str


class HeartbeatIn(BaseModel):
    pid: int


class CompleteIn(BaseModel):
    ok: bool = True
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None