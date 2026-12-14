"""Safe, time-limited file share registry for J.A.R.V.I.S. Workbench exports."""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

ALLOWED_EXPORT_EXTENSIONS = {
    ".pdf",
    ".md",
    ".txt",
    ".csv",
    ".xlsx",
    ".docx",
    ".html",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".zip",
}

FORBIDDEN_PATH_PARTS = {
    ".gemini",
    ".ssh",
    ".config",
    ".local",
    ".gnupg",
    ".aws",
}

FILE_PATH_PATTERN = re.compile(
    r"(?:file://)?(/home/andy/[^\s\)\]\}\"'`<>]+?\.(?:pdf|md|txt|csv|xlsx|docx|html|png|jpg|jpeg|svg|zip))",
    re.IGNORECASE,
)


def is_safe_shareable_file(path: Path) -> bool:
    """Strictly allow only regular user document files outside sensitive dotfiles/secrets."""
    try:
        resolved = path.resolve()
    except OSError:
        return False

    if not resolved.is_file():
        return False
    if resolved.suffix.lower() not in ALLOWED_EXPORT_EXTENSIONS:
        return False

    home = Path.home().resolve()
    try:
        rel = resolved.relative_to(home)
    except ValueError:
        return False

    if any(part in FORBIDDEN_PATH_PARTS for part in rel.parts):
        return False

    lower_name = resolved.name.lower()
    if any(tok in lower_name for tok in ("secret", "token", "oauth", "password", "keystore", ".env")):
        return False

    return True


def extract_shareable_files(text: str) -> list[Path]:
    """Find unique, existing, safe document paths referenced in an agent response."""
    seen: set[Path] = set()
    found: list[Path] = []
    for match in FILE_PATH_PATTERN.finditer(text or ""):
        candidate = Path(match.group(1))
        if is_safe_shareable_file(candidate):
            res = candidate.resolve()
            if res not in seen:
                seen.add(res)
                found.append(res)
    return found


class FileShareStore:
    """Thread-safe JSON registry of time-limited download links."""

    def __init__(self, shares_file: Path, public_base_url: str) -> None:
        self.shares_file = shares_file
        self.public_base_url = public_base_url.rstrip("/")
        self._lock = threading.Lock()
        self.shares_file.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict[str, dict]:
        if not self.shares_file.is_file():
            return {}
        try:
            return json.loads(self.shares_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write(self, data: dict[str, dict]) -> None:
        tmp = self.shares_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.shares_file)

    def register(self, file_path: Path, ttl_seconds: int = 86400) -> Optional[dict]:
        if not is_safe_shareable_file(file_path):
            return None
        resolved = file_path.resolve()
        filename = resolved.name
        media_type, _ = mimetypes.guess_type(filename)
        media_type = media_type or "application/octet-stream"
        size_bytes = resolved.stat().st_size
        now = time.time()

        with self._lock:
            shares = self._read()
            # Prune expired links
            shares = {
                k: v for k, v in shares.items() if float(v.get("expires_at", 0)) > now
            }
            sid = secrets.token_urlsafe(24)
            shares[sid] = {
                "path": str(resolved),
                "filename": filename,
                "media_type": media_type,
                "size_bytes": size_bytes,
                "expires_at": now + ttl_seconds,
            }
            self._write(shares)

        url = f"{self.public_base_url}/dl/{sid}/{filename}"
        return {
            "share_id": sid,
            "filename": filename,
            "url": url,
            "size_bytes": size_bytes,
            "media_type": media_type,
        }

    def lookup(self, share_id: str, filename: str) -> Optional[dict]:
        with self._lock:
            shares = self._read()
        entry = shares.get(share_id)
        if not entry or entry.get("filename") != filename:
            return None
        return entry
