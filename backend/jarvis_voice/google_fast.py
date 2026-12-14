"""Fast direct Google (Drive, Calendar, Gmail, Briefing) wrapper for J.A.R.V.I.S. Live Voice."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("jarvis.google_fast")

DEFAULT_GOOGLE_CLIENT_PATH = Path(
    "/home/andy/.gemini/antigravity-cli/scratch/jarvis-google/google_client.py"
)


class FastGoogleClient:
    """Loads the existing local jarvis-google GoogleClient for sub-second voice queries."""

    def __init__(self, client_path: Optional[Path] = None) -> None:
        self.client_path = client_path or DEFAULT_GOOGLE_CLIENT_PATH
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.client_path.is_file():
            raise RuntimeError(f"jarvis-google client nicht gefunden: {self.client_path}")
        spec = importlib.util.spec_from_file_location("jarvis_google_client_mod", self.client_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Konnte google_client.py nicht laden")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self._client = mod.GoogleWorkspaceClient()
        return self._client

    async def status(self) -> dict[str, Any]:
        return await asyncio.to_thread(lambda: self._get_client().status())

    async def drive_list_folder(self, folder_id: str = "root", max_results: int = 20) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            lambda: self._get_client().drive_list_folder(folder_id=folder_id, max_results=max_results)
        )

    async def drive_search(
        self,
        name_contains: str = "",
        full_text: str = "",
        max_results: int = 15,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            lambda: self._get_client().drive_search(
                name_contains=name_contains or None,
                full_text=full_text or None,
                max_results=max_results,
            )
        )

    async def drive_read_text(self, file_id: str, max_chars: int = 4000) -> dict[str, Any]:
        return await asyncio.to_thread(
            lambda: self._get_client().drive_read_text(file_id=file_id, max_chars=max_chars)
        )

    async def calendar_events(self, hours: int = 48) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            lambda: self._get_client().list_events(hours=hours)
        )

    async def gmail_search(self, query: str = "in:inbox", max_results: int = 8) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            lambda: self._get_client().search_messages(query=query, max_results=max_results)
        )

    async def daily_briefing(self, hours: int = 24) -> dict[str, Any]:
        return await asyncio.to_thread(
            lambda: self._get_client().daily_briefing(hours=hours)
        )
