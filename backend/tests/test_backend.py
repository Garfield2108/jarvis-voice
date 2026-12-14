"""Unit and integration tests for J.A.R.V.I.S. Voice Bridge."""

from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from jarvis_voice.agy_bridge import AgyBridge, detect_risky_intent, summarize_for_speech
from jarvis_voice.budget_guard import BudgetGuard
from jarvis_voice.config import Settings
from jarvis_voice.server import create_app


def test_budget_guard_tracks_and_hard_caps(tmp_path: Path) -> None:
    guard = BudgetGuard(
        db_path=tmp_path / "usage.db",
        monthly_budget_usd=1.00,
        warn_threshold_pct=75,
        free_tier_mode=True,
    )
    allowed, snap = guard.is_live_allowed()
    assert allowed is True
    assert snap.spent_usd == 0.0
    assert snap.warn is False
    assert snap.capped is False

    # 100k audio output tokens = $1.20 -> triggers hard cap!
    snap2 = guard.record_usage(model="gemini-4-live", response_audio_tokens=100_000)
    assert snap2.spent_usd >= 1.00
    assert snap2.capped is True
    assert snap2.warn is True
    allowed2, _ = guard.is_live_allowed()
    assert allowed2 is False


def test_risky_intent_detection() -> None:
    assert detect_risky_intent("Bitte Home Assistant neu starten") is not None
    assert detect_risky_intent("Starte Home Assistant restart") is not None
    assert detect_risky_intent("Lösche die Automation Licht Keller") is not None
    assert detect_risky_intent("Löse die Alarmsirene aus") is not None
    assert detect_risky_intent("Deaktiviere Tailscale Routing") is not None
    assert detect_risky_intent("Wie warm ist es im Serverraum?") is None
    assert detect_risky_intent("Bau mir eine neue Automation fürs Kellerlicht") is None


def test_summarize_for_speech_strips_code() -> None:
    md = "## Ergebnis\nHier ist der Code:\n```yaml\nalias: Test\n```\nAlles erledigt, Boss."
    spoken = summarize_for_speech(md)
    assert "```" not in spoken
    assert "alias: Test" not in spoken
    assert "Display" in spoken
    assert "Alles erledigt" in spoken


def test_fastapi_health_auth_and_websocket(tmp_path: Path) -> None:
    cfg = Settings(
        GEMINI_API_KEY="",
        JARVIS_BRIDGE_TOKEN="super-secret-test-token",
        JARVIS_MONTHLY_BUDGET_USD=8.50,
        JARVIS_DATA_DIR=tmp_path,
    )
    app = create_app(cfg)
    client = TestClient(app)

    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["live_ready"] is False  # no API key configured in test

    # Auth rejection
    assert client.get("/api/budget").status_code == 401
    assert client.get("/api/budget", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Auth success
    ok = client.get("/api/budget", headers={"Authorization": "Bearer super-secret-test-token"})
    assert ok.status_code == 200
    assert ok.json()["limit_usd"] == 8.50

    # WebSocket ping & fallback mode when no key
    with client.websocket_connect("/ws?token=super-secret-test-token") as ws:
        budget_msg = ws.receive_json()
        assert budget_msg["type"] == "budget_update"
        status_msg = ws.receive_json()
        assert status_msg["type"] == "status"
        assert status_msg["mode"] == "fallback"

        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"


@pytest.mark.asyncio
async def test_agy_bridge_conversation_persistence(tmp_path: Path) -> None:
    bridge = AgyBridge(agy_bin="/bin/echo", cwd=str(tmp_path), data_dir=tmp_path)
    assert bridge.conversation_id == ""
    bridge.conversation_id = "conv-1234"
    assert bridge.conversation_id == "conv-1234"
    bridge.reset_conversation()
    assert bridge.conversation_id == ""


def test_one_time_setup_flow_and_self_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / "jarvis_voice.env"
    env_file.write_text("GEMINI_API_KEY=\nJARVIS_BRIDGE_TOKEN=tok-abc\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_ENV_FILE", str(env_file))

    cfg = Settings(
        GEMINI_API_KEY="",
        JARVIS_BRIDGE_TOKEN="tok-abc",
        JARVIS_MONTHLY_BUDGET_USD=8.50,
        JARVIS_DATA_DIR=tmp_path,
    )
    app = create_app(cfg)
    client = TestClient(app)

    # Locked when no setup_code.txt exists
    assert client.get("/setup").status_code == 403

    # Arm one-time setup code
    (tmp_path / "setup_code.txt").write_text("STARK-9942", encoding="utf-8")
    assert client.get("/setup").status_code == 200
    assert client.post("/api/setup/unlock", json={"code": "WRONG"}).status_code == 401

    unlocked = client.post("/api/setup/unlock", json={"code": "STARK-9942"})
    assert unlocked.status_code == 200
    assert unlocked.json()["bridge_token"] == "tok-abc"

    saved = client.post(
        "/api/setup/save",
        json={
            "code": "STARK-9942",
            "gemini_api_key": "AIzaSyExampleKey123456789",
            "monthly_budget_usd": 7.50,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["live_ready"] is True
    assert client.get("/health").json()["live_ready"] is True

    # Self-locked immediately after save!
    assert client.get("/setup").status_code == 403
    assert client.post("/api/setup/unlock", json={"code": "STARK-9942"}).status_code == 403
    assert (env_file.stat().st_mode & 0o777) == 0o600
    assert "AIzaSyExampleKey123456789" in env_file.read_text(encoding="utf-8")


def test_auth_rate_limiter_blocks_after_10_failures(tmp_path: Path) -> None:
    cfg = Settings(
        GEMINI_API_KEY="",
        JARVIS_BRIDGE_TOKEN="correct-token",
        JARVIS_DATA_DIR=tmp_path,
    )
    client = TestClient(create_app(cfg))
    hdrs = {"Authorization": "Bearer wrong", "X-Forwarded-For": "203.0.113.42"}
    for _ in range(10):
        assert client.get("/api/budget", headers=hdrs).status_code == 401
    # 11th attempt from same IP must be rate-limited (429)
    assert client.get("/api/budget", headers=hdrs).status_code == 429
    # Different IP is unaffected
    ok_hdrs = {"Authorization": "Bearer correct-token", "X-Forwarded-For": "203.0.113.99"}
    assert client.get("/api/budget", headers=ok_hdrs).status_code == 200


@pytest.mark.asyncio
async def test_fast_ha_blocks_siren_and_unlock(tmp_path: Path) -> None:
    from jarvis_voice.ha_fast import FastHomeAssistant

    env = tmp_path / "ha.env"
    env.write_text('export HA_URL="http://127.0.0.1:9999"\nexport HA_TOKEN="dummy"\n', encoding="utf-8")
    ha = FastHomeAssistant(ha_env_path=env)
    res_siren = await ha.call_service("siren", "turn_on", "siren.alarmsirene_wohbzimmer")
    assert res_siren["ok"] is False and res_siren["blocked"] is True
    res_unlock = await ha.call_service("lock", "unlock", "lock.haustur_1")
    assert res_unlock["ok"] is False and res_unlock["blocked"] is True


def test_budget_guard_cumulative_delta_no_double_counting(tmp_path: Path) -> None:
    from types import SimpleNamespace

    guard = BudgetGuard(tmp_path / "delta.db", monthly_budget_usd=8.50, free_tier_mode=True)
    m1 = SimpleNamespace(
        prompt_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=10_000)],
        response_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=100)],
    )
    m2 = SimpleNamespace(
        prompt_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=10_050)],
        response_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=100)],
    )
    s1, pa, pt = guard.record_gemini_usage_metadata("gemini-4-live", m1, 0, 0)
    s2, pa, pt = guard.record_gemini_usage_metadata("gemini-4-live", m2, pa, pt)
    assert pa == 10_050
    # Total prompt audio billed must be 10_050 (NOT 20_050!)
    assert s2.prompt_tokens == 10_050
    assert s2.spent_usd < 0.05


def test_file_share_store_blocks_secrets_and_serves_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_voice.shares import FileShareStore, is_safe_shareable_file

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    secret_env = tmp_path / ".gemini" / "jarvis_voice.env"
    secret_env.parent.mkdir(parents=True)
    secret_env.write_text("SECRET=1", encoding="utf-8")
    secret_txt = tmp_path / "my_secret_token.txt"
    secret_txt.write_text("nope", encoding="utf-8")

    assert is_safe_shareable_file(pdf) is True
    assert is_safe_shareable_file(secret_env) is False
    assert is_safe_shareable_file(secret_txt) is False

    store = FileShareStore(tmp_path / "shares.json", "https://jarvis-voice.tail67be4e.ts.net")
    info = store.register(pdf)
    assert info is not None
    assert info["url"].startswith("https://jarvis-voice.tail67be4e.ts.net/dl/")
    assert store.lookup(info["share_id"], "report.pdf") is not None
    assert store.register(secret_env) is None


def test_capecoral_ha_is_strictly_read_only() -> None:
    from jarvis_voice.ha_fast import CapeCoralReadOnlyHA, _f_to_c

    assert not hasattr(CapeCoralReadOnlyHA, "call_service")
    assert _f_to_c(72) == 22.2
    assert _f_to_c(88) == 31.1


def test_bilingual_synonym_expansion() -> None:
    from jarvis_voice.ha_fast import expand_term_synonyms

    assert "q8" in expand_term_synonyms("Audi")
    assert "range" in expand_term_synonyms("Reichweite")
    assert "state_of_charge" in expand_term_synonyms("Ladestand")
    assert "vacuum" in expand_term_synonyms("Staubsauger")







