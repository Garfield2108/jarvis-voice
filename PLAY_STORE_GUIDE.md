# Play Store (Internal Testing) & Zugriff ohne Tailscale

## 1. Upload-Keystore erzeugen (einmalig) & in GitHub Secrets hinterlegen
Auf dem `jarvis`-Container (oder beliebigem Linux/macOS mit `openssl`):
```bash
# Erzeugt PKCS12 Upload-Keystore (gültig 30 Jahre, kompatibel mit Google Play)
openssl req -x509 -newkey rsa:4096 -nodes \
  -keyout /tmp/jarvis.key -out /tmp/jarvis.crt -days 10950 \
  -subj "/CN=Jarvis Voice/O=Hoefler/C=CH"
openssl pkcs12 -export -out ~/.gemini/jarvis-upload.keystore \
  -inkey /tmp/jarvis.key -in /tmp/jarvis.crt -name jarvis-upload
rm -f /tmp/jarvis.key /tmp/jarvis.crt
chmod 600 ~/.gemini/jarvis-upload.keystore
base64 -w 0 ~/.gemini/jarvis-upload.keystore
```

In `Garfield2108/jarvis-voice` → **Settings → Secrets and variables → Actions → New repository secret**:
- `ANDROID_KEYSTORE_BASE64`: der komplette Base64-String aus dem Befehl oben
- `ANDROID_KEYSTORE_PASSWORD`: dein gewähltes Keystore-Passwort
- `ANDROID_KEY_ALIAS`: `jarvis-upload`
- `ANDROID_KEY_PASSWORD`: dein gewähltes Keystore-Passwort

Danach unter **Actions → Run workflow** auslösen → GitHub baut automatisch **`JarvisVoice-playstore-signed.aab`** (Android 16 / API 36, `dev.garfield2108.jarvisvoice`, automatische `versionCode`-Hochzählung)!

## 2. Privater Upload in Google Play Console (Interner Testtrack)
1. Neue App erstellen: **Name:** `J.A.R.V.I.S. Voice`, **App-ID:** `dev.garfield2108.jarvisvoice`.
2. **Testen → Interner Test → Neuen Release erstellen** → `JarvisVoice-playstore-signed.aab` hochladen → speichern & veröffentlichen.
3. Unter **Tester** deine eigene Google-Mail hinzufügen → Einladungslink am Pixel öffnen → **direkt über den offiziellen Google Play Store installieren**.

## 3. Sicherer Fernzugriff **ohne** Tailscale auf dem Handy
Die App nutzt automatisch **Dual-URL-Failover**:
- **Heim-URL (WLAN):** `ws://192.168.0.8:8765/ws` (zuerst probiert, 2,5 s Timeout)
- **Externe WSS-URL:** z. B. `wss://jarvis.deinedomain.ch/ws` (automatisch genutzt unterwegs!)

### Zwei saubere Wege für die externe WSS-URL (ohne offene Router-Ports):
- **Weg A – Cloudflare Tunnel (`cloudflared`, empfohlen wenn du eine eigene Domain hast):**
  - Kostenloses Cloudflare-Konto + eigene Domain → Tunnel auf `jarvis` (`192.168.0.8:8765`) zeigt auf `https://jarvis.deinedomain.ch`.
  - In der App als Externe URL `wss://jarvis.deinedomain.ch/ws` eintragen.
- **Weg B – Tailscale Funnel (0 €, keine eigene Domain nötig):**
  - Läuft nur serverseitig (auf deinem Homeserver), gibt dir eine feste HTTPS-URL `https://jarvis.<dein-tailnet>.ts.net` — **auf dem Handy muss Tailscale dafür NICHT laufen!**

*Sicherheit:* Das Backend schützt alle WebSocket- & API-Endpunkte per langem Bearer-Token + Sliding-Window Brute-Force-Sperre (10 Fehlversuche → 5 Min. gesperrt, HTTP `429`), und `/setup` sperrt sich nach der Ersteinrichtung selbst.
