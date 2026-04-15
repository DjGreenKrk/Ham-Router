from __future__ import annotations

"""Legacy CoT encoding implementation behind cot.encoder."""

import time
import xml.etree.ElementTree as ET

from core.canonical import empty_canonical_event
from core.model import PositionEvent


def encode_event_to_cot_xml(event: PositionEvent) -> str:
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
    return canonical
