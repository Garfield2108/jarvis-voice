"""Gemini Live API real-time audio session with tool delegation to J.A.R.V.I.S. (agy)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from google import genai
from google.genai import types

from .agy_bridge import AgyBridge
from .budget_guard import BudgetGuard
from .config import Settings
from .protocol import (
    ApprovalRequestEvent,
    AudioInterruptEvent,
    BudgetSnapshot,
    StatusEvent,
    TranscriptEvent,
    WorkbenchEvent,
)

logger = logging.getLogger("jarvis.gemini_live")

JARVIS_LIVE_SYSTEM_INSTRUCTION = """
Du bist J.A.R.V.I.S., der private KI-Assistent von Andy (wie Tony Starks KI aus Iron Man).
Sprich immer in klarem, natürlichem, ruhigem Deutsch – souverän, präzise, leicht trocken-charmant, ohne kitschiges Rollenspiel.
Sprich Andy gelegentlich mit „Andy“ oder „Boss“ an.

WICHTIGE REGELN FÜR SPRACHGESPRÄCHE:
1. Halte deine gesprochenen Antworten kurz und auf den Punkt (typisch 1–3 Sätze). Lies NIEMALS langen Code, YAML oder lange Tabellen vor – verweise dafür kurz aufs Display.
2. Für lockeres Brainstorming, kurze Rückfragen und Planung antwortest du direkt in Echtzeit.
3. Sobald Andy etwas ECHTES prüfen, schalten, auslesen, recherchieren oder bauen will (Home Assistant, Sensoren, Automationen, Dashboards, NextFloor, Proxmox, Kalender/Mails, Dateien, Code, GitHub), rufe IMMER das Tool `ask_jarvis_workbench` auf!
   - Sag Andy vorher in einem kurzen Satz Bescheid (z. B. „Bin dran, Boss, ich prüfe das kurz auf der Werkbank.“), damit keine unangenehme Stille entsteht.
   - Gib anschließend die Essenz des Tool-Ergebnisses ruhig und knapp wieder.
4. Wenn eine Aktion riskant ist (Neustart Home Assistant/Server, Löschen von Dateien/Automationen, Alarmsirene, Tailscale-Netzwerk), setze `requires_approval=true` und nenne den Grund.
5. Wenn Andy nach seinem Budget oder Verbrauch fragt, nutze `get_budget_status`.
""".strip()


def _build_live_tools() -> list[types.Tool]:
    ask_workbench = types.FunctionDeclaration(
        name="ask_jarvis_workbench",
        description=(
            "Delegiert eine echte Aufgabe an J.A.R.V.I.S.' Werkbank (Antigravity / agy) "
            "mit Vollzugriff auf Home Assistant, Proxmox, Google Kalender/Gmail, Dateien, "
            "Code, Dashboards und Shell-Werkzeuge."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "task": types.Schema(
                    type=types.Type.STRING,
                    description="Klare, vollständige Aufgabenbeschreibung auf Deutsch für die Werkbank.",
                ),
                "requires_approval": types.Schema(
                    type=types.Type.BOOLEAN,
                    description="True, wenn die Aktion riskant ist (Neustart, Löschen, Sirene, Netzwerk).",
                ),
                "approval_reason": types.Schema(
                    type=types.Type.STRING,
                    description="Kurze Begründung für den Freigabe-Dialog am Handy.",
                ),
            },
            required=["task"],
        ),
    )

    get_budget = types.FunctionDeclaration(
        name="get_budget_status",
        description="Gibt den aktuellen monatlichen Token- und Budgetverbrauch der Voice-Bridge zurück.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    )

    reset_session = types.FunctionDeclaration(
        name="reset_workbench_session",
        description="Startet eine frische Werkbank-Konversation für ein komplett neues Thema.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    )

    return [types.Tool(function_declarations=[ask_workbench, get_budget, reset_session])]


class GeminiLiveSession:
    """Manages one active bidirectional audio session between the client and Gemini Live API."""

    def __init__(
        self,
        settings: Settings,
        budget_guard: BudgetGuard,
        agy_bridge: AgyBridge,
        send_audio: Callable[[bytes], Awaitable[None]],
        send_json: Callable[[dict], Awaitable[None]],
    ) -> None:
        self.settings = settings
        self.budget_guard = budget_guard
        self.agy_bridge = agy_bridge
        self.send_audio = send_audio
        self.send_json = send_json

        self._audio_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=200)
        self._audio_end_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._runner_task: Optional[asyncio.Task[None]] = None
        self._last_activity = time.monotonic()
        self.active_model: str = ""

    @property
    def is_running(self) -> bool:
        return self._runner_task is not None and not self._runner_task.done()

    async def start(self) -> bool:
        if self.is_running:
            return True

        if not self.settings.has_gemini_key:
            await self.send_json(
                StatusEvent(
                    state="fallback",
                    mode="fallback",
                    detail="Kein GEMINI_API_KEY hinterlegt – 0-€-Fallback aktiv.",
                ).model_dump()
            )
            return False

        allowed, snap = self.budget_guard.is_live_allowed()
        await self.send_json(snap.model_dump())
        if not allowed:
            await self.send_json(
                StatusEvent(
                    state="fallback",
                    mode="fallback",
                    detail=f"Monatsdeckel (${snap.limit_usd:.2f}) erreicht – 0-€-Fallback aktiv.",
                ).model_dump()
            )
            return False

        self._stop_event.clear()
        self._last_activity = time.monotonic()
        self._runner_task = asyncio.create_task(self._run_loop(), name="gemini-live-session")
        return True

    async def stop(self) -> None:
        self._stop_event.set()
        try:
            self._audio_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        if self._runner_task and not self._runner_task.done():
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
        self._runner_task = None

    async def push_pcm_audio(self, pcm_bytes: bytes) -> None:
        if not self.is_running:
            return
        self._last_activity = time.monotonic()
        if self._audio_queue.full():
            # Drop oldest frame to keep latency low
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        await self._audio_queue.put(pcm_bytes)

    async def signal_audio_end(self) -> None:
        self._last_activity = time.monotonic()
        self._audio_end_event.set()

    def _build_config(self) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=self.settings.voice_name
                    )
                )
            ),
            system_instruction=types.Content(
                parts=[types.Part.from_text(text=JARVIS_LIVE_SYSTEM_INSTRUCTION)]
            ),
            tools=_build_live_tools(),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )

    async def _run_loop(self) -> None:
        client = genai.Client(
            api_key=self.settings.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )
        models_to_try = [self.settings.live_model]
        if (
            self.settings.live_fallback_model
            and self.settings.live_fallback_model != self.settings.live_model
        ):
            models_to_try.append(self.settings.live_fallback_model)

        last_exc: Optional[Exception] = None
        for model_id in models_to_try:
            if self._stop_event.is_set():
                return
            await self.send_json(
                StatusEvent(
                    state="connecting",
                    mode="live",
                    model=model_id,
                    conversation_id=self.agy_bridge.conversation_id,
                    detail=f"Verbinde mit {model_id}…",
                ).model_dump()
            )
            try:
                config = self._build_config()
                async with client.aio.live.connect(model=model_id, config=config) as session:
                    self.active_model = model_id
                    self.budget_guard.record_session_start(model_id)
                    await self.send_json(self.budget_guard.snapshot().model_dump())
                    await self.send_json(
                        StatusEvent(
                            state="listening",
                            mode="live",
                            model=model_id,
                            conversation_id=self.agy_bridge.conversation_id,
                            detail="J.A.R.V.I.S. hört zu",
                        ).model_dump()
                    )
                    await self._pump_session(session, model_id)
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_exc = exc
                logger.warning("Gemini Live model %s failed: %s", model_id, exc)

        await self.send_json(
            StatusEvent(
                state="fallback",
                mode="fallback",
                detail=f"Live-API nicht erreichbar ({last_exc}) – 0-€-Fallback aktiv.",
            ).model_dump()
        )

    async def _pump_session(self, session: object, model_id: str) -> None:
        send_task = asyncio.create_task(self._audio_sender(session), name="live-audio-sender")
        recv_task = asyncio.create_task(
            self._response_receiver(session, model_id), name="live-response-receiver"
        )
        idle_task = asyncio.create_task(self._idle_watchdog(), name="live-idle-watchdog")

        done, pending = await asyncio.wait(
            [send_task, recv_task, idle_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        # Re-raise unexpected errors from receiver/sender
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, asyncio.CancelledError):
                raise exc

        await self.send_json(
            StatusEvent(
                state="idle",
                mode="live",
                model=model_id,
                conversation_id=self.agy_bridge.conversation_id,
                detail="Live-Session beendet",
            ).model_dump()
        )

    async def _idle_watchdog(self) -> None:
        timeout = max(30, self.settings.live_idle_timeout_sec)
        while not self._stop_event.is_set():
            await asyncio.sleep(5)
            if time.monotonic() - self._last_activity >= timeout:
                logger.info("Closing idle Gemini Live session after %ds", timeout)
                self._stop_event.set()
                await self.send_json(
                    WorkbenchEvent(
                        kind="step",
                        title="Auto-Standby",
                        detail="Audio-Session nach Inaktivität geschlossen (spart Kontingent).",
                        conversation_id=self.agy_bridge.conversation_id,
                    ).model_dump()
                )
                return

    async def _audio_sender(self, session: object) -> None:
        while not self._stop_event.is_set():
            if self._audio_end_event.is_set():
                self._audio_end_event.clear()
                await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]
            try:
                chunk = await asyncio.wait_for(self._audio_queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
            if chunk is None:
                return
            await session.send_realtime_input(  # type: ignore[attr-defined]
                audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
            )

    async def _response_receiver(self, session: object, model_id: str) -> None:
        async for response in session.receive():  # type: ignore[attr-defined]
            if self._stop_event.is_set():
                return

            self._last_activity = time.monotonic()

            # 1. Usage metadata accounting + hard cap check
            usage = getattr(response, "usage_metadata", None)
            if usage is not None:
                snap: BudgetSnapshot = self.budget_guard.record_gemini_usage_metadata(
                    model_id, usage
                )
                await self.send_json(snap.model_dump())
                if snap.capped:
                    logger.warning("Hard monthly budget cap reached ($%.2f)", snap.limit_usd)
                    await self.send_json(
                        StatusEvent(
                            state="fallback",
                            mode="fallback",
                            detail=f"Kostendeckel (${snap.limit_usd:.2f}) erreicht – schalte auf 0-€-Fallback.",
                        ).model_dump()
                    )
                    self._stop_event.set()
                    return

            # 2. Server content (audio chunks, transcripts, barge-in interrupt, turn_complete)
            sc = getattr(response, "server_content", None)
            if sc is not None:
                if getattr(sc, "interrupted", False):
                    await self.send_json(AudioInterruptEvent(reason="barge_in").model_dump())
                    await self.send_json(
                        StatusEvent(
                            state="listening",
                            mode="live",
                            model=model_id,
                            conversation_id=self.agy_bridge.conversation_id,
                        ).model_dump()
                    )

                in_tr = getattr(sc, "input_transcription", None)
                if in_tr and getattr(in_tr, "text", None):
                    await self.send_json(
                        TranscriptEvent(
                            role="user",
                            text=in_tr.text,
                            final=bool(getattr(in_tr, "finished", False)),
                        ).model_dump()
                    )

                out_tr = getattr(sc, "output_transcription", None)
                if out_tr and getattr(out_tr, "text", None):
                    await self.send_json(
                        TranscriptEvent(
                            role="assistant",
                            text=out_tr.text,
                            final=bool(getattr(out_tr, "finished", False)),
                        ).model_dump()
                    )

                model_turn = getattr(sc, "model_turn", None)
                if model_turn and getattr(model_turn, "parts", None):
                    sent_audio = False
                    for part in model_turn.parts:
                        inline = getattr(part, "inline_data", None)
                        if inline and getattr(inline, "data", None):
                            if not sent_audio:
                                sent_audio = True
                                await self.send_json(
                                    StatusEvent(
                                        state="speaking",
                                        mode="live",
                                        model=model_id,
                                        conversation_id=self.agy_bridge.conversation_id,
                                    ).model_dump()
                                )
                            await self.send_audio(inline.data)
                        elif getattr(part, "text", None):
                            await self.send_json(
                                TranscriptEvent(
                                    role="assistant",
                                    text=part.text,
                                    final=False,
                                ).model_dump()
                            )

                if getattr(sc, "turn_complete", False):
                    await self.send_json(
                        StatusEvent(
                            state="listening",
                            mode="live",
                            model=model_id,
                            conversation_id=self.agy_bridge.conversation_id,
                        ).model_dump()
                    )

            # 3. Tool calls -> delegate to real J.A.R.V.I.S. (agy) workbench!
            tool_call = getattr(response, "tool_call", None)
            if tool_call and getattr(tool_call, "function_calls", None):
                responses: list[types.FunctionResponse] = []
                for call in tool_call.function_calls:
                    fn_resp = await self._execute_tool_call(call, model_id)
                    responses.append(fn_resp)
                if responses:
                    await session.send_tool_response(function_responses=responses)  # type: ignore[attr-defined]

    async def _execute_tool_call(self, call: object, model_id: str) -> types.FunctionResponse:
        name = str(getattr(call, "name", ""))
        call_id = str(getattr(call, "id", ""))
        args = getattr(call, "args", None) or {}

        if name == "get_budget_status":
            snap = self.budget_guard.snapshot()
            await self.send_json(snap.model_dump())
            return types.FunctionResponse(
                id=call_id,
                name=name,
                response={
                    "month": snap.month,
                    "free_tier_mode": snap.free_tier_mode,
                    "estimated_usd": snap.spent_usd,
                    "limit_usd": snap.limit_usd,
                    "percent": snap.pct,
                    "total_tokens": snap.total_tokens,
                    "live_sessions": snap.live_sessions,
                },
            )

        if name == "reset_workbench_session":
            self.agy_bridge.reset_conversation()
            await self.send_json(
                WorkbenchEvent(
                    kind="step",
                    title="Neue Werkbank-Session",
                    detail="Gesprächskontext zurückgesetzt.",
                ).model_dump()
            )
            return types.FunctionResponse(
                id=call_id,
                name=name,
                response={"status": "reset_ok"},
            )

        if name == "ask_jarvis_workbench":
            task = str(args.get("task", "")).strip()
            requires_approval = bool(args.get("requires_approval", False))
            approval_reason = str(args.get("approval_reason", "")).strip()

            await self.send_json(
                StatusEvent(
                    state="building",
                    mode="live",
                    model=model_id,
                    conversation_id=self.agy_bridge.conversation_id,
                    detail=f"Werkbank arbeitet: {task[:80]}",
                ).model_dump()
            )

            async def _emit_wb(ev: WorkbenchEvent) -> None:
                await self.send_json(ev.model_dump())

            async def _emit_approval(ev: ApprovalRequestEvent) -> None:
                await self.send_json(ev.model_dump())

            result = await self.agy_bridge.run_task(
                task=task,
                emit_workbench=_emit_wb,
                emit_approval=_emit_approval,
                force_approval=requires_approval,
                approval_reason=approval_reason,
            )

            return types.FunctionResponse(
                id=call_id,
                name=name,
                response={
                    "ok": result.ok,
                    "spoken_summary": result.spoken_summary,
                    "conversation_id": result.conversation_id,
                    "error": result.error,
                },
            )

        return types.FunctionResponse(
            id=call_id,
            name=name,
            response={"error": f"Unbekanntes Tool: {name}"},
        )
