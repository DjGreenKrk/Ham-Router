from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from core.canonical import empty_canonical_event
from core.model import MessageEvent, PositionEvent, Source
from core.state import StateStore


@dataclass(slots=True)
class CoTConfig:
    enabled: bool = True


class CoTAdapter:
    source_name = Source.COT

    def __init__(self, config: CoTConfig | None = None) -> None:
        self.config = config or CoTConfig()
        self.log = logging.getLogger("cot")
        self.state_store: StateStore | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("cot", "offline", "not connected")

    async def connect(self) -> None:
        if not self.config.enabled:
            self.log.info("CoT adapter disabled")
            if self.state_store:
                self.state_store.update_status("cot", "disabled", "adapter disabled")
            return
        self.log.info("CoT adapter stub ready")
        if self.state_store:
            self.state_store.update_status("cot", "online", "stub ready")

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled:
            self.log.debug("CoT send skipped: adapter disabled")
            return
        if not isinstance(event, PositionEvent):
            self.log.debug("CoT send skipped: unsupported event type %s", type(event).__name__)
            return
        if not event.is_position():
            self.log.debug("CoT send skipped: no position")
            return
        xml = build_cot_event(event)
        self.log.info("CoT stub send: %s", xml)

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if self.state_store:
            state = "disabled" if not self.config.enabled else "online"
            detail = "runtime config updated" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        if self.state_store:
            state = "disabled" if not self.config.enabled else "online"
            detail = "manual reconnect requested" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        self.log.info("CoT reconnect requested (stub)")


def build_cot_event(event: PositionEvent) -> str:
    canonical = position_event_to_canonical(event)
    position = canonical["position"]
    tak = canonical["tak"]
    identity = canonical["identity"]
    text = canonical["text"]

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp))
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp + event.ttl))

    root = ET.Element(
        "event",
        {
            "version": str(tak["cot_version"] or "2.0"),
            "uid": str(identity["uid"] or event.id),
            "type": str(tak["cot_type"] or "a-f-G-U-C"),
            "time": str(position["timestamp_utc"] or now),
            "start": str(tak["start_utc"] or now),
            "stale": str(tak["stale_utc"] or stale),
            "how": str(tak["how"] or "m-g"),
        },
    )
    if position["lat"] is not None and position["lon"] is not None:
        ET.SubElement(
            root,
            "point",
            {
                "lat": str(position["lat"]),
                "lon": str(position["lon"]),
                "hae": str(position["alt_m"] or 0),
                "ce": str(position["ce_m"] or 9999999),
                "le": str(position["le_m"] or 9999999),
            },
        )
    detail = ET.SubElement(root, "detail")
    remarks = ET.SubElement(detail, "remarks")
    remarks.text = str(text["remarks"] or text["comment"] or "")
    logging.getLogger("cot").debug(
        "CoT canonical -> xml source=%s lat=%s lon=%s type=%s",
        identity["uid"],
        position["lat"],
        position["lon"],
        tak["cot_type"] or "a-f-G-U-C",
    )
    return ET.tostring(root, encoding="unicode")


def position_event_to_canonical(event: PositionEvent) -> dict[str, object]:
    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "cot_xml"
    canonical["meta"]["source_subtype"] = "position"
    canonical["meta"]["parser_version"] = 1
    canonical["identity"]["uid"] = event.object_name or event.id
    canonical["identity"]["callsign"] = event.owner_id or event.id
    canonical["identity"]["short_name"] = event.tactical_name or event.object_name or event.id
    canonical["identity"]["object_type"] = "unknown" if event.is_object() else "person"
    canonical["position"]["lat"] = event.lat
    canonical["position"]["lon"] = event.lon
    canonical["position"]["alt_m"] = event.alt
    canonical["position"]["ce_m"] = 9999999
    canonical["position"]["le_m"] = 9999999
    canonical["position"]["timestamp_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp))
    canonical["text"]["comment"] = event.message
    if event.is_object():
        parts = [f"APRS object {event.object_name or event.id}"]
        if event.owner_id:
            parts.append(f"owner {event.owner_id}")
        if event.message:
            parts.append(event.message)
        canonical["text"]["remarks"] = " | ".join(parts)
    else:
        canonical["text"]["remarks"] = event.message
    canonical["tak"]["cot_version"] = "2.0"
    canonical["tak"]["cot_type"] = "b-m-p-s-p-loc" if event.is_object() else "a-f-G-U-C"
    canonical["tak"]["how"] = "m-g"
    canonical["tak"]["start_utc"] = canonical["position"]["timestamp_utc"]
    canonical["tak"]["stale_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp + event.ttl))
    logging.getLogger("cot").debug(
        "CoT canonical event created format=%s subtype=%s entity=%s uid=%s lat=%s lon=%s",
        canonical["meta"]["source_format"],
        canonical["meta"]["source_subtype"],
        event.entity_kind,
        canonical["identity"]["uid"],
        canonical["position"]["lat"],
        canonical["position"]["lon"],
    )
    return canonical
