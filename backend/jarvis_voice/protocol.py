"""Shared WebSocket & HUD protocol schemas for J.A.R.V.I.S. Voice."""

from __future__ import annotations

import time
from typing import Literal, Optional
from pydantic import BaseModel, Field


class BudgetSnapshot(BaseModel):
    type: Literal["budget_update"] = "budget_update"
    month: str
    spent_usd: float
    limit_usd: float
    pct: float
    warn: bool
    capped: bool
    free_tier_mode: bool
    prompt_tokens: int = 0
    response_tokens: int = 0
    total_tokens: int = 0
    live_sessions: int = 0


class StatusEvent(BaseModel):
    type: Literal["status"] = "status"
    state: Literal[
        "idle",
        "connecting",
        "listening",
        "thinking",
        "speaking",
        "building",
        "fallback",
        "error",
    ]
    mode: Literal["live", "fallback"] = "live"
    model: str = ""
    conversation_id: str = ""
    detail: str = ""


class TranscriptEvent(BaseModel):
    type: Literal["transcript"] = "transcript"
    role: Literal["user", "assistant"]
    text: str
    final: bool = True
    timestamp: float = Field(default_factory=time.time)


class WorkbenchEvent(BaseModel):
    type: Literal["workbench_event"] = "workbench_event"
    kind: Literal["step", "tool", "output", "approval", "error", "done"]
    title: str
    detail: str = ""
    conversation_id: str = ""
    timestamp: float = Field(default_factory=time.time)


class ApprovalRequestEvent(BaseModel):
    type: Literal["approval_request"] = "approval_request"
    approval_id: str
    action: str
    reason: str
    timestamp: float = Field(default_factory=time.time)


class AudioInterruptEvent(BaseModel):
    type: Literal["audio_interrupt"] = "audio_interrupt"
    reason: str = "barge_in"


class FallbackSpeechEvent(BaseModel):
    type: Literal["fallback_speech"] = "fallback_speech"
    text: str


class FileReadyEvent(BaseModel):
    type: Literal["file_ready"] = "file_ready"
    filename: str
    url: str
    size_bytes: int
    media_type: str = "application/octet-stream"
    timestamp: float = Field(default_factory=time.time)


class PongEvent(BaseModel):
    type: Literal["pong"] = "pong"
    timestamp: float = Field(default_factory=time.time)


class ClientControlMessage(BaseModel):
    type: Literal[
        "start_live",
        "stop_live",
        "audio_end",
        "text_prompt",
        "approval_response",
        "new_conversation",
        "get_budget",
        "ping",
    ]
    mode: Optional[Literal["live", "fallback"]] = None
    text: Optional[str] = None
    approval_id: Optional[str] = None
    approved: Optional[bool] = None
