"""Async bridge to the local Antigravity CLI (agy) with live HUD event streaming and safety gates."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from .protocol import ApprovalRequestEvent, FileReadyEvent, WorkbenchEvent
from .shares import FileShareStore, extract_shareable_files

logger = logging.getLogger("jarvis.agy_bridge")

RISKY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"(\b(neustart\w*|neu\s+start\w*|reboot\w*|restart\w*)\b.*\b(home\s*assistant|ha|proxmox|server|container)\b"
            r"|\b(home\s*assistant|ha|proxmox|server|container)\b.*\b(neustart\w*|neu\s+start\w*|reboot\w*|restart\w*)\b)",
            re.I,
        ),
        "Neustart von Home Assistant oder Server-Infrastruktur",
    ),
    (
        re.compile(
            r"(\b(lösch\w*|delete\w*|entfern\w*|remove\w*)\b.*\b(automation\w*|gerät\w*|device\w*|dashboard\w*|datei\w*|file\w*|repo\w*)\b"
            r"|\b(automation\w*|gerät\w*|device\w*|dashboard\w*|datei\w*|file\w*|repo\w*)\b.*\b(lösch\w*|delete\w*|entfern\w*|remove\w*)\b)",
            re.I,
        ),
        "Löschen von Automationen, Geräten oder Dateien",
    ),
    (
        re.compile(r"\b(sirene|alarm\s*auslös\w*|alarmsirene)\b", re.I),
        "Auslösen oder Ändern der Alarmsirene",
    ),
    (
        re.compile(
            r"(\b(tailscale)\b.*\b(aus\w*|stop\w*|änder\w*|deaktivier\w*|disable\w*|route\w*|routing)\b"
            r"|\b(aus\w*|stop\w*|änder\w*|deaktivier\w*|disable\w*)\b.*\b(tailscale)\b)",
            re.I,
        ),
        "Änderung am Tailscale-Netzwerk / Fernzugriff",
    ),
]


def detect_risky_intent(task: str) -> Optional[str]:
    """Return a German warning reason if the task appears to involve a risky action."""
    for pattern, reason in RISKY_PATTERNS:
        if pattern.search(task):
            return reason
    return None


def summarize_for_speech(markdown_text: str, max_chars: int = 480) -> str:
    """Convert rich markdown / code output into a clean spoken German summary."""
    if not markdown_text:
        return "Erledigt, Boss."

    # Replace fenced code blocks with a brief spoken hint
    cleaned = re.sub(r"```[\s\S]*?```", " (Den Code siehst du auf dem Display.) ", markdown_text)
    # Strip markdown links [label](url) -> label
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # Strip markdown formatting characters
    cleaned = re.sub(r"[#*_`>|]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if len(cleaned) <= max_chars:
        return cleaned

    cut = cleaned[:max_chars]
    last_period = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
    if last_period > max_chars // 2:
        cut = cut[: last_period + 1]
    return f"{cut} Die vollständigen Details stehen auf deinem Display."


@dataclass
class AgyResult:
    ok: bool
    response_text: str
    spoken_summary: str
    conversation_id: str
    error: str = ""
    shared_files: list[dict] = field(default_factory=list)


class AgyBridge:
    """Manages persistent Antigravity (agy) invocations and approval gates."""

    def __init__(
        self,
        agy_bin: str,
        cwd: str,
        data_dir: Path,
        timeout_sec: int = 300,
        share_store: Optional[FileShareStore] = None,
    ) -> None:
        self.agy_bin = agy_bin
        self.cwd = cwd
        self.data_dir = data_dir
        self.timeout_sec = timeout_sec
        self.share_store = share_store
        self.conv_file = data_dir / "conversation_id.txt"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._run_lock = asyncio.Lock()
        self._pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self._history: list[dict] = []

    @property
    def conversation_id(self) -> str:
        if self.conv_file.is_file():
            return self.conv_file.read_text(encoding="utf-8").strip()
        return ""

    @conversation_id.setter
    def conversation_id(self, value: str) -> None:
        if value:
            self.conv_file.write_text(value.strip(), encoding="utf-8")

    def reset_conversation(self) -> None:
        if self.conv_file.is_file():
            self.conv_file.unlink()

    def recent_history(self, limit: int = 30) -> list[dict]:
        return self._history[-limit:]

    def resolve_approval(self, approval_id: str, approved: bool) -> bool:
        fut = self._pending_approvals.pop(approval_id, None)
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False

    async def request_approval(
        self,
        action: str,
        reason: str,
        emit_approval: Callable[[ApprovalRequestEvent], Awaitable[None]],
        timeout_sec: float = 90.0,
    ) -> bool:
        approval_id = uuid.uuid4().hex[:10]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_approvals[approval_id] = fut

        await emit_approval(
            ApprovalRequestEvent(
                approval_id=approval_id,
                action=action,
                reason=reason,
            )
        )
        try:
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        except asyncio.TimeoutError:
            self._pending_approvals.pop(approval_id, None)
            return False

    async def run_task(
        self,
        task: str,
        emit_workbench: Callable[[WorkbenchEvent], Awaitable[None]],
        emit_approval: Optional[Callable[[ApprovalRequestEvent], Awaitable[None]]] = None,
        emit_file: Optional[Callable[[FileReadyEvent], Awaitable[None]]] = None,
        force_approval: bool = False,
        approval_reason: str = "",
    ) -> AgyResult:
        """Execute a prompt through agy --output-format stream-json, streaming HUD events."""
        risky_reason = approval_reason or detect_risky_intent(task) or ""
        if (force_approval or risky_reason) and emit_approval is not None:
            reason = risky_reason or "Kritische Aktion erfordert deine Freigabe"
            await emit_workbench(
                WorkbenchEvent(
                    kind="approval",
                    title="Freigabe erforderlich",
                    detail=f"{reason}: {task}",
                    conversation_id=self.conversation_id,
                )
            )
            approved = await self.request_approval(
                action=task,
                reason=reason,
                emit_approval=emit_approval,
            )
            if not approved:
                msg = "Aktion abgebrochen – keine Freigabe erteilt."
                await emit_workbench(
                    WorkbenchEvent(
                        kind="done",
                        title="Abgebrochen",
                        detail=msg,
                        conversation_id=self.conversation_id,
                    )
                )
                return AgyResult(
                    ok=False,
                    response_text=msg,
                    spoken_summary=msg,
                    conversation_id=self.conversation_id,
                    error="rejected",
                )

        async with self._run_lock:
            conv_id = self.conversation_id
            await emit_workbench(
                WorkbenchEvent(
                    kind="step",
                    title="J.A.R.V.I.S. Werkbank aktiv",
                    detail=task,
                    conversation_id=conv_id,
                )
            )

            cmd = [
                self.agy_bin,
                f"--print={task}",
                "--output-format",
                "stream-json",
            ]
            if conv_id:
                cmd.extend(["--resume", conv_id])

            logger.info("Starting agy task (resume=%s)", conv_id or "new")
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=self.cwd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                err = f"agy Binary nicht gefunden unter {self.agy_bin}"
                await emit_workbench(
                    WorkbenchEvent(kind="error", title="agy nicht gefunden", detail=err)
                )
                return AgyResult(
                    ok=False,
                    response_text=err,
                    spoken_summary="Ich konnte meine Werkbank lokal nicht starten.",
                    conversation_id=conv_id,
                    error=err,
                )

            final_response = ""
            final_error = ""
            new_conv_id = conv_id
            streamed_chunks: list[str] = []

            async def _read_stdout() -> None:
                nonlocal final_response, final_error, new_conv_id
                assert proc.stdout is not None
                while True:
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    event_name = payload.get("event", "")
                    if event_name == "init":
                        cid = payload.get("conversation_id", "")
                        if cid:
                            new_conv_id = cid
                            self.conversation_id = cid
                    elif event_name == "step_update":
                        su = payload.get("step_update", {})
                        step_type = su.get("step_type", "")
                        state = su.get("state", "")
                        delta = su.get("text_delta", "")
                        tool_name = su.get("tool_name") or su.get("name") or ""
                        if delta:
                            streamed_chunks.append(delta)
                        if step_type and step_type not in ("user_input", "agent_response"):
                            await emit_workbench(
                                WorkbenchEvent(
                                    kind="tool",
                                    title=tool_name or step_type,
                                    detail=f"Status: {state}",
                                    conversation_id=new_conv_id,
                                )
                            )
                    elif event_name == "result":
                        res = payload.get("result", {})
                        cid = res.get("conversation_id") or new_conv_id
                        if cid:
                            new_conv_id = cid
                            self.conversation_id = cid
                        if res.get("status") == "SUCCESS":
                            final_response = (res.get("response") or "").strip()
                        else:
                            final_error = res.get("error") or f"Status: {res.get('status')}"

            try:
                await asyncio.wait_for(_read_stdout(), timeout=self.timeout_sec)
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                proc.kill()
                final_error = f"Zeitüberschreitung nach {self.timeout_sec}s"

            if not final_response and streamed_chunks:
                final_response = "".join(streamed_chunks).strip()

            if final_error and not final_response:
                stderr_text = ""
                if proc.stderr:
                    stderr_bytes = await proc.stderr.read()
                    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()[:400]
                detail = final_error if not stderr_text else f"{final_error}\n{stderr_text}"
                await emit_workbench(
                    WorkbenchEvent(
                        kind="error",
                        title="Werkbank-Fehler",
                        detail=detail,
                        conversation_id=new_conv_id,
                    )
                )
                return AgyResult(
                    ok=False,
                    response_text=detail,
                    spoken_summary="Bei der Ausführung ist leider ein Fehler aufgetreten. Details stehen auf dem Display.",
                    conversation_id=new_conv_id,
                    error=detail,
                )

            summary = summarize_for_speech(final_response)
            shared_files: list[dict] = []
            if self.share_store is not None:
                for doc_path in extract_shareable_files(final_response):
                    info = self.share_store.register(doc_path)
                    if info:
                        shared_files.append(info)
                        if emit_file is not None:
                            await emit_file(
                                FileReadyEvent(
                                    filename=info["filename"],
                                    url=info["url"],
                                    size_bytes=info["size_bytes"],
                                    media_type=info["media_type"],
                                )
                            )

            ev = WorkbenchEvent(
                kind="output",
                title="Ergebnis",
                detail=final_response,
                conversation_id=new_conv_id,
            )
            await emit_workbench(ev)
            self._history.append(
                {
                    "task": task,
                    "response": final_response,
                    "conversation_id": new_conv_id,
                    "files": shared_files,
                }
            )
            return AgyResult(
                ok=True,
                response_text=final_response,
                spoken_summary=summary,
                conversation_id=new_conv_id,
                shared_files=shared_files,
            )
