from __future__ import annotations

"""CoT XML encoder for runtime position and message events."""

import time
import xml.etree.ElementTree as ET

from core.canonical import empty_canonical_event
from core.model import MessageEvent, PositionEvent
from cot.symbol_mapper import map_aprs_symbol_to_cot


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
    if event.symbol_table or event.symbol_code:
        symbol_mapping = map_aprs_symbol_to_cot(
            event.symbol_table,
            event.symbol_code,
            entity_kind=event.entity_kind,
            prefer_marker_for_objects=False,
        )
        symbol_attrs = {"category": symbol_mapping.category}
        if event.symbol_table:
            symbol_attrs["symbol_table"] = str(event.symbol_table)
        if event.symbol_code:
            symbol_attrs["symbol_code"] = str(event.symbol_code)
        if symbol_mapping.cot_type:
            symbol_attrs["cot_type"] = str(symbol_mapping.cot_type)
        ET.SubElement(detail, "ham_router_aprs", symbol_attrs)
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


def encode_message_to_cot_xml(event: MessageEvent) -> str:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp))
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp + event.ttl))
    chatroom, destination = _chat_route(event)
    message_token = str(event.message_id or event.timestamp)
    message_uid = f"GeoChat.{event.id}.{chatroom}.{message_token}"

    root = ET.Element(
        "event",
        {
            "version": "2.0",
            "uid": message_uid,
            "type": "b-t-f",
            "time": now,
            "start": now,
            "stale": stale,
            "how": "h-g-i-g-o",
        },
    )
    ET.SubElement(
        root,
        "point",
        {
            "lat": "0",
            "lon": "0",
            "hae": "9999999",
            "ce": "9999999",
            "le": "9999999",
        },
    )
    detail = ET.SubElement(root, "detail")
    chat = ET.SubElement(
        detail,
        "__chat",
        {
            "chatroom": chatroom,
            "groupOwner": "false",
            "id": chatroom,
            "messageId": message_token,
            "senderCallsign": str(event.id),
        },
    )
    ET.SubElement(
        chat,
        "chatgrp",
        {
            "id": chatroom,
            "uid0": str(event.id),
            "uid1": destination,
        },
    )
    marti = ET.SubElement(detail, "marti")
    ET.SubElement(marti, "dest", {"callsign": destination})
    remarks = ET.SubElement(
        detail,
        "remarks",
        {
            "source": str(event.id),
            "to": destination,
            "time": now,
        },
    )
    remarks.text = str(event.message)
    return ET.tostring(root, encoding="unicode")


def position_event_to_canonical(event: PositionEvent) -> dict[str, object]:
    symbol_mapping = map_aprs_symbol_to_cot(
        event.symbol_table,
        event.symbol_code,
        entity_kind=event.entity_kind,
        prefer_marker_for_objects=event.is_object(),
    )
    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "cot_xml"
    canonical["meta"]["source_subtype"] = "position"
    canonical["meta"]["parser_version"] = 1
    canonical["identity"]["uid"] = event.object_name or event.id
    canonical["identity"]["callsign"] = event.owner_id or event.id
    canonical["identity"]["short_name"] = event.tactical_name or event.object_name or event.id
    canonical["identity"]["object_type"] = symbol_mapping.category
    canonical["position"]["lat"] = event.lat
    canonical["position"]["lon"] = event.lon
    canonical["position"]["alt_m"] = event.alt
    canonical["position"]["ce_m"] = 9999999
    canonical["position"]["le_m"] = 9999999
    canonical["position"]["timestamp_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event.timestamp))
    canonical["text"]["comment"] = event.message
    canonical["text"]["remarks"] = event.message
    canonical["tak"]["cot_version"] = "2.0"
    canonical["tak"]["cot_type"] = symbol_mapping.cot_type or ("b-m-p-w" if event.is_object() else "a-f-G-U-C")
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


def _chat_route(event: MessageEvent) -> tuple[str, str]:
    target = (event.target or "").strip()
    subtype = _message_subtype(event)

    if subtype == "bulletin":
        bulletin_room = target or "BULLETIN"
        return bulletin_room, bulletin_room

    if subtype == "group_message":
        source_chat = (event.id or "").strip() or "UNKNOWN"
        return source_chat, source_chat

    if not target:
        source_chat = (event.id or "").strip() or "UNKNOWN"
        return source_chat, source_chat

    return target, target


def _message_subtype(event: MessageEvent) -> str:
    raw = event.raw if isinstance(event.raw, dict) else {}
    canonical = raw.get("canonical")
    if isinstance(canonical, dict):
        meta = canonical.get("meta")
        if isinstance(meta, dict):
            subtype = str(meta.get("source_subtype") or "").strip()
            if subtype:
                return subtype

    target = (event.target or "").strip().upper()
    if target.startswith("BLN"):
        return "bulletin"
    if target.startswith("TEAM") or target in {"GRUPA", "GROUP", "ALL"}:
        return "group_message"
    return "private_message"

__all__ = [
    "encode_message_to_cot_xml",
    "encode_event_to_cot_xml",
    "position_event_to_canonical",
]
