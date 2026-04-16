from __future__ import annotations

"""CoT XML encoder for runtime position events."""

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
    ET.SubElement(
        detail,
        "contact",
        {
            "callsign": str(tak["contact_callsign"] or identity["short_name"] or identity["uid"] or event.id),
        },
    )
    ET.SubElement(
        detail,
        "__group",
        {
            "name": str(tak["tak_group_name"] or "Ham Router"),
            "role": str(tak["tak_group_role"] or _default_group_role(event)),
        },
    )
    if event.is_object():
        object_attrs = {
            "name": str(event.object_name or event.id),
        }
        if event.owner_id:
            object_attrs["owner"] = str(event.owner_id)
        if event.tactical_name:
            object_attrs["tactical_name"] = str(event.tactical_name)
        if event.symbol_table:
            object_attrs["symbol_table"] = str(event.symbol_table)
        if event.symbol_code:
            object_attrs["symbol_code"] = str(event.symbol_code)
        ET.SubElement(detail, "ham_router_object", object_attrs)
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
    canonical["text"]["remarks"] = event.message
    canonical["tak"]["cot_version"] = "2.0"
    canonical["tak"]["cot_type"] = "b-m-p-w" if event.is_object() else "a-f-G-U-C"
    canonical["tak"]["how"] = "m-g"
    canonical["tak"]["start_utc"] = canonical["position"]["timestamp_utc"]
    canonical["tak"]["stale_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp + event.ttl))
    canonical["tak"]["contact_callsign"] = _contact_callsign(event)
    canonical["tak"]["tak_group_name"] = "Ham Router"
    canonical["tak"]["tak_group_role"] = _default_group_role(event)
    return canonical


def _contact_callsign(event: PositionEvent) -> str:
    if event.is_object():
        return event.tactical_name or event.object_name or event.id
    return event.tactical_name or event.id


def _default_group_role(event: PositionEvent) -> str:
    if event.is_object():
        return "Waypoint"
    return "Team Member"

__all__ = [
    "encode_event_to_cot_xml",
    "position_event_to_canonical",
]
