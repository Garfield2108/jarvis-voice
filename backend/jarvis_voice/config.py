"""Configuration loader for J.A.R.V.I.S. Voice Bridge."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_ENV_PATHS = (
    Path.home() / ".gemini" / "jarvis_voice.env",
    Path(__file__).resolve().parent.parent / ".env",
)


def _resolve_env_files() -> tuple[str, ...]:
    return tuple(str(p) for p in DEFAULT_ENV_PATHS if p.is_file())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_resolve_env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    bridge_token: str = Field(default="", alias="JARVIS_BRIDGE_TOKEN")

    host: str = Field(default="0.0.0.0", alias="JARVIS_HOST")
    port: int = Field(default=8765, alias="JARVIS_PORT")
    public_base_url: str = Field(
        default="https://jarvis-voice.tail67be4e.ts.net",
        alias="JARVIS_PUBLIC_BASE_URL",
    )

    live_model: str = Field(default="gemini-4-live", alias="JARVIS_LIVE_MODEL")
    live_fallback_model: str = Field(
        default="gemini-3.8-live",
        alias="JARVIS_LIVE_FALLBACK_MODEL",
    )
    voice_name: str = Field(default="Charon", alias="JARVIS_VOICE_NAME")

    monthly_budget_usd: float = Field(default=8.50, alias="JARVIS_MONTHLY_BUDGET_USD")
    warn_threshold_pct: int = Field(default=75, alias="JARVIS_WARN_THRESHOLD_PCT")
    free_tier_mode: bool = Field(default=True, alias="JARVIS_FREE_TIER_MODE")
    live_idle_timeout_sec: int = Field(default=240, alias="JARVIS_LIVE_IDLE_TIMEOUT_SEC")

    agy_bin: str = Field(default="/home/andy/.local/bin/agy", alias="JARVIS_AGY_BIN")
    agy_cwd: str = Field(default="/home/andy", alias="JARVIS_AGY_CWD")
    agy_timeout_sec: int = Field(default=300, alias="JARVIS_AGY_TIMEOUT_SEC")

    data_dir: Path = Field(
        default_factory=lambda: Path.home() / ".local" / "share" / "jarvis-voice",
        alias="JARVIS_DATA_DIR",
    )

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir

    @property
    def has_gemini_key(self) -> bool:
        return bool(self.gemini_api_key.strip())

    @property
    def target_env_file(self) -> Path:
        custom_env = os.environ.get("JARVIS_ENV_FILE")
        if custom_env:
            return Path(custom_env)
        return Path.home() / ".gemini" / "jarvis_voice.env"


def update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Update key=value entries in an env file atomically and enforce chmod 0600."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    tmp_path = env_path.with_suffix(".env.tmp")
    tmp_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, env_path)
    os.chmod(env_path, 0o600)


def load_settings() -> Settings:
    # Support dynamic env path override for tests
    custom_env = os.environ.get("JARVIS_ENV_FILE")
    if custom_env and Path(custom_env).is_file():
        return Settings(_env_file=custom_env)
    return Settings()
