"""FastAPI WebSocket & HUD server for J.A.R.V.I.S. Voice Bridge."""

from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import logging
import time
import wave
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response
from google import genai
from google.genai import types as genai_types
from pydantic import BaseModel

from . import __version__
from .agy_bridge import AgyBridge
from .budget_guard import BudgetGuard
from .config import Settings, load_settings, update_env_file
from .gemini_live import GeminiLiveSession
from .google_fast import FastGoogleClient
from .ha_fast import CapeCoralReadOnlyHA, FastHomeAssistant
from .protocol import (
    ApprovalRequestEvent,
    ClientControlMessage,
    FallbackSpeechEvent,
    FileReadyEvent,
    PongEvent,
    StatusEvent,
    TranscriptEvent,
    WorkbenchEvent,
)
from .shares import FileShareStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("jarvis.server")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class SetupUnlockBody(BaseModel):
    code: str


class SetupSaveBody(BaseModel):
    code: str
    gemini_api_key: str
    monthly_budget_usd: Optional[float] = None


class VoiceSelectBody(BaseModel):
    voice_name: str


AVAILABLE_VOICES: list[dict[str, str]] = [
    # Männliche Stimmen (J.A.R.V.I.S.-Kandidaten zuerst)
    {"name": "Algieba", "label": "♂ Algieba — geschmeidig & kultiviert (Film-J.A.R.V.I.S.-Tipp)"},
    {"name": "Sadaltager", "label": "♂ Sadaltager — gebildet & souverän (Butler-Tipp)"},
    {"name": "Orus", "label": "♂ Orus — ruhig, bestimmt, tief"},
    {"name": "Enceladus", "label": "♂ Enceladus — weich & entspannt tief"},
    {"name": "Charon", "label": "♂ Charon — informativ & sachlich"},
    {"name": "Iapetus", "label": "♂ Iapetus — sehr klar & präzise"},
    {"name": "Alnilam", "label": "♂ Alnilam — souverän & kraftvoll"},
    {"name": "Schedar", "label": "♂ Schedar — gleichmäßig & professionell"},
    {"name": "Rasalgethi", "label": "♂ Rasalgethi — informativ & ruhig"},
    {"name": "Umbriel", "label": "♂ Umbriel — locker & angenehm"},
    {"name": "Algenib", "label": "♂ Algenib — markant & leicht rau"},
    {"name": "Achird", "label": "♂ Achird — freundlich & warm"},
    {"name": "Zubenelgenubi", "label": "♂ Zubenelgenubi — entspannt & lässig"},
    {"name": "Sadachbia", "label": "♂ Sadachbia — lebendig"},
    {"name": "Fenrir", "label": "♂ Fenrir — dynamisch & energiegeladen"},
    {"name": "Puck", "label": "♂ Puck — frisch & lebhaft"},
    # Weibliche Stimmen (F.R.I.D.A.Y.-Style)
    {"name": "Kore", "label": "♀ Kore — bestimmt & glasklar (F.R.I.D.A.Y.-Tipp)"},
    {"name": "Aoede", "label": "♀ Aoede — locker & warm"},
    {"name": "Zephyr", "label": "♀ Zephyr — hell & modern"},
    {"name": "Despina", "label": "♀ Despina — geschmeidig & angenehm"},
    {"name": "Erinome", "label": "♀ Erinome — sehr klar"},
    {"name": "Sulafat", "label": "♀ Sulafat — warm & ruhig"},
    {"name": "Gacrux", "label": "♀ Gacrux — reif & souverän"},
    {"name": "Vindemiatrix", "label": "♀ Vindemiatrix — sanft"},
    {"name": "Achernar", "label": "♀ Achernar — weich & leise"},
    {"name": "Callirrhoe", "label": "♀ Callirrhoe — entspannt"},
    {"name": "Autonoe", "label": "♀ Autonoe — hell & freundlich"},
    {"name": "Leda", "label": "♀ Leda — jugendlich"},
    {"name": "Laomedeia", "label": "♀ Laomedeia — lebhaft"},
    {"name": "Pulcherrima", "label": "♀ Pulcherrima — direkt & klar"},
]
VALID_VOICE_NAMES = {v["name"] for v in AVAILABLE_VOICES}


def _pcm24k_to_wav(pcm_bytes: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _token_matches(expected: str, supplied: Optional[str]) -> bool:
    if not expected:
        return False
    if not supplied:
        return False
    return hmac.compare_digest(expected.strip(), supplied.strip())


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    cfg = settings or load_settings()
    cfg.ensure_data_dir()

    budget_guard = BudgetGuard(
        db_path=cfg.data_dir / "usage.db",
        monthly_budget_usd=cfg.monthly_budget_usd,
        warn_threshold_pct=cfg.warn_threshold_pct,
        free_tier_mode=cfg.free_tier_mode,
    )
    share_store = FileShareStore(
        shares_file=cfg.data_dir / "shares.json",
        public_base_url=cfg.public_base_url,
    )
    agy_bridge = AgyBridge(
        agy_bin=cfg.agy_bin,
        cwd=cfg.agy_cwd,
        data_dir=cfg.data_dir,
        timeout_sec=cfg.agy_timeout_sec,
        share_store=share_store,
    )
    ha_fast = FastHomeAssistant()
    ha_capecoral = CapeCoralReadOnlyHA()
    google_fast = FastGoogleClient()

    app = FastAPI(title="J.A.R.V.I.S. Voice Bridge", version=__version__)
    app.state.settings = cfg
    app.state.budget_guard = budget_guard
    app.state.agy_bridge = agy_bridge
    app.state.share_store = share_store
    app.state.ha_fast = ha_fast
    app.state.ha_capecoral = ha_capecoral
    app.state.google_fast = google_fast

    # Sliding-window brute-force guard for public HTTPS/WSS tunnel exposure
    auth_failures: dict[str, deque[float]] = defaultdict(deque)
    AUTH_WINDOW_SEC = 300.0
    AUTH_MAX_FAILURES = 10

    def _client_ip(headers: object, direct_host: Optional[str]) -> str:
        xff = ""
        if hasattr(headers, "get"):
            xff = str(headers.get("cf-connecting-ip") or headers.get("x-forwarded-for") or "")
        if xff:
            return xff.split(",")[0].strip()
        return direct_host or "unknown"

    def _check_rate_limit(ip: str) -> None:
        now = time.monotonic()
        q = auth_failures[ip]
        while q and (now - q[0]) > AUTH_WINDOW_SEC:
            q.popleft()
        if len(q) >= AUTH_MAX_FAILURES:
            raise HTTPException(
                status_code=429,
                detail="Zu viele fehlgeschlagene Anmeldeversuche. Bitte 5 Minuten warten.",
            )

    def _record_auth_failure(ip: str) -> None:
        now = time.monotonic()
        q = auth_failures[ip]
        q.append(now)
        while q and (now - q[0]) > AUTH_WINDOW_SEC:
            q.popleft()

    def verify_http_token(
        request: Request,
        authorization: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> None:
        ip = _client_ip(request.headers, request.client.host if request.client else None)
        _check_rate_limit(ip)
        supplied = token
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not _token_matches(cfg.bridge_token, supplied):
            _record_auth_failure(ip)
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.get("/health")
    async def health() -> dict:
        allowed, snap = budget_guard.is_live_allowed()
        return {
            "status": "ok",
            "version": __version__,
            "live_ready": cfg.has_gemini_key and allowed,
            "free_tier_mode": cfg.free_tier_mode,
            "model": cfg.live_model,
            "voice": cfg.voice_name,
            "budget_capped": snap.capped,
        }

    @app.get("/api/budget", dependencies=[Depends(verify_http_token)])
    async def get_budget() -> dict:
        return budget_guard.snapshot().model_dump()

    @app.get("/api/workbench/history", dependencies=[Depends(verify_http_token)])
    async def get_history() -> dict:
        return {
            "conversation_id": agy_bridge.conversation_id,
            "items": agy_bridge.recent_history(),
        }

    # --- Time-limited cryptographically-signed one-tap file downloads ---
    @app.get("/dl/{share_id}/{filename}")
    async def download_shared_file(share_id: str, filename: str) -> FileResponse:
        entry = share_store.lookup(share_id, filename)
        if not entry:
            raise HTTPException(status_code=404, detail="Datei nicht gefunden")
        if time.time() > float(entry.get("expires_at", 0)):
            raise HTTPException(status_code=410, detail="Download-Link abgelaufen")
        target = Path(entry["path"])
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Datei nicht mehr vorhanden")
        return FileResponse(
            path=target,
            filename=filename,
            media_type=entry.get("media_type") or "application/octet-stream",
        )

    @app.get("/api/voices", dependencies=[Depends(verify_http_token)])
    async def list_voices() -> dict:
        return {"current": cfg.voice_name, "voices": AVAILABLE_VOICES}

    @app.post("/api/voice/select", dependencies=[Depends(verify_http_token)])
    async def select_voice(body: VoiceSelectBody) -> dict:
        name = body.voice_name.strip()
        if name not in VALID_VOICE_NAMES:
            raise HTTPException(status_code=400, detail=f"Unbekannte Stimme: {name}")
        cfg.voice_name = name
        update_env_file(cfg.target_env_file, {"JARVIS_VOICE_NAME": name})
        logger.info("Voice switched to %s", name)
        return {"ok": True, "voice": name}

    @app.get("/api/voice/preview", dependencies=[Depends(verify_http_token)])
    async def preview_voice(voice: str = Query(...)) -> Response:
        name = voice.strip()
        if name not in VALID_VOICE_NAMES:
            raise HTTPException(status_code=400, detail=f"Unbekannte Stimme: {name}")
        if not cfg.has_gemini_key:
            raise HTTPException(status_code=400, detail="Kein GEMINI_API_KEY konfiguriert")

        client = genai.Client(
            api_key=cfg.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )
        live_cfg = genai_types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=genai_types.SpeechConfig(
                voice_config=genai_types.VoiceConfig(
                    prebuilt_voice_config=genai_types.PrebuiltVoiceConfig(voice_name=name)
                )
            ),
            system_instruction=genai_types.Content(
                parts=[
                    genai_types.Part.from_text(
                        text="Sprich exakt den folgenden deutschen Satz ruhig und souverän nach, ohne Zusätze."
                    )
                ]
            ),
        )
        pcm_chunks: list[bytes] = []
        async with client.aio.live.connect(model=cfg.live_model, config=live_cfg) as session:
            await session.send_client_content(
                turns=[
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": "Guten Tag, Boss. Alle Systeme im Haus laufen im grünen Bereich. Womit legen wir los?"
                            }
                        ],
                    }
                ],
                turn_complete=True,
            )
            async for resp in session.receive():
                sc = getattr(resp, "server_content", None)
                if sc and getattr(sc, "model_turn", None):
                    for part in sc.model_turn.parts:
                        inline = getattr(part, "inline_data", None)
                        if inline and getattr(inline, "data", None):
                            pcm_chunks.append(inline.data)

        if not pcm_chunks:
            raise HTTPException(status_code=502, detail="Keine Audio-Antwort erhalten")
        return Response(content=_pcm24k_to_wav(b"".join(pcm_chunks)), media_type="audio/wav")

    @app.get("/", response_class=HTMLResponse)
    async def web_hud() -> HTMLResponse:
        index_path = WEB_DIR / "index.html"
        if not index_path.is_file():
            return HTMLResponse("<h1>J.A.R.V.I.S. Voice Bridge</h1><p>HUD missing.</p>")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    # --- One-time PIN-protected mobile setup workbench ---
    setup_code_file = cfg.data_dir / "setup_code.txt"

    def _verify_setup_code(supplied: str) -> None:
        if not setup_code_file.is_file():
            raise HTTPException(
                status_code=403,
                detail="Setup ist gesperrt (bereits abgeschlossen oder nicht aktiviert).",
            )
        expected = setup_code_file.read_text(encoding="utf-8").strip()
        if not _token_matches(expected, supplied):
            raise HTTPException(status_code=401, detail="Ungültiger Setup-Code.")

    @app.get("/setup", response_class=HTMLResponse)
    async def setup_page() -> HTMLResponse:
        if not setup_code_file.is_file():
            return HTMLResponse(
                "<body style='background:#050a14;color:#e2e8f0;font-family:sans-serif;padding:24px'>"
                "<h2>J.A.R.V.I.S. Setup abgeschlossen</h2>"
                "<p>Die Einmal-Einrichtung ist bereits gesperrt.</p></body>",
                status_code=403,
            )
        setup_path = WEB_DIR / "setup.html"
        return HTMLResponse(setup_path.read_text(encoding="utf-8"))

    @app.post("/api/setup/unlock")
    async def setup_unlock(body: SetupUnlockBody, request: Request) -> dict:
        ip = _client_ip(request.headers, request.client.host if request.client else None)
        _check_rate_limit(ip)
        try:
            _verify_setup_code(body.code)
        except HTTPException as exc:
            if exc.status_code == 401:
                _record_auth_failure(ip)
            raise
        return {
            "ok": True,
            "bridge_token": cfg.bridge_token,
            "monthly_budget_usd": budget_guard.monthly_budget_usd,
            "live_ready": cfg.has_gemini_key,
        }

    @app.post("/api/setup/save")
    async def setup_save(body: SetupSaveBody, request: Request) -> dict:
        ip = _client_ip(request.headers, request.client.host if request.client else None)
        _check_rate_limit(ip)
        try:
            _verify_setup_code(body.code)
        except HTTPException as exc:
            if exc.status_code == 401:
                _record_auth_failure(ip)
            raise
        api_key = body.gemini_api_key.strip()
        if len(api_key) < 10:
            raise HTTPException(status_code=400, detail="API-Key sieht ungültig aus.")

        updates = {"GEMINI_API_KEY": api_key}
        if body.monthly_budget_usd is not None and body.monthly_budget_usd > 0:
            limit = round(float(body.monthly_budget_usd), 2)
            updates["JARVIS_MONTHLY_BUDGET_USD"] = f"{limit:.2f}"
            cfg.monthly_budget_usd = limit
            budget_guard.monthly_budget_usd = limit

        update_env_file(cfg.target_env_file, updates)
        cfg.gemini_api_key = api_key

        # Self-lock immediately after successful setup
        if setup_code_file.is_file():
            setup_code_file.unlink()

        logger.info("One-time setup completed and locked; Gemini Live key configured.")
        return {
            "ok": True,
            "live_ready": cfg.has_gemini_key,
            "monthly_budget_usd": budget_guard.monthly_budget_usd,
        }

    # --- One-time PIN-protected Play Store upload keystore handoff (/keystore) ---
    keystore_code_file = cfg.data_dir / "keystore_code.txt"

    def _verify_keystore_code(supplied: str) -> None:
        if not keystore_code_file.is_file():
            raise HTTPException(status_code=403, detail="Keystore-Übergabe ist gesperrt.")
        expected = keystore_code_file.read_text(encoding="utf-8").strip()
        if not _token_matches(expected, supplied):
            raise HTTPException(status_code=401, detail="Ungültiger Einmal-Code.")

    @app.get("/keystore", response_class=HTMLResponse)
    async def keystore_page() -> HTMLResponse:
        if not keystore_code_file.is_file():
            return HTMLResponse(
                "<body style='background:#050a14;color:#e2e8f0;font-family:sans-serif;padding:24px'>"
                "<h2>Keystore-Übergabe gesperrt</h2></body>",
                status_code=403,
            )
        return HTMLResponse((WEB_DIR / "keystore.html").read_text(encoding="utf-8"))

    @app.post("/api/keystore/unlock")
    async def keystore_unlock(body: SetupUnlockBody, request: Request) -> dict:
        ip = _client_ip(request.headers, request.client.host if request.client else None)
        _check_rate_limit(ip)
        try:
            _verify_keystore_code(body.code)
        except HTTPException as exc:
            if exc.status_code == 401:
                _record_auth_failure(ip)
            raise

        ks_file = Path.home() / ".gemini" / "jarvis-upload.keystore"
        ks_env = Path.home() / ".gemini" / "jarvis-upload.env"
        if not ks_file.is_file() or not ks_env.is_file():
            raise HTTPException(status_code=404, detail="Upload-Keystore noch nicht erzeugt.")

        env_vals: dict[str, str] = {}
        for line in ks_env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env_vals[k.strip()] = v.strip()

        b64 = base64.b64encode(ks_file.read_bytes()).decode("ascii")
        return {
            "ok": True,
            "secrets": {
                "ANDROID_KEYSTORE_BASE64": b64,
                "ANDROID_KEYSTORE_PASSWORD": env_vals.get("ANDROID_KEYSTORE_PASSWORD", ""),
                "ANDROID_KEY_ALIAS": env_vals.get("ANDROID_KEY_ALIAS", "jarvis-upload"),
                "ANDROID_KEY_PASSWORD": env_vals.get("ANDROID_KEY_PASSWORD", ""),
            },
        }

    @app.post("/api/keystore/lock")
    async def keystore_lock(body: SetupUnlockBody) -> dict:
        _verify_keystore_code(body.code)
        if keystore_code_file.is_file():
            keystore_code_file.unlink()
        logger.info("Keystore handoff page permanently locked.")
        return {"ok": True}

    @app.websocket("/ws")
    async def voice_ws(ws: WebSocket, token: Optional[str] = Query(default=None)) -> None:
        ip = _client_ip(ws.headers, ws.client.host if ws.client else None)
        try:
            _check_rate_limit(ip)
        except HTTPException:
            await ws.close(code=4429, reason="Rate limited")
            return

        auth_header = ws.headers.get("authorization", "")
        supplied = token
        if auth_header.lower().startswith("bearer "):
            supplied = auth_header[7:].strip()

        await ws.accept()
        if not supplied:
            # Allow Web HUD to send {"type":"auth","token":"..."} as first frame so token stays out of access logs
            try:
                first_raw = await asyncio.wait_for(ws.receive_text(), timeout=5.0)
                first_msg = json.loads(first_raw)
                if first_msg.get("type") == "auth":
                    supplied = str(first_msg.get("token") or "")
            except Exception:
                pass

        if not _token_matches(cfg.bridge_token, supplied):
            _record_auth_failure(ip)
            await ws.close(code=4401, reason="Unauthorized")
            return

        logger.info("HUD/Android client connected")

        async def send_json_safe(payload: dict) -> None:
            try:
                await ws.send_json(payload)
            except Exception:
                pass

        async def send_audio_safe(pcm_bytes: bytes) -> None:
            try:
                await ws.send_bytes(pcm_bytes)
            except Exception:
                pass

        live_session = GeminiLiveSession(
            settings=cfg,
            budget_guard=budget_guard,
            agy_bridge=agy_bridge,
            ha_fast=ha_fast,
            ha_capecoral=ha_capecoral,
            google_fast=google_fast,
            send_audio=send_audio_safe,
            send_json=send_json_safe,
        )

        # Send initial budget & idle state immediately
        allowed, snap = budget_guard.is_live_allowed()
        await send_json_safe(snap.model_dump())
        await send_json_safe(
            StatusEvent(
                state="idle" if (cfg.has_gemini_key and allowed) else "fallback",
                mode="live" if (cfg.has_gemini_key and allowed) else "fallback",
                model=cfg.live_model,
                conversation_id=agy_bridge.conversation_id,
                detail="Verbunden mit J.A.R.V.I.S.",
            ).model_dump()
        )

        async def _handle_text_prompt(prompt_text: str) -> None:
            """0-€ fallback & typed workbench path: directly runs agy and returns spoken summary."""
            await send_json_safe(
                TranscriptEvent(role="user", text=prompt_text, final=True).model_dump()
            )
            await send_json_safe(
                StatusEvent(
                    state="building",
                    mode="fallback",
                    conversation_id=agy_bridge.conversation_id,
                    detail="J.A.R.V.I.S. Werkbank arbeitet…",
                ).model_dump()
            )

            async def _emit_wb(ev: WorkbenchEvent) -> None:
                await send_json_safe(ev.model_dump())

            async def _emit_approval(ev: ApprovalRequestEvent) -> None:
                await send_json_safe(ev.model_dump())

            async def _emit_file(ev: FileReadyEvent) -> None:
                await send_json_safe(ev.model_dump())

            res = await agy_bridge.run_task(
                task=prompt_text,
                emit_workbench=_emit_wb,
                emit_approval=_emit_approval,
                emit_file=_emit_file,
            )
            await send_json_safe(
                TranscriptEvent(role="assistant", text=res.spoken_summary, final=True).model_dump()
            )
            await send_json_safe(FallbackSpeechEvent(text=res.spoken_summary).model_dump())
            await send_json_safe(
                StatusEvent(
                    state="idle",
                    mode="fallback",
                    conversation_id=res.conversation_id,
                    detail="Bereit",
                ).model_dump()
            )

        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break

                if msg.get("bytes") is not None:
                    await live_session.push_pcm_audio(msg["bytes"])
                    continue

                raw_text = msg.get("text")
                if not raw_text:
                    continue

                try:
                    ctrl = ClientControlMessage.model_validate(json.loads(raw_text))
                except Exception as exc:
                    await send_json_safe(
                        StatusEvent(state="error", detail=f"Ungültige Nachricht: {exc}").model_dump()
                    )
                    continue

                if ctrl.type == "ping":
                    await send_json_safe(PongEvent().model_dump())
                elif ctrl.type == "get_budget":
                    await send_json_safe(budget_guard.snapshot().model_dump())
                elif ctrl.type == "start_live":
                    if ctrl.mode == "fallback":
                        await live_session.stop()
                        await send_json_safe(
                            StatusEvent(
                                state="fallback",
                                mode="fallback",
                                conversation_id=agy_bridge.conversation_id,
                                detail="0-€-Fallback-Modus aktiv",
                            ).model_dump()
                        )
                    else:
                        await live_session.start()
                elif ctrl.type == "stop_live":
                    await live_session.stop()
                    await send_json_safe(
                        StatusEvent(
                            state="idle",
                            mode="live",
                            model=cfg.live_model,
                            conversation_id=agy_bridge.conversation_id,
                            detail="Standby",
                        ).model_dump()
                    )
                elif ctrl.type == "audio_end":
                    await live_session.signal_audio_end()
                elif ctrl.type == "text_prompt" and ctrl.text:
                    asyncio.create_task(_handle_text_prompt(ctrl.text.strip()))
                elif ctrl.type == "approval_response" and ctrl.approval_id is not None:
                    agy_bridge.resolve_approval(ctrl.approval_id, bool(ctrl.approved))
                elif ctrl.type == "new_conversation":
                    agy_bridge.reset_conversation()
                    await send_json_safe(
                        WorkbenchEvent(
                            kind="step",
                            title="Neue Session",
                            detail="Werkbank-Kontext zurückgesetzt.",
                        ).model_dump()
                    )
        except WebSocketDisconnect:
            pass
        finally:
            await live_session.stop()
            logger.info("HUD/Android client disconnected")

    return app


app = create_app()
