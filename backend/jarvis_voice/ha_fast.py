"""Fast direct Home Assistant REST client (<300ms) for J.A.R.V.I.S. Live Voice."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("jarvis.ha_fast")

BLOCKED_SERVICE_DOMAINS = {"siren", "hassio", "homeassistant"}
RISKY_SERVICES = {("lock", "unlock"), ("alarm_control_panel", "alarm_disarm")}


def _load_ha_env(env_path: Path) -> tuple[str, str]:
    url = os.environ.get("HA_URL", "").strip()
    token = os.environ.get("HA_TOKEN", "").strip()
    if url and token:
        return url.rstrip("/"), token
    if not env_path.is_file():
        return "", ""
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k == "HA_URL" and not url:
            url = v.rstrip("/")
        elif k == "HA_TOKEN" and not token:
            token = v
    return url, token


class FastHomeAssistant:
    """Direct async Home Assistant API client for instant voice queries & safe controls."""

    def __init__(self, ha_env_path: Optional[Path] = None) -> None:
        self.ha_env_path = ha_env_path or (Path.home() / ".gemini" / "ha.env")
        self.url, self.token = _load_ha_env(self.ha_env_path)

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    async def _fetch_states(self) -> list[dict[str, Any]]:
        if not self.is_configured:
            raise RuntimeError("Home Assistant ha.env nicht konfiguriert")
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{self.url}/api/states", headers=self._headers())
            r.raise_for_status()
            return r.json()

    async def get_home_summary(self) -> dict[str, Any]:
        """Return a fast, high-signal snapshot of Andy's home in ~200ms."""
        states = await self._fetch_states()
        by_id = {s["entity_id"]: s for s in states}

        def val(eid: str) -> str:
            s = by_id.get(eid)
            if not s:
                return "unbekannt"
            unit = s.get("attributes", {}).get("unit_of_measurement", "")
            st = str(s.get("state", "unbekannt"))
            return f"{st} {unit}".strip() if unit and st not in ("unknown", "unavailable") else st

        persons = {
            eid.split(".", 1)[1]: by_id[eid]["state"]
            for eid in ("person.andy", "person.dominic", "person.leonie", "person.phillip")
            if eid in by_id
        }

        open_contacts: list[str] = []
        for s in states:
            eid = s["entity_id"]
            if not eid.startswith("binary_sensor."):
                continue
            attrs = s.get("attributes", {})
            dc = attrs.get("device_class")
            if dc in ("door", "window", "garage_door", "opening") and s.get("state") == "on":
                open_contacts.append(attrs.get("friendly_name") or eid)

        lights_on: list[str] = []
        for s in states:
            eid = s["entity_id"]
            if eid.startswith("light.") and s.get("state") == "on":
                attrs = s.get("attributes", {})
                # Skip light groups if individual lights exist or keep friendly names concise
                if not attrs.get("entity_id"):
                    lights_on.append(attrs.get("friendly_name") or eid)

        room_temps: dict[str, dict[str, Any]] = {}
        for s in states:
            eid = s["entity_id"]
            if not eid.startswith("climate.sensor_"):
                continue
            attrs = s.get("attributes", {})
            room = (attrs.get("friendly_name") or eid).replace("Sensor ", "").strip()
            cur = attrs.get("current_temperature")
            tgt = attrs.get("temperature")
            room_temps[room] = {
                "ist_c": cur,
                "soll_c": tgt,
            }

        outside_temp = val("sensor.controlroom_hermetschwil_staffeln_hochsttemperatur_heute")

        return {
            "abwesenheitsmodus": val("input_boolean.abwesenheitsmodus"),
            "personen": persons,
            "haustuer_schloss": val("lock.haustur_1"),
            "offene_tueren_fenster": open_contacts[:10],
            "lichter_an_anzahl": len(lights_on),
            "lichter_an": lights_on[:8],
            "homeserver_warnung": val("binary_sensor.homeserver_warnung"),
            "edv_rack_leistung": val("sensor.edv_rack_leistung"),
            "local_lvm_auslastung": val("sensor.sys_controlroom_5_storage_local_lvm_auslastung"),
            "batterie_schwach_anzahl": val("sensor.batterie_schwach"),
            "wasserverbrauch_heute": val("sensor.watermeter_wasserverbrauch_tag"),
            "zimmer_temperaturen_ist_und_soll": room_temps,
            "aussen_hoechsttemperatur_heute": outside_temp,
        }

    async def search_entities(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Search HA entities by entity_id or friendly_name."""
        states = await self._fetch_states()
        terms = [t.lower() for t in query.split() if t.strip()]
        matches: list[dict[str, Any]] = []
        for s in states:
            eid = s["entity_id"]
            attrs = s.get("attributes", {})
            fname = str(attrs.get("friendly_name") or "")
            hay = f"{eid} {fname}".lower()
            if all(t in hay for t in terms):
                unit = attrs.get("unit_of_measurement", "")
                entry: dict[str, Any] = {
                    "entity_id": eid,
                    "name": fname or eid,
                    "state": s.get("state"),
                    "unit": unit,
                }
                if eid.startswith("climate."):
                    entry["ist_temperatur_c"] = attrs.get("current_temperature")
                    entry["soll_temperatur_c"] = attrs.get("temperature")
                matches.append(entry)
                if len(matches) >= limit:
                    break
        return matches

    async def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str = "",
        extra_data: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Call a safe Home Assistant service directly in <300ms."""
        if not self.is_configured:
            return {"ok": False, "error": "Home Assistant nicht konfiguriert"}

        dom = domain.strip().lower()
        srv = service.strip().lower()
        if dom in BLOCKED_SERVICE_DOMAINS or (dom, srv) in RISKY_SERVICES:
            return {
                "ok": False,
                "blocked": True,
                "error": (
                    f"Dienst {dom}.{srv} ist per Schnell-Tool gesperrt. "
                    "Nutze ask_jarvis_workbench mit requires_approval=true für eine Freigabe am Display."
                ),
            }

        payload: dict[str, Any] = dict(extra_data or {})
        if entity_id:
            payload["entity_id"] = entity_id

        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                f"{self.url}/api/services/{dom}/{srv}",
                headers=self._headers(),
                json=payload,
            )
            r.raise_for_status()
            return {"ok": True, "domain": dom, "service": srv, "entity_id": entity_id}


def _f_to_c(val: Any) -> Optional[float]:
    try:
        return round((float(val) - 32.0) * 5.0 / 9.0, 1)
    except (TypeError, ValueError):
        return None


def _load_capecoral_env(env_path: Path) -> tuple[str, str, Optional[str]]:
    url = os.environ.get("HA_CAPECORAL_URL", "").strip()
    token = os.environ.get("HA_CAPECORAL_TOKEN", "").strip()
    proxy = os.environ.get("HA_CAPECORAL_HTTP_PROXY", "").strip() or None
    if env_path.is_file():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "HA_CAPECORAL_URL" and not url:
                url = v.rstrip("/")
            elif k == "HA_CAPECORAL_TOKEN" and not token:
                token = v
            elif k == "HA_CAPECORAL_HTTP_PROXY" and not proxy and v:
                proxy = v
    return url.rstrip("/"), token, proxy


class CapeCoralReadOnlyHA:
    """Strictly READ-ONLY async Home Assistant client for Cape Coral (Florida).

    By design this class exposes ONLY GET queries and zero write/service methods.
    """

    def __init__(self, env_path: Optional[Path] = None) -> None:
        self.env_path = env_path or (Path.home() / ".gemini" / "ha_capecoral.env")
        self.url, self.token, self.http_proxy = _load_capecoral_env(self.env_path)

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.token)

    async def _fetch_states(self) -> list[dict[str, Any]]:
        if not self.is_configured:
            raise RuntimeError("Cape Coral HA (ha_capecoral.env) nicht konfiguriert")
        async with httpx.AsyncClient(proxy=self.http_proxy, timeout=10.0, verify=False) as client:
            r = await client.get(
                f"{self.url}/api/states",
                headers={"Authorization": f"Bearer {self.token}"},
            )
            r.raise_for_status()
            return r.json()

    async def get_summary(self) -> dict[str, Any]:
        """Return a strictly read-only snapshot of Cape Coral with both °F and °C."""
        states = await self._fetch_states()
        by_id = {s["entity_id"]: s for s in states}

        def temp_pair(raw_f: Any) -> dict[str, Any]:
            c = _f_to_c(raw_f)
            return {"f": raw_f, "c": c}

        thermo = by_id.get("climate.controlroom_thermostat", {})
        thermo_a = thermo.get("attributes", {})
        pool = by_id.get("climate.pool", {})
        pool_a = pool.get("attributes", {})
        spa = by_id.get("climate.spa", {})
        spa_a = spa.get("attributes", {})
        weather = by_id.get("weather.forecast_home", {})
        air_temp = by_id.get("sensor.air_temp", {}).get("state")
        pool_temp = by_id.get("sensor.pool_temp", {}).get("state") or pool_a.get("current_temperature")

        doors: dict[str, str] = {}
        for s in states:
            eid = s["entity_id"]
            if not eid.startswith("binary_sensor."):
                continue
            attrs = s.get("attributes", {})
            if attrs.get("device_class") in ("door", "window", "garage_door", "opening", "moisture"):
                doors[attrs.get("friendly_name") or eid] = str(s.get("state"))

        lights_on: list[str] = []
        for s in states:
            eid = s["entity_id"]
            if eid.startswith("light.") and s.get("state") == "on":
                attrs = s.get("attributes", {})
                if not attrs.get("entity_id"):
                    lights_on.append(attrs.get("friendly_name") or eid)

        return {
            "standort": "Cape Coral, Florida (READ-ONLY)",
            "wetter": weather.get("state", "unbekannt"),
            "aussentemperatur": temp_pair(air_temp),
            "haus_klima": {
                "modus": thermo.get("state", "unbekannt"),
                "ist": temp_pair(thermo_a.get("current_temperature")),
                "soll": temp_pair(thermo_a.get("temperature")),
            },
            "pool": {
                "modus": pool.get("state", "unbekannt"),
                "ist": temp_pair(pool_temp),
                "soll": temp_pair(pool_a.get("temperature")),
            },
            "spa": {
                "modus": spa.get("state", "unbekannt"),
                "soll": temp_pair(spa_a.get("temperature")),
            },
            "frontdoor_schloss": by_id.get("lock.frontdoor", {}).get("state", "unbekannt"),
            "tueren_sensoren": doors,
            "lichter_an_anzahl": len(lights_on),
            "lichter_an": lights_on[:8],
            "read_only": True,
        }

    async def search_entities(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Read-only entity search on Cape Coral Home Assistant."""
        states = await self._fetch_states()
        terms = [t.lower() for t in query.split() if t.strip()]
        matches: list[dict[str, Any]] = []
        for s in states:
            eid = s["entity_id"]
            attrs = s.get("attributes", {})
            fname = str(attrs.get("friendly_name") or "")
            hay = f"{eid} {fname}".lower()
            if all(t in hay for t in terms):
                unit = attrs.get("unit_of_measurement", "")
                entry: dict[str, Any] = {
                    "entity_id": eid,
                    "name": fname or eid,
                    "state": s.get("state"),
                    "unit": unit,
                }
                if unit == "°F":
                    entry["celsius"] = _f_to_c(s.get("state"))
                if eid.startswith("climate."):
                    entry["ist_f"] = attrs.get("current_temperature")
                    entry["ist_c"] = _f_to_c(attrs.get("current_temperature"))
                    entry["soll_f"] = attrs.get("temperature")
                    entry["soll_c"] = _f_to_c(attrs.get("temperature"))
                matches.append(entry)
                if len(matches) >= limit:
                    break
        return matches

