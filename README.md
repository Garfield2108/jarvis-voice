# J.A.R.V.I.S. Voice

Private „Hey Jarvis“ Sprach-App (Android / Pixel 10 Pro Fold) + Voice-Bridge Backend für den `jarvis`-Container (`192.168.0.8`), gekoppelt an **Gemini Live API** und den echten **Antigravity (`agy`)** Agenten.

## Architektur
- **`backend/` (`jarvis-voice-bridge`)**
  - FastAPI WebSocket-Server (`ws://192.168.0.8:8765/ws`, erreichbar im WLAN & über Tailscale-Subnet-Routing) mit Bearer-Token-Auth.
  - **Gemini Live API** (`gemini-4-live` mit automatischem Fallback auf `gemini-2.5-flash-native-audio`, Stimme `Charon`) für Echtzeit-Sprache inkl. Barge-in.
  - **Werkbank-Delegation (`agy_bridge.py`):** Führt echte Aufträge (Home Assistant, Code, Proxmox, Kalender/Mail) über `agy --output-format stream-json --resume` aus, streamt Schritte live ins Handy-HUD und fragt bei riskanten Aktionen explizit per Freigabe-Button nach.
  - **Harter Kostenwächter (`budget_guard.py`):** Loggt Tokens & geschätzte USD-Kosten in SQLite, erzwingt den harten Monatsdeckel (Standard `\$8,50`) und schaltet automatisch auf den 0-€-Fallback um.
  - **Auto-Standby:** Schließt inaktive Audio-Sessions nach 4 Minuten automatisch.
  - **Integriertes Web-HUD** unter `http://192.168.0.8:8765/`.
- **`android/` (`JarvisVoice`, Kotlin + Jetpack Compose)**
  - Lokales **„Hey Jarvis“-Wake-Word** (`openWakeWord` ONNX Runtime: `melspectrogram.onnx` → `embedding_model.onnx` → `hey_jarvis_v0.1.onnx`) im Foreground-Service (*Werkstatt-Modus*, funktioniert auch bei Display aus).
  - Registrierbar als Android Digital Assistant (`ACTION_ASSIST` / Power-Button).
  - **Pixel 10 Pro Fold HUD:** Zugeklappt kompakter Arc-Reactor + Feed; aufgeklappt 2-Spalten-Werkbank (links Arc-Reactor & Budget, rechts Live-Protokoll & Freigabe-Buttons).
  - **0-€-Fallback:** Android `SpeechRecognizer` + `TextToSpeech` direkt mit `agy`.

## Backend einrichten (auf `jarvis` / `192.168.0.8`)
1. `~/.gemini/jarvis_voice.env` anlegen (`chmod 600`, Vorlage: `backend/.env.example`) mit `GEMINI_API_KEY` und `JARVIS_BRIDGE_TOKEN`.
2. Starten:
   ```bash
   cd backend
   ./run.sh
   ```
   Oder als systemd-User-Service (`backend/jarvis-voice.service`).

## Android-APK herunterladen
Jeder Push auf `main` baut automatisch die fertige `.apk` (inkl. der 3 `openWakeWord`-ONNX-Modelle) in GitHub Actions und stellt sie unter **Releases → `latest-apk`** direkt fürs Handy bereit.
