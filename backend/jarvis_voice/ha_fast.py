"""Fast, natural-language-aware Home Assistant REST clients (<300ms) for J.A.R.V.I.S. Live Voice."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("jarvis.ha_fast")

BLOCKED_SERVICE_DOMAINS = {"siren", "hassio", "homeassistant"}
RISKY_SERVICES = {("lock", "unlock"), ("alarm_control_panel", "alarm_disarm")}

# German <-> English synonym groups so natural speech finds English/custom HA entity names
SYNONYM_GROUPS: list[set[str]] = [
    {"audi", "q8", "auto", "wagen", "fahrzeug", "etron", "e-tron", "car"},
    {"reichweite", "range", "restreichweite", "kilometer"},
    {"akku", "batterie", "ladestand", "prozent", "soc", "state_of_charge", "battery", "percent"},
    {"laden", "ladung", "wallbox", "stecker", "charging", "charge", "plug", "easee"},
    {"kilometerstand", "mileage", "odometer"},
    {"standheizung", "vorheizen", "klimatisierung", "climatisation", "preheater"},
    {"licht", "lichter", "lampe", "lampen", "beleuchtung", "light"},
    {"temperatur", "warm", "kalt", "grad", "heizung", "thermostat", "climate", "temperature", "temp"},
    {"tuer", "tür", "tuere", "türe", "fenster", "offen", "kontakt", "door", "window", "contact"},
    {"schloss", "abgeschlossen", "verriegelt", "zugesperrt", "lock", "locked"},
    {"garage", "garagentor", "tor", "cover"},
    {"staubsauger", "sauger", "saugroboter", "roboter", "vacuum", "roooobert", "saubaaar"},
    {"solar", "pv", "photovoltaik", "strom", "sonne", "einspeisung", "prognose", "solcast"},
    {"wasser", "wasserverbrauch", "wasserzaehler", "wasserzähler", "water", "watermeter"},
    {"server", "serverraum", "proxmox", "homeserver", "nas", "rack", "edv", "controlroom"},
    {"waschmaschine", "waesche", "wäsche", "miele"},
    {"trockner", "waeschetrockner", "wäschetrockner"},
    {"geschirrspueler", "geschirrspüler", "spuelmaschine", "spülmaschine", "dishwasher"},
    {"buero", "büro", "arbeitszimmer", "office"},
    {"kueche", "küche", "kitchen"},
    {"bad", "badezimmer", "wc"},
    {"og", "oben", "obergeschoss"},
    {"eg", "ug", "unten", "erdgeschoss"},
]

# Natural room name aliases -> HA area_name
ROOM_ALIASES: dict[str, str] = {
    "wohnzimmer": "Room_Wohnzimmer",
    "stube": "Room_Wohnzimmer",
    "kueche": "Room_Küche",
    "küche": "Room_Küche",
    "esszimmer": "Room_Esszimmer",
    "buero": "Room_Büro",
    "büro": "Room_Büro",
    "arbeitszimmer": "Room_Büro",
    "schlafzimmer": "Room_Schlafzimmer",
    "bad oben": "Room_Bad_OG",
    "bad og": "Room_Bad_OG",
    "badezimmer oben": "Room_Bad_OG",
    "bad unten": "Room_Bad_Unten",
    "bad eg": "Room_Bad_Unten",
    "bad ug": "Room_Bad_Unten",
    "gaestewc": "Room_Bad_Unten",
    "gäste wc": "Room_Bad_Unten",
    "dominic": "Room_Dominic",
    "dominics zimmer": "Room_Dominic",
    "leonie": "Room_Leonie",
    "leonies zimmer": "Room_Leonie",
    "phillip": "Room_Phillip",
    "philip": "Room_Phillip",
    "phillips zimmer": "Room_Phillip",
    "flur": "Room_Flur",
    "gang": "Room_Gang_OG",
    "gang oben": "Room_Gang_OG",
    "gang og": "Room_Gang_OG",
    "garage": "Room_Garage",
    "werkstatt": "Room_Werkstatt",
    "serverraum": "Room_Serverraum",
    "server": "Room_Serverraum",
    "waschkueche": "Room_Waschküche",
    "waschküche": "Room_Waschküche",
    "keller": "Room_Keller",
    "heizung": "Room_Heizung",
    "heizungsraum": "Room_Heizung",
    "garten": "Zone_Garten",
    "terrasse": "Zone_Garten",
    "eingang": "Zone_Eingang",
    "haustuer": "Zone_Haustür",
    "haustür": "Zone_Haustür",
    "controlroom": "Sys_Controlroom",
}

NOISE_SUBSTRINGS = (
    "_allow",
    "_reconnect",
    "_device_temperature",
    "_chip_temp",
    "_autoplay",
    "_overpowering",
    "update.",
)


def _norm(text: str) -> str:
    t = text.lower().strip()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def expand_term_synonyms(term: str) -> set[str]:
    low = term.lower().strip()
    normed = _norm(low)
    out = {low, normed}
    for grp in SYNONYM_GROUPS:
        if low in grp or normed in grp or any(_norm(g) == normed for g in grp):
            for g in grp:
                out.add(g)
                out.add(_norm(g))
    return {x for x in out if x}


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
    """Direct async Home Assistant API client with Area awareness & German/English fuzzy search."""

    def __init__(self, ha_env_path: Optional[Path] = None) -> None:
        self.ha_env_path = ha_env_path or (Path.home() / ".gemini" / "ha.env")
        self.url, self.token = _load_ha_env(self.ha_env_path)
        self._area_map_cache: dict[str, list[str]] = {}
        self._entity_to_area: dict[str, str] = {}
        self._area_cache_ts: float = 0.0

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

    async def _ensure_area_map(self, ttl_sec: float = 600.0) -> dict[str, list[str]]:
        """Fetch and cache HA area_name -> [entity_ids] mapping via /api/template."""
        now = time.monotonic()
        if self._area_map_cache and (now - self._area_cache_ts) < ttl_sec:
            return self._area_map_cache
        if not self.is_configured:
            return {}

        tpl = (
            "{% set ns = namespace(m={}) %}"
            "{% for a in areas() %}"
            "{% set ns.m = dict(ns.m, **{area_name(a): area_entities(a) | list}) %}"
            "{% endfor %}"
            "{{ ns.m | tojson }}"
        )
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.post(
                    f"{self.url}/api/template",
                    headers=self._headers(),
                    json={"template": tpl},
                )
                r.raise_for_status()
                mapping = json.loads(r.text)
                if isinstance(mapping, dict):
                    self._area_map_cache = {
                        str(k): list(v) for k, v in mapping.items() if isinstance(v, list)
                    }
                    e2a: dict[str, str] = {}
                    for area_name, eids in self._area_map_cache.items():
                        for eid in eids:
                            e2a[eid] = area_name
                    self._entity_to_area = e2a
                    self._area_cache_ts = now
        except Exception as exc:
            logger.warning("Failed to refresh HA area map: %s", exc)
        return self._area_map_cache

    def _resolve_area_name(self, query: str, area_map: dict[str, list[str]]) -> Optional[str]:
        q_low = query.lower().strip()
        q_norm = _norm(query)
        if q_low in ROOM_ALIASES and ROOM_ALIASES[q_low] in area_map:
            return ROOM_ALIASES[q_low]
        for alias, target in ROOM_ALIASES.items():
            if _norm(alias) == q_norm and target in area_map:
                return target
        # Partial match against real HA area names (stripping Room_/Zone_/Sys_)
        best: Optional[str] = None
        for area_name in area_map:
            clean = _norm(re.sub(r"^(Room_|Zone_|Sys_)", "", area_name))
            if q_norm == clean or q_norm in clean or clean in q_norm:
                best = area_name
                break
        return best

    async def get_room_status(self, room: str) -> dict[str, Any]:
        """Return clean live status (temp IST/SOLL, lights, doors/windows, switches, devices) for any room."""
        area_map = await self._ensure_area_map()
        area_name = self._resolve_area_name(room, area_map)
        if not area_name:
            available = sorted(
                re.sub(r"^(Room_|Zone_|Sys_)", "", k).replace("_", " ")
                for k in area_map
                if not k.startswith("Sys_") and k != "Network"
            )
            return {
                "ok": False,
                "error": f"Raum '{room}' nicht eindeutig gefunden.",
                "verfuegbare_raeume": available,
            }

        states = await self._fetch_states()
        by_id = {s["entity_id"]: s for s in states}
        area_eids = set(area_map.get(area_name, []))

        # Also include matching climate.sensor_* thermostat if not assigned directly to the area
        clean_room = _norm(re.sub(r"^(Room_|Zone_|Sys_)", "", area_name))
        for eid in by_id:
            if eid.startswith("climate.sensor_"):
                cname = _norm(eid.replace("climate.sensor_", ""))
                if clean_room in cname or cname in clean_room:
                    area_eids.add(eid)

        climates: list[dict[str, Any]] = []
        lights: list[dict[str, Any]] = []
        contacts: list[dict[str, Any]] = []
        switches_on: list[dict[str, Any]] = []
        covers_locks: list[dict[str, Any]] = []
        media_active: list[dict[str, Any]] = []

        for eid in sorted(area_eids):
            s = by_id.get(eid)
            if not s:
                continue
            st = str(s.get("state", ""))
            attrs = s.get("attributes", {})
            fname = str(attrs.get("friendly_name") or eid)
            low_eid = eid.lower()
            if any(noise in low_eid for noise in NOISE_SUBSTRINGS):
                continue

            if eid.startswith("climate."):
                climates.append(
                    {
                        "entity_id": eid,
                        "name": fname,
                        "modus": st,
                        "ist_c": attrs.get("current_temperature"),
                        "soll_c": attrs.get("temperature"),
                    }
                )
            elif eid.startswith("light."):
                lights.append(
                    {
                        "entity_id": eid,
                        "name": fname,
                        "state": st,
                        "helligkeit_pct": (
                            round(attrs["brightness"] / 2.55)
                            if isinstance(attrs.get("brightness"), (int, float))
                            else None
                        ),
                    }
                )
            elif eid.startswith("binary_sensor.") and attrs.get("device_class") in (
                "door",
                "window",
                "garage_door",
                "opening",
                "motion",
                "occupancy",
            ):
                contacts.append(
                    {
                        "entity_id": eid,
                        "name": fname,
                        "typ": attrs.get("device_class"),
                        "state": st,
                    }
                )
            elif eid.startswith(("cover.", "lock.", "vacuum.")):
                covers_locks.append({"entity_id": eid, "name": fname, "state": st})
            elif eid.startswith("switch.") and st == "on":
                switches_on.append({"entity_id": eid, "name": fname, "state": st})
            elif eid.startswith("media_player.") and st in ("playing", "paused", "on"):
                media_active.append({"entity_id": eid, "name": fname, "state": st})

        lights_on = [l for l in lights if l["state"] == "on"]
        return {
            "ok": True,
            "raum": re.sub(r"^(Room_|Zone_|Sys_)", "", area_name).replace("_", " "),
            "area_id": area_name,
            "klima_temperatur": climates,
            "lichter_an_anzahl": len(lights_on),
            "lichter_gesamt": len(lights),
            "lichter": lights[:15],
            "tueren_fenster_bewegung": contacts[:12],
            "schloesser_tore_sauger": covers_locks,
            "schalter_an": switches_on[:10],
            "media_aktiv": media_active,
        }

    async def get_car_status(self) -> dict[str, Any]:
        """Return instant full live status for Andy's Audi Q8 e-tron."""
        states = await self._fetch_states()
        by_id = {s["entity_id"]: s for s in states}

        def val(eid: str) -> str:
            s = by_id.get(eid)
            if not s:
                return "unbekannt"
            u = s.get("attributes", {}).get("unit_of_measurement", "")
            st = str(s.get("state", "unbekannt"))
            return f"{st} {u}".strip() if u and st not in ("unknown", "unavailable") else st

        open_parts: list[str] = []
        for eid, label in (
            ("binary_sensor.room_garage_q8_doors", "Türen"),
            ("binary_sensor.room_garage_q8_windows", "Fenster"),
            ("binary_sensor.room_garage_q8_trunk", "Kofferraum"),
            ("binary_sensor.room_garage_q8_hood", "Motorhaube"),
            ("binary_sensor.room_garage_q8_sun_roof", "Schiebedach"),
        ):
            if by_id.get(eid, {}).get("state") == "on":
                open_parts.append(label)

        return {
            "fahrzeug": val("sensor.room_garage_q8_model"),
            "reichweite": val("sensor.room_garage_q8_range"),
            "ladestand_akku": val("sensor.room_garage_q8_state_of_charge"),
            "ladeziel": val("sensor.room_garage_q8_target_state_of_charge"),
            "ladestatus": val("sensor.room_garage_q8_charging_state"),
            "stecker_eingesteckt": val("binary_sensor.room_garage_q8_plug_state"),
            "ladeleistung": val("sensor.room_garage_q8_charging_power"),
            "restladezeit": val("sensor.room_garage_q8_remaining_charge_time"),
            "kilometerstand": val("sensor.room_garage_q8_mileage"),
            "standort": val("device_tracker.room_garage_q8_position"),
            "verriegelt": val("lock.room_garage_q8_door_lock"),
            "tueren_kofferraum_status": val("sensor.room_garage_q8_doors_trunk_state"),
            "offene_teile": open_parts,
            "klimatisierung": val("climate.room_garage_q8_climatisation"),
            "standheizung": val("switch.room_garage_q8_preheater"),
            "letztes_update": val("sensor.room_garage_q8_last_update"),
        }

    async def get_energy_and_appliances(self) -> dict[str, Any]:
        """Return PV/solar, heat pump, watermeter, vacuums, garage door, and appliances."""
        states = await self._fetch_states()
        by_id = {s["entity_id"]: s for s in states}

        def val(eid: str) -> str:
            s = by_id.get(eid)
            if not s:
                return "unbekannt"
            u = s.get("attributes", {}).get("unit_of_measurement", "")
            st = str(s.get("state", "unbekannt"))
            return f"{st} {u}".strip() if u and st not in ("unknown", "unavailable") else st

        return {
            "pv_erzeugung_heute": val("sensor.daily_pv_generation"),
            "pv_erzeugt_gerade": val("binary_sensor.pv_generating"),
            "pv_prognose_heute": val("sensor.solcast_pv_forecast_prognose_heute"),
            "pv_prognose_morgen": val("sensor.solcast_pv_forecast_prognose_morgen"),
            "bester_pv_slot": val("sensor.bester_pv_slot"),
            "pv_gesamtvorteil_heute": val("sensor.pv_gesamtvorteil_heute"),
            "waermepumpe_leistung": val("sensor.stromverbrauch_warmepumpe"),
            "brauchwasser_temperatur": val("sensor.brauchwassertemperatur_temperatur_brauchwasser"),
            "wasserverbrauch_heute": val("sensor.watermeter_wasserverbrauch_tag"),
            "wasserverbrauch_woche": val("sensor.watermeter_wasserverbrauch_woche"),
            "wasserverbrauch_monat": val("sensor.watermeter_wasserverbrauch_monat"),
            "garagentor": val("cover.smart_garage_door_2203189508769536103248e1e98c043a_garage"),
            "saugroboter_og_roooobert": val("vacuum.roooobert"),
            "saugroboter_eg_saubaaar": val("vacuum.saubaaar"),
            "geschirrspueler_tuer": val("binary_sensor.geschirrspuler_tur"),
            "waschmaschine_leistung_a": val("sensor.waschmaschine_channel_a_power"),
            "trockner_status": val("sensor.trockner_operation_state"),
        }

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
                if not attrs.get("entity_id"):
                    lights_on.append(attrs.get("friendly_name") or eid)

        room_temps: dict[str, dict[str, Any]] = {}
        for s in states:
            eid = s["entity_id"]
            if not eid.startswith("climate.sensor_"):
                continue
            attrs = s.get("attributes", {})
            room = (attrs.get("friendly_name") or eid).replace("Sensor ", "").strip()
            room_temps[room] = {
                "ist_c": attrs.get("current_temperature"),
                "soll_c": attrs.get("temperature"),
            }

        return {
            "abwesenheitsmodus": val("input_boolean.abwesenheitsmodus"),
            "personen": persons,
            "haustuer_schloss": val("lock.haustur_1"),
            "garagentor": val("cover.smart_garage_door_2203189508769536103248e1e98c043a_garage"),
            "offene_tueren_fenster": open_contacts[:10],
            "lichter_an_anzahl": len(lights_on),
            "lichter_an": lights_on[:8],
            "audi_q8": {
                "reichweite": val("sensor.room_garage_q8_range"),
                "akku": val("sensor.room_garage_q8_state_of_charge"),
                "ladestatus": val("sensor.room_garage_q8_charging_state"),
                "standort": val("device_tracker.room_garage_q8_position"),
            },
            "homeserver_warnung": val("binary_sensor.homeserver_warnung"),
            "edv_rack_leistung": val("sensor.edv_rack_leistung"),
            "local_lvm_auslastung": val("sensor.sys_controlroom_5_storage_local_lvm_auslastung"),
            "batterie_schwach_anzahl": val("sensor.batterie_schwach"),
            "wasserverbrauch_heute": val("sensor.watermeter_wasserverbrauch_tag"),
            "zimmer_temperaturen_ist_und_soll": room_temps,
            "aussen_hoechsttemperatur_heute": val(
                "sensor.controlroom_hermetschwil_staffeln_hochsttemperatur_heute"
            ),
        }

    async def search_entities(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        """Smart German/English synonym & area-aware ranked search over all HA entities."""
        await self._ensure_area_map()
        states = await self._fetch_states()
        raw_terms = [t for t in re.split(r"[\s,./_-]+", query.strip()) if len(t) >= 2]
        if not raw_terms:
            return []

        expanded_groups = [expand_term_synonyms(t) for t in raw_terms]
        scored: list[tuple[int, dict[str, Any]]] = []

        for s in states:
            eid = s["entity_id"]
            attrs = s.get("attributes", {})
            fname = str(attrs.get("friendly_name") or "")
            area = self._entity_to_area.get(eid, "")
            hay = f"{eid} {fname} {area}".lower()
            hay_norm = _norm(hay)

            matched_groups = 0
            score = 0
            for grp in expanded_groups:
                if any(tok in hay or tok in hay_norm for tok in grp):
                    matched_groups += 1
                    score += 10

            if matched_groups == 0:
                continue

            # Strongly reward matching ALL query concepts, but still allow partial fuzzy hits
            if matched_groups == len(expanded_groups):
                score += 25
            elif len(expanded_groups) >= 2 and matched_groups < max(1, len(expanded_groups) - 1):
                continue

            # Prefer high-signal domains & non-unavailable states; demote UniFi/update noise
            domain = eid.split(".", 1)[0]
            if domain in ("sensor", "binary_sensor", "climate", "light", "cover", "lock", "vacuum", "switch"):
                score += 4
            if any(noise in eid.lower() for noise in NOISE_SUBSTRINGS):
                score -= 15
            st = str(s.get("state", ""))
            if st in ("unknown", "unavailable"):
                score -= 6

            unit = attrs.get("unit_of_measurement", "")
            entry: dict[str, Any] = {
                "entity_id": eid,
                "name": fname or eid,
                "raum": re.sub(r"^(Room_|Zone_|Sys_)", "", area).replace("_", " ") if area else "",
                "state": st,
                "unit": unit,
            }
            if eid.startswith("climate."):
                entry["ist_temperatur_c"] = attrs.get("current_temperature")
                entry["soll_temperatur_c"] = attrs.get("temperature")
            scored.append((score, entry))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [entry for _, entry in scored[:limit]]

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
            return {"f": raw_f, "c": _f_to_c(raw_f)}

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
                "pumpe": by_id.get("switch.pool_pump", {}).get("state", "unbekannt"),
                "heater": by_id.get("switch.pool_heater", {}).get("state", "unbekannt"),
            },
            "spa": {
                "modus": spa.get("state", "unbekannt"),
                "soll": temp_pair(spa_a.get("temperature")),
                "pumpe": by_id.get("switch.spa_pump", {}).get("state", "unbekannt"),
            },
            "frontdoor_schloss": by_id.get("lock.frontdoor", {}).get("state", "unbekannt"),
            "tueren_sensoren": doors,
            "lichter_an_anzahl": len(lights_on),
            "lichter_an": lights_on[:8],
            "read_only": True,
        }

    async def search_entities(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Read-only fuzzy synonym entity search on Cape Coral Home Assistant."""
        states = await self._fetch_states()
        raw_terms = [t for t in re.split(r"[\s,./_-]+", query.strip()) if len(t) >= 2]
        if not raw_terms:
            return []
        expanded = [expand_term_synonyms(t) for t in raw_terms]
        scored: list[tuple[int, dict[str, Any]]] = []
        for s in states:
            eid = s["entity_id"]
            attrs = s.get("attributes", {})
            fname = str(attrs.get("friendly_name") or "")
            hay = f"{eid} {fname}".lower()
            hay_norm = _norm(hay)
            hits = sum(1 for grp in expanded if any(tok in hay or tok in hay_norm for tok in grp))
            if hits == 0:
                continue
            score = hits * 10 + (20 if hits == len(expanded) else 0)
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
            scored.append((score, entry))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [entry for _, entry in scored[:limit]]
