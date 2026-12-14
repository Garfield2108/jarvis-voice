"""Hard monthly token & USD cost guard backed by SQLite."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .protocol import BudgetSnapshot

# Conservative Gemini Live API paid-tier pricing (USD per 1M tokens)
# Used to track theoretical spend even on Free Tier and hard-cap before real charges.
PRICE_AUDIO_INPUT_PER_M = 3.00
PRICE_AUDIO_OUTPUT_PER_M = 12.00
PRICE_TEXT_INPUT_PER_M = 0.75
PRICE_TEXT_OUTPUT_PER_M = 4.50


def current_month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


class BudgetGuard:
    """Tracks monthly Gemini Live token usage & enforces a strict hard USD cap."""

    def __init__(
        self,
        db_path: Path,
        monthly_budget_usd: float = 8.50,
        warn_threshold_pct: int = 75,
        free_tier_mode: bool = True,
    ) -> None:
        self.db_path = db_path
        self.monthly_budget_usd = max(0.0, float(monthly_budget_usd))
        self.warn_threshold_pct = max(1, min(100, int(warn_threshold_pct)))
        self.free_tier_mode = free_tier_mode
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    month TEXT NOT NULL,
                    model TEXT NOT NULL,
                    prompt_audio_tokens INTEGER NOT NULL DEFAULT 0,
                    prompt_text_tokens INTEGER NOT NULL DEFAULT 0,
                    response_audio_tokens INTEGER NOT NULL DEFAULT 0,
                    response_text_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_usd REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    month TEXT NOT NULL,
                    model TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_usage_month ON usage_events(month)"
            )
            conn.commit()

    @staticmethod
    def estimate_cost_usd(
        prompt_audio_tokens: int = 0,
        prompt_text_tokens: int = 0,
        response_audio_tokens: int = 0,
        response_text_tokens: int = 0,
    ) -> float:
        cost = (
            (max(0, prompt_audio_tokens) / 1_000_000.0) * PRICE_AUDIO_INPUT_PER_M
            + (max(0, prompt_text_tokens) / 1_000_000.0) * PRICE_TEXT_INPUT_PER_M
            + (max(0, response_audio_tokens) / 1_000_000.0) * PRICE_AUDIO_OUTPUT_PER_M
            + (max(0, response_text_tokens) / 1_000_000.0) * PRICE_TEXT_OUTPUT_PER_M
        )
        return round(cost, 6)

    def record_session_start(self, model: str) -> None:
        month = current_month_key()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO live_sessions (ts, month, model) VALUES (?, ?, ?)",
                (time.time(), month, model),
            )
            conn.commit()

    def record_usage(
        self,
        model: str,
        prompt_audio_tokens: int = 0,
        prompt_text_tokens: int = 0,
        response_audio_tokens: int = 0,
        response_text_tokens: int = 0,
    ) -> BudgetSnapshot:
        month = current_month_key()
        est_usd = self.estimate_cost_usd(
            prompt_audio_tokens=prompt_audio_tokens,
            prompt_text_tokens=prompt_text_tokens,
            response_audio_tokens=response_audio_tokens,
            response_text_tokens=response_text_tokens,
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_events (
                    ts, month, model,
                    prompt_audio_tokens, prompt_text_tokens,
                    response_audio_tokens, response_text_tokens,
                    estimated_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.time(),
                    month,
                    model,
                    max(0, prompt_audio_tokens),
                    max(0, prompt_text_tokens),
                    max(0, response_audio_tokens),
                    max(0, response_text_tokens),
                    est_usd,
                ),
            )
            conn.commit()
        return self.snapshot(month)

    def record_gemini_usage_metadata(
        self,
        model: str,
        usage_metadata: object,
        session_prev_prompt_audio: int = 0,
        session_prev_prompt_text: int = 0,
    ) -> tuple[BudgetSnapshot, int, int]:
        """Extract delta token counts from Gemini Live cumulative usage_metadata.

        Gemini Live emits usage_metadata repeatedly within one session with cumulative
        prompt token counts. We only bill the positive delta since the last update
        in the same session to avoid massive over-counting.
        """
        cum_prompt_audio = 0
        cum_prompt_text = 0
        resp_audio = 0
        resp_text = 0

        prompt_details = getattr(usage_metadata, "prompt_tokens_details", None) or []
        for item in prompt_details:
            modality = str(getattr(item, "modality", "")).upper()
            count = int(getattr(item, "token_count", 0) or 0)
            if "AUDIO" in modality:
                cum_prompt_audio += count
            else:
                cum_prompt_text += count

        resp_details = getattr(usage_metadata, "response_tokens_details", None) or []
        for item in resp_details:
            modality = str(getattr(item, "modality", "")).upper()
            count = int(getattr(item, "token_count", 0) or 0)
            if "AUDIO" in modality:
                resp_audio += count
            else:
                resp_text += count

        if cum_prompt_audio == 0 and cum_prompt_text == 0:
            cum_prompt_audio = int(getattr(usage_metadata, "prompt_token_count", 0) or 0)
        if resp_audio == 0 and resp_text == 0:
            resp_audio = int(
                getattr(usage_metadata, "response_token_count", 0)
                or getattr(usage_metadata, "candidates_token_count", 0)
                or 0
            )

        delta_prompt_audio = max(0, cum_prompt_audio - session_prev_prompt_audio)
        delta_prompt_text = max(0, cum_prompt_text - session_prev_prompt_text)

        new_prev_audio = max(session_prev_prompt_audio, cum_prompt_audio)
        new_prev_text = max(session_prev_prompt_text, cum_prompt_text)

        if delta_prompt_audio == 0 and delta_prompt_text == 0 and resp_audio == 0 and resp_text == 0:
            return self.snapshot(), new_prev_audio, new_prev_text

        snap = self.record_usage(
            model=model,
            prompt_audio_tokens=delta_prompt_audio,
            prompt_text_tokens=delta_prompt_text,
            response_audio_tokens=resp_audio,
            response_text_tokens=resp_text,
        )
        return snap, new_prev_audio, new_prev_text

    def snapshot(self, month: Optional[str] = None) -> BudgetSnapshot:
        month_key = month or current_month_key()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(prompt_audio_tokens + prompt_text_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(response_audio_tokens + response_text_tokens), 0) AS response_tokens,
                    COALESCE(SUM(estimated_usd), 0.0) AS spent_usd
                FROM usage_events
                WHERE month = ?
                """,
                (month_key,),
            ).fetchone()
            sess_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM live_sessions WHERE month = ?",
                (month_key,),
            ).fetchone()

        prompt_tokens = int(row["prompt_tokens"]) if row else 0
        response_tokens = int(row["response_tokens"]) if row else 0
        spent_usd = round(float(row["spent_usd"]) if row else 0.0, 4)
        live_sessions = int(sess_row["cnt"]) if sess_row else 0

        if self.monthly_budget_usd <= 0:
            pct = 100.0 if spent_usd > 0 else 0.0
            capped = True
        else:
            pct = round((spent_usd / self.monthly_budget_usd) * 100.0, 1)
            capped = spent_usd >= self.monthly_budget_usd

        warn = pct >= self.warn_threshold_pct

        return BudgetSnapshot(
            month=month_key,
            spent_usd=spent_usd,
            limit_usd=self.monthly_budget_usd,
            pct=pct,
            warn=warn,
            capped=capped,
            free_tier_mode=self.free_tier_mode,
            prompt_tokens=prompt_tokens,
            response_tokens=response_tokens,
            total_tokens=prompt_tokens + response_tokens,
            live_sessions=live_sessions,
        )

    def is_live_allowed(self) -> tuple[bool, BudgetSnapshot]:
        snap = self.snapshot()
        return (not snap.capped), snap
