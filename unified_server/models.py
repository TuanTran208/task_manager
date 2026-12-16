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


# ---- Plugin Admin & AI-QC schemas -----------------------------------------
class PluginToggleIn(BaseModel):
    disabled: bool


class PluginReloadIn(BaseModel):
    entry_id: Optional[str] = None


class QCProposeIn(BaseModel):
    name: str
    source_code: str
    description: str = ""


class QCDryRunIn(BaseModel):
    sample_input: Dict[str, Any] = Field(default_factory=dict)


class QCApproveIn(BaseModel):
    approved_by: str = "ta"


class QCRunIn(BaseModel):
    job_id: Optional[str] = None
    scenefile: str = ""
    output: str = ""
    seq: str = ""
    shot: str = ""
    rule_names: Optional[List[str]] = None
    include_dcc: bool = False
    auto_fix: bool = False
    project: str = "default"
    user: str = "artist"


class QCAIChatIn(BaseModel):
    message: str
    target: str = "auto"  # "auto" | "server" | "dcc"
    history: List[Dict[str, str]] = Field(default_factory=list)
    auto_propose: bool = True
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    force_offline: bool = False
    editing_rule: Optional[str] = None
    test_job_id: Optional[str] = None


class QCTestSceneIn(BaseModel):
    scenefile: str
    output: str = ""
    seq: str = ""
    shot: str = ""
    auto_fix: bool = False
    project: str = "default"
    user: str = "artist"
