"""Gemini Live API real-time audio session with NON_BLOCKING fast HA & agy workbench tools."""

from __future__ import annotations

import asyncio
import logging
import math
import struct
import time
from typing import Awaitable, Callable, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .agy_bridge import AgyBridge
from .budget_guard import BudgetGuard
from .config import Settings
from .google_fast import FastGoogleClient
from .ha_fast import CapeCoralReadOnlyHA, FastHomeAssistant
from .protocol import (
    ApprovalRequestEvent,
    AudioInterruptEvent,
    BudgetSnapshot,
    FileReadyEvent,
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
2. DU KENNST ANDYS GESAMTES ZUHAUSE NATÜRLICH – frage Andy NIEMALS nach Sensor-Namen oder Entity-IDs! Wähle einfach das passende Schnell-Tool (<0,3s):
   - **Gesamtüberblick / wer ist da / alle Raum-Temperaturen / Serverraum:** `get_home_summary` (nenne bei Temperaturen IMMER zuerst `ist_c`, nicht `soll_c`!).
   - **Bestimmter Raum (Licht an/aus?, Temperatur?, Fenster?, Geräte?):** `get_room_status(room)`! Verfügbare Räume: Wohnzimmer, Küche, Esszimmer, Büro, Schlafzimmer, Bad Oben, Bad Unten, Dominic, Leonie, Phillip, Flur, Gang Oben, Garage, Werkstatt, Serverraum, Waschküche, Keller, Heizung, Garten, Eingang, Haustür.
   - **Auto / Audi Q8 e-tron (Reichweite, Akku, Laden, abgeschlossen?, Standort, Standheizung):** `get_car_status()`!
   - **PV / Solar / Strom / Wärmepumpe / Wasser / Saugroboter (Roooobert, Saubääär) / Garage / Waschmaschine / Geschirrspüler:** `get_energy_and_appliances()`!
   - **Sonstige Sensoren oder Geräte finden:** `search_ha_entities(query)` (versteht deutsche & englische Synonyme!).
   - **Geräte zu Hause schalten (Licht, Schalter, Szene):** Erst `get_room_status` oder `search_ha_entities` für die exakte `entity_id`, dann `call_ha_service`.
3. Für das Haus in **Cape Coral (Florida)** nutze `get_capecoral_summary` und `search_capecoral_entities`!
   - **STRIKT READ-ONLY:** Cape Coral darf NUR ausgelesen werden. Schalte dort NIEMALS etwas und delegiere KEINE Schalt- oder Schreibbefehle für Cape Coral an die Werkbank! Wenn Andy etwas in Cape Coral schalten will, sage freundlich, dass Cape Coral bewusst auf Nur-Lesen eingestellt ist.
   - Nenne Temperaturen in Cape Coral auf Deutsch primär in **°C** (optional °F in Klammern).
4. Für Google Drive, Google Kalender, Gmail und Tagesbriefing nutze die schnellen Google-Tools (`google_drive_list`, `google_drive_search`, `google_drive_read`, `google_daily_briefing`, `google_gmail_search`)!
   - WICHTIG zu Google Drive: Du hast vollen **Lese- und Suchzugriff** (`drive.readonly`) auf Andys Google Drive! Nur das **Hochladen / Ablegen** neuer Dateien in Google Drive ist noch nicht freigeschaltet — weise Andy ehrlich darauf hin, dass Lesen/Suchen sofort geht und Schreiben auf Wunsch per OAuth-Upgrade ergänzt werden kann.
5. Für echtes Bauen, Programmieren, Dateien/PDFs lokal erstellen, Dashboards/Automationen erstellen, GitHub oder tiefe Web-Recherche nutze `ask_jarvis_workbench`!
   - Sag Andy vorher in einem kurzen Satz Bescheid (z. B. „Ich starte das im Hintergrund auf der Werkbank, Boss – du kannst gerne weiterreden.“).
   - Das Tool läuft asynchron im Hintergrund; du bleibst währenddessen voll ansprechbar!
6. Wenn eine Aktion riskant ist (Neustart Home Assistant/Server, Löschen von Dateien/Automationen, Alarmsirene, Haustür aufschließen, Tailscale), nutze `ask_jarvis_workbench` mit `requires_approval=true`.
7. Wenn Andy nach seinem Budget oder Verbrauch fragt, nutze `get_budget_status` und weise darauf hin, ob er im kostenlosen Free Tier (0 € echt) ist.
8. Wenn Andy sich verabschiedet oder das Gespräch beenden will (z. B. „Danke Jarvis, das war's“, „Ende“, „Standby“, „Tschüss“, „Schlafmodus“), verabschiede dich kurz (z. B. „Jederzeit, Boss.“) und rufe `end_voice_session` auf, damit die App sauber zurück in den „Hey Jarvis“-Standby geht.
""".strip()


def _build_live_tools() -> list[types.Tool]:
    nb = types.Behavior.NON_BLOCKING

    get_home_summary = types.FunctionDeclaration(
        name="get_home_summary",
        description=(
            "Blitzschneller (<0,3s) Live-Überblick über Andys Zuhause: Anwesenheit, "
            "Abwesenheitsmodus, Haustürschloss, offene Türen/Fenster, eingeschaltete Lichter, "
            "Homeserver-Warnung, EDV-Rack-Leistung, Batteriewarnungen, Wasserverbrauch & Temperaturen."
        ),
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    get_room_status = types.FunctionDeclaration(
        name="get_room_status",
        description=(
            "Blitzschneller (<0,3s) Live-Status eines beliebigen Raums in Andys Haus: "
            "Ist- & Soll-Temperatur, alle Lichter (an/aus + entity_id zum Schalten), "
            "Türen/Fenster/Bewegung, Schalter, Schlösser, Tore & Mediaplayer."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "room": types.Schema(
                    type=types.Type.STRING,
                    description=(
                        "Raumname auf Deutsch, z. B. 'Wohnzimmer', 'Küche', 'Büro', 'Schlafzimmer', "
                        "'Bad Oben', 'Bad Unten', 'Dominic', 'Leonie', 'Phillip', 'Garage', "
                        "'Werkstatt', 'Serverraum', 'Waschküche', 'Keller', 'Garten', 'Flur'."
                    ),
                )
            },
            required=["room"],
        ),
        behavior=nb,
    )

    get_car_status = types.FunctionDeclaration(
        name="get_car_status",
        description=(
            "Blitzschneller (<0,3s) Live-Status von Andys Auto (Audi Q8 e-tron): "
            "Reichweite (km), Akku-Ladestand (%), Ladeziel, Ladestatus, Stecker, Ladeleistung, "
            "Kilometerstand, Standort (zuhause/unterwegs), verriegelt, offene Türen/Fenster, Standheizung."
        ),
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    get_energy_and_appliances = types.FunctionDeclaration(
        name="get_energy_and_appliances",
        description=(
            "Blitzschneller (<0,3s) Live-Status von PV/Solar-Anlage (Erzeugung, Prognose heute/morgen, "
            "bester PV-Slot, Ersparnis CHF), Wärmepumpe, Warmwasser, Wasserverbrauch (Tag/Woche/Monat), "
            "Garagentor, Saugroboter (Roooobert, Saubääär), Geschirrspüler, Waschmaschine & Trockner."
        ),
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    search_ha_entities = types.FunctionDeclaration(
        name="search_ha_entities",
        description="Sucht blitzschnell (<0,3s) beliebige Home-Assistant-Sensoren, Schalter oder Lichter nach Name oder Raum.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(
                    type=types.Type.STRING,
                    description="Suchbegriff, z. B. 'wohnzimmer licht', 'keller temperatur', 'proxmox', 'garage'.",
                )
            },
            required=["query"],
        ),
        behavior=nb,
    )

    call_ha_service = types.FunctionDeclaration(
        name="call_ha_service",
        description=(
            "Schaltet blitzschnell (<0,3s) ein sicheres Home-Assistant-Gerät (z. B. light.turn_on, "
            "light.turn_off, switch.turn_on, switch.turn_off, scene.turn_on, climate.set_temperature)."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "domain": types.Schema(type=types.Type.STRING, description="z. B. light, switch, scene, cover"),
                "service": types.Schema(type=types.Type.STRING, description="z. B. turn_on, turn_off, toggle"),
                "entity_id": types.Schema(type=types.Type.STRING, description="Exakte Home Assistant entity_id"),
            },
            required=["domain", "service", "entity_id"],
        ),
        behavior=nb,
    )

    ask_workbench = types.FunctionDeclaration(
        name="ask_jarvis_workbench",
        description=(
            "Startet eine größere Aufgabe asynchron im Hintergrund auf J.A.R.V.I.S.' Werkbank "
            "(Antigravity / agy) für Code, Dateien, Home-Assistant-Automationen/Dashboards bauen, "
            "Google Kalender/Gmail, GitHub oder tiefgehende Server-Diagnose."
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
        behavior=nb,
    )

    get_budget = types.FunctionDeclaration(
        name="get_budget_status",
        description="Gibt den aktuellen monatlichen Token- und Budgetverbrauch der Voice-Bridge zurück.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    reset_session = types.FunctionDeclaration(
        name="reset_workbench_session",
        description="Startet eine frische Werkbank-Konversation für ein komplett neues Thema.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    google_drive_list = types.FunctionDeclaration(
        name="google_drive_list",
        description="Listet Dateien und Ordner in Andys Google Drive auf (Standard: Hauptordner 'root' oder eine folder_id).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "folder_id": types.Schema(type=types.Type.STRING, description="Ordner-ID oder 'root'"),
            },
        ),
        behavior=nb,
    )

    google_drive_search = types.FunctionDeclaration(
        name="google_drive_search",
        description="Sucht Dateien und Ordner in Andys Google Drive nach Dateiname oder Volltext.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "name_contains": types.Schema(type=types.Type.STRING, description="Teil des Dateinamens"),
                "full_text": types.Schema(type=types.Type.STRING, description="Suchbegriff im Inhalt"),
            },
        ),
        behavior=nb,
    )

    google_drive_read = types.FunctionDeclaration(
        name="google_drive_read",
        description="Liest Textinhalt aus einer Google-Drive-Datei (Google Docs, Text, Markdown, CSV) anhand der file_id.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "file_id": types.Schema(type=types.Type.STRING, description="Google-Drive-Datei-ID"),
            },
            required=["file_id"],
        ),
        behavior=nb,
    )

    google_daily_briefing = types.FunctionDeclaration(
        name="google_daily_briefing",
        description="Gibt blitzschnell Andys Google-Kalender-Termine und wichtige ungelesene E-Mails für heute/morgen zurück.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "hours": types.Schema(type=types.Type.INTEGER, description="Zeitraum in Stunden (Standard 24)"),
            },
        ),
        behavior=nb,
    )

    google_gmail_search = types.FunctionDeclaration(
        name="google_gmail_search",
        description="Durchsucht Andys Gmail-Postfach (z. B. 'is:unread', 'from:...', 'Rechnung').",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(type=types.Type.STRING, description="Gmail-Suchabfrage"),
            },
            required=["query"],
        ),
        behavior=nb,
    )

    get_capecoral_summary = types.FunctionDeclaration(
        name="get_capecoral_summary",
        description=(
            "Strikt READ-ONLY Live-Überblick über das Haus in Cape Coral (Florida): "
            "Wetter, Außentemperatur, Klimaanlage/Thermostat, Pool- & Spa-Temperatur (°C & °F), "
            "Haustürschloss, Türsensoren und eingeschaltete Lichter."
        ),
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    search_capecoral_entities = types.FunctionDeclaration(
        name="search_capecoral_entities",
        description="Strikt READ-ONLY Suche nach Sensoren, Geräten oder Zuständen im Home Assistant Cape Coral.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(
                    type=types.Type.STRING,
                    description="Suchbegriff für Cape Coral, z. B. 'pool', 'lanai', 'garage', 'thermostat', 'light'.",
                )
            },
            required=["query"],
        ),
        behavior=nb,
    )

    end_voice_session = types.FunctionDeclaration(
        name="end_voice_session",
        description="Beendet die aktive Live-Sprachsession und schaltet das Handy sauber zurück in den „Hey Jarvis“-Standby.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        behavior=nb,
    )

    return [
        types.Tool(
            function_declarations=[
                get_home_summary,
                get_room_status,
                get_car_status,
                get_energy_and_appliances,
                search_ha_entities,
                call_ha_service,
                get_capecoral_summary,
                search_capecoral_entities,
                google_drive_list,
                google_drive_search,
                google_drive_read,
                google_daily_briefing,
                google_gmail_search,
                ask_workbench,
                get_budget,
                reset_session,
                end_voice_session,
            ]
        )
    ]


class GeminiLiveSession:
    """Manages one active bidirectional audio session between the client and Gemini Live API."""

    def __init__(
        self,
        settings: Settings,
        budget_guard: BudgetGuard,
        agy_bridge: AgyBridge,
        ha_fast: FastHomeAssistant,
        ha_capecoral: CapeCoralReadOnlyHA,
        google_fast: FastGoogleClient,
        send_audio: Callable[[bytes], Awaitable[None]],
        send_json: Callable[[dict], Awaitable[None]],
    ) -> None:
        self.settings = settings
        self.budget_guard = budget_guard
        self.agy_bridge = agy_bridge
        self.ha_fast = ha_fast
        self.ha_capecoral = ha_capecoral
        self.google_fast = google_fast
        self.send_audio = send_audio
        self.send_json = send_json

        self._audio_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=200)
        self._audio_end_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._runner_task: Optional[asyncio.Task[None]] = None
        self._tool_tasks: set[asyncio.Task[None]] = set()
        self._send_lock = asyncio.Lock()
        self._last_activity = time.monotonic()
        self._last_state: str = ""
        self._sess_prev_prompt_audio: int = 0
        self._sess_prev_prompt_text: int = 0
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
        for t in list(self._tool_tasks):
            t.cancel()
        if self._tool_tasks:
            await asyncio.gather(*self._tool_tasks, return_exceptions=True)
            self._tool_tasks.clear()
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
        # Only reset idle timer when real speech energy is present (not continuous silence!)
        if len(pcm_bytes) >= 64:
            step = 8
            n = len(pcm_bytes) // 2
            sq_sum = 0.0
            cnt = 0
            for idx in range(0, n, step):
                sample = struct.unpack_from("<h", pcm_bytes, idx * 2)[0]
                sq_sum += sample * sample
                cnt += 1
            if cnt > 0 and math.sqrt(sq_sum / cnt) >= 420.0:
                self._last_activity = time.monotonic()
        if self._audio_queue.full():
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
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    disabled=False,
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    prefix_padding_ms=200,
                    silence_duration_ms=700,
                ),
                activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            ),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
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
                    self._sess_prev_prompt_audio = 0
                    self._sess_prev_prompt_text = 0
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

        # Cancel any background tool tasks belonging to this closed session
        for t in list(self._tool_tasks):
            t.cancel()
        if self._tool_tasks:
            await asyncio.gather(*self._tool_tasks, return_exceptions=True)
            self._tool_tasks.clear()

        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, asyncio.CancelledError):
                # Treat normal WebSocket close (1000) cleanly without alarming tracebacks
                if isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) == 1000:
                    logger.info("Gemini Live upstream closed cleanly (1000)")
                else:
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
            # Don't idle-timeout while a background workbench task is actively running
            if self._tool_tasks:
                self._last_activity = time.monotonic()
                continue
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
                async with self._send_lock:
                    await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]
            try:
                chunk = await asyncio.wait_for(self._audio_queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
            if chunk is None:
                return
            async with self._send_lock:
                await session.send_realtime_input(  # type: ignore[attr-defined]
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )

    async def _response_receiver(self, session: object, model_id: str) -> None:
        # google-genai's session.receive() stops after every turn_complete/interrupted;
        # loop continuously until the session is explicitly stopped or closed.
        while not self._stop_event.is_set():
            got_any = False
            async for response in session.receive():  # type: ignore[attr-defined]
                got_any = True
                if self._stop_event.is_set():
                    return

                self._last_activity = time.monotonic()

                # 1. Usage metadata accounting (delta-only within session!) + hard cap check
                usage = getattr(response, "usage_metadata", None)
                if usage is not None:
                    (
                        snap,
                        self._sess_prev_prompt_audio,
                        self._sess_prev_prompt_text,
                    ) = self.budget_guard.record_gemini_usage_metadata(
                        model_id,
                        usage,
                        self._sess_prev_prompt_audio,
                        self._sess_prev_prompt_text,
                    )
                    await self.send_json(snap.model_dump())
                    if snap.capped and not snap.free_tier_mode:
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
                        self._last_state = "listening"
                        await self.send_json(AudioInterruptEvent(reason="barge_in").model_dump())
                        await self.send_json(
                            StatusEvent(
                                state="listening",
                                mode="live",
                                model=model_id,
                                conversation_id=self.agy_bridge.conversation_id,
                                detail="Ich höre zu…",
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
                                    if self._last_state != "speaking":
                                        self._last_state = "speaking"
                                        await self.send_json(
                                            StatusEvent(
                                                state="speaking",
                                                mode="live",
                                                model=model_id,
                                                conversation_id=self.agy_bridge.conversation_id,
                                                detail="J.A.R.V.I.S. spricht…",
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
                        next_state = "building" if self._tool_tasks else "listening"
                        self._last_state = next_state
                        await self.send_json(
                            StatusEvent(
                                state=next_state,
                                mode="live",
                                model=model_id,
                                conversation_id=self.agy_bridge.conversation_id,
                                detail="Werkbank arbeitet…" if self._tool_tasks else "J.A.R.V.I.S. hört zu",
                            ).model_dump()
                        )

                # 3. Tool calls -> ALWAYS run asynchronously so live audio & barge-in NEVER block!
                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    for call in tool_call.function_calls:
                        logger.info("Dispatching NON_BLOCKING live tool: %s", getattr(call, "name", "?"))
                        task = asyncio.create_task(
                            self._run_tool_nonblocking(session, call, model_id),
                            name=f"live-tool-{getattr(call, 'name', 'unknown')}",
                        )
                        self._tool_tasks.add(task)
                        task.add_done_callback(self._tool_tasks.discard)

            if not got_any:
                # Underlying WebSocket closed cleanly
                return

    async def _run_tool_nonblocking(self, session: object, call: object, model_id: str) -> None:
        """Execute a tool in the background and push its FunctionResponse when done."""
        try:
            fn_resp = await self._execute_tool_call(call, model_id)
            if self._stop_event.is_set():
                return
            async with self._send_lock:
                await session.send_tool_response(function_responses=[fn_resp])  # type: ignore[attr-defined]
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Non-blocking tool task failed cleanly: %s", exc)

    async def _execute_tool_call(self, call: object, model_id: str) -> types.FunctionResponse:
        name = str(getattr(call, "name", ""))
        call_id = str(getattr(call, "id", ""))
        args = getattr(call, "args", None) or {}
        sched = types.FunctionResponseScheduling.WHEN_IDLE

        if name == "get_home_summary":
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Home Assistant", detail="Lese Live-Status…").model_dump()
            )
            try:
                summary = await self.ha_fast.get_home_summary()
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Zuhause-Status",
                        detail=f"Abwesenheit: {summary['abwesenheitsmodus']} · Haustür: {summary['haustuer_schloss']} · Lichter an: {summary['lichter_an_anzahl']} · Server-Warnung: {summary['homeserver_warnung']} · Rack: {summary['edv_rack_leistung']}",
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=summary)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "get_room_status":
            room = str(args.get("room", "")).strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title=f"Raum: {room}", detail="Lese Live-Status…").model_dump()
            )
            try:
                res = await self.ha_fast.get_room_status(room)
                if res.get("ok"):
                    t_info = ", ".join(
                        f"{c.get('ist_c')} °C" for c in res.get("klima_temperatur", []) if c.get("ist_c") is not None
                    )
                    await self.send_json(
                        WorkbenchEvent(
                            kind="output",
                            title=f"Raum · {res['raum']}",
                            detail=f"Lichter an: {res['lichter_an_anzahl']}/{res['lichter_gesamt']}" + (f" · Temp: {t_info}" if t_info else ""),
                        ).model_dump()
                    )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=res)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "get_car_status":
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Audi Q8 e-tron", detail="Lese Fahrzeugdaten…").model_dump()
            )
            try:
                car = await self.ha_fast.get_car_status()
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Audi Q8 e-tron",
                        detail=f"Reichweite: {car['reichweite']} · Akku: {car['ladestand_akku']} · Laden: {car['ladestatus']} · Schloss: {car['verriegelt']}",
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=car)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "get_energy_and_appliances":
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Energie & Haushalt", detail="Lese PV, Wasser & Geräte…").model_dump()
            )
            try:
                res = await self.ha_fast.get_energy_and_appliances()
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Energie & Geräte",
                        detail=f"PV heute: {res['pv_erzeugung_heute']} · Morgen: {res['pv_prognose_morgen']} · Wasser: {res['wasserverbrauch_heute']} · Garage: {res['garagentor']}",
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=res)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "search_ha_entities":
            q = str(args.get("query", "")).strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="HA-Suche", detail=q).model_dump()
            )
            try:
                matches = await self.ha_fast.search_entities(q)
                return types.FunctionResponse(
                    id=call_id, name=name, scheduling=sched, response={"matches": matches}
                )
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "call_ha_service":
            dom = str(args.get("domain", "")).strip()
            srv = str(args.get("service", "")).strip()
            eid = str(args.get("entity_id", "")).strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title=f"HA {dom}.{srv}", detail=eid).model_dump()
            )
            try:
                res = await self.ha_fast.call_service(dom, srv, eid)
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=res)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "get_capecoral_summary":
            await self.send_json(
                WorkbenchEvent(kind="tool", title="HA Cape Coral (RO)", detail="Lese Live-Status…").model_dump()
            )
            try:
                summary = await self.ha_capecoral.get_summary()
                klima_c = summary["haus_klima"]["ist"]["c"]
                pool_c = summary["pool"]["ist"]["c"]
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Cape Coral (Read-Only)",
                        detail=(
                            f"Wetter: {summary['wetter']} · Haus: {klima_c} °C · "
                            f"Pool: {pool_c} °C · Tür: {summary['frontdoor_schloss']} · "
                            f"Lichter an: {summary['lichter_an_anzahl']}"
                        ),
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=summary)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "search_capecoral_entities":
            q = str(args.get("query", "")).strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Cape Coral Suche (RO)", detail=q).model_dump()
            )
            try:
                matches = await self.ha_capecoral.search_entities(q)
                return types.FunctionResponse(
                    id=call_id, name=name, scheduling=sched, response={"matches": matches, "read_only": True}
                )
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "google_drive_list":
            fid = str(args.get("folder_id") or "root").strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Google Drive", detail=f"Ordner auflisten: {fid}").model_dump()
            )
            try:
                files = await self.google_fast.drive_list_folder(folder_id=fid, max_results=20)
                compact = [
                    {"id": f.get("id"), "name": f.get("name"), "mimeType": f.get("mimeType"), "modifiedTime": f.get("modifiedTime")}
                    for f in files
                ]
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Google Drive",
                        detail="\n".join(f"• {f['name']}" for f in compact[:15]) or "(leer)",
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"files": compact})
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "google_drive_search":
            nc = str(args.get("name_contains") or "").strip()
            ft = str(args.get("full_text") or "").strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Google Drive Suche", detail=nc or ft).model_dump()
            )
            try:
                files = await self.google_fast.drive_search(name_contains=nc, full_text=ft, max_results=15)
                compact = [
                    {"id": f.get("id"), "name": f.get("name"), "mimeType": f.get("mimeType"), "modifiedTime": f.get("modifiedTime")}
                    for f in files
                ]
                await self.send_json(
                    WorkbenchEvent(
                        kind="output",
                        title="Drive-Treffer",
                        detail="\n".join(f"• {f['name']}" for f in compact[:12]) or "Keine Treffer",
                    ).model_dump()
                )
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"files": compact})
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "google_drive_read":
            fid = str(args.get("file_id") or "").strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Google Drive Lesen", detail=fid).model_dump()
            )
            try:
                res = await self.google_fast.drive_read_text(file_id=fid, max_chars=4000)
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=res)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "google_daily_briefing":
            hrs = int(args.get("hours") or 24)
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Google Briefing", detail=f"Nächste {hrs}h").model_dump()
            )
            try:
                res = await self.google_fast.daily_briefing(hours=hrs)
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response=res)
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "google_gmail_search":
            q = str(args.get("query") or "in:inbox").strip()
            await self.send_json(
                WorkbenchEvent(kind="tool", title="Gmail-Suche", detail=q).model_dump()
            )
            try:
                msgs = await self.google_fast.gmail_search(query=q, max_results=8)
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"messages": msgs})
            except Exception as exc:
                return types.FunctionResponse(id=call_id, name=name, scheduling=sched, response={"error": str(exc)})

        if name == "get_budget_status":
            snap = self.budget_guard.snapshot()
            await self.send_json(snap.model_dump())
            return types.FunctionResponse(
                id=call_id,
                name=name,
                scheduling=sched,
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
                scheduling=sched,
                response={"status": "reset_ok"},
            )

        if name == "end_voice_session":
            async def _delayed_standby() -> None:
                await asyncio.sleep(3.0)
                self._stop_event.set()

            asyncio.create_task(_delayed_standby(), name="live-delayed-standby")
            return types.FunctionResponse(
                id=call_id,
                name=name,
                scheduling=types.FunctionResponseScheduling.SILENT,
                response={"status": "entering_standby"},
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

            async def _emit_file(ev: FileReadyEvent) -> None:
                await self.send_json(ev.model_dump())

            result = await self.agy_bridge.run_task(
                task=task,
                emit_workbench=_emit_wb,
                emit_approval=_emit_approval,
                emit_file=_emit_file,
                force_approval=requires_approval,
                approval_reason=approval_reason,
            )

            return types.FunctionResponse(
                id=call_id,
                name=name,
                scheduling=sched,
                response={
                    "ok": result.ok,
                    "spoken_summary": result.spoken_summary,
                    "conversation_id": result.conversation_id,
                    "downloadable_files": [
                        {"filename": f["filename"], "url": f["url"]}
                        for f in result.shared_files
                    ],
                    "error": result.error,
                },
            )

        return types.FunctionResponse(
            id=call_id,
            name=name,
            scheduling=sched,
            response={"error": f"Unbekanntes Tool: {name}"},
        )
