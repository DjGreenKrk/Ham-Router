from __future__ import annotations

"""Meshtastic payload encoder with MeshTAK protobuf as the primary path."""

import zlib
from typing import Any

from meshtastic.protobuf import atak_pb2

from core.model import MessageEvent, PositionEvent
from cot.encoder import encode_event_to_cot_xml
from cot.tak_mapper import message_event_chat_route, message_event_to_tak_common, position_event_to_tak_common


def encode_mesh_tak_packet(
    event: PositionEvent | MessageEvent,
    *,
    detail_enabled: bool = True,
    detail_compress: bool = True,
    detail_compress_threshold: int = 180,
) -> tuple[bytes, dict[str, Any]]:
    packet = atak_pb2.TAKPacket()
    summary: dict[str, Any] = {
        "variant": None,
        "compressed": False,
        "contact_callsign": None,
        "device_callsign": None,
        "target": None,
    }

    if isinstance(event, PositionEvent):
        common = position_event_to_tak_common(event)
        _apply_common_fields(packet, common)
        summary["contact_callsign"] = common.contact_callsign
        summary["device_callsign"] = common.device_callsign

        if event.lat is not None and event.lon is not None:
            packet.pli.latitude_i = int(round(float(event.lat) * 10_000_000))
            packet.pli.longitude_i = int(round(float(event.lon) * 10_000_000))
            if event.alt is not None:
                packet.pli.altitude = int(round(float(event.alt)))
            if event.speed is not None:
                packet.pli.speed = max(0, int(round(float(event.speed))))
            if event.heading is not None:
                packet.pli.course = max(0, int(round(float(event.heading))))
            summary["variant"] = "pli"

        if detail_enabled and event.is_object():
            detail_bytes = encode_event_to_cot_xml(event).encode("utf-8")
            compressed, payload = _encode_detail_payload(
                detail_bytes,
                compress=detail_compress,
                threshold=detail_compress_threshold,
            )
            packet.detail = payload
            packet.is_compressed = compressed
            summary["compressed"] = compressed
            summary["variant"] = "detail" if summary["variant"] is None else "pli+detail"

        return packet.SerializeToString(), summary

    common = message_event_to_tak_common(event)
    _apply_common_fields(packet, common)
    chatroom, destination = message_event_chat_route(event)
    packet.chat.message = event.message
    packet.chat.to = destination
    if event.target:
        packet.chat.to_callsign = event.target
    summary["variant"] = "chat"
    summary["target"] = destination
    summary["contact_callsign"] = common.contact_callsign
    summary["device_callsign"] = common.device_callsign
    return packet.SerializeToString(), summary


def encode_position_payload(event: PositionEvent) -> str:
    parts = [
        "APRS_POS",
        f"entity={event.entity_kind}",
        f"id={event.id}",
        f"name={event.tactical_name or ''}",
        f"lat={event.lat}",
        f"lon={event.lon}",
        f"ts={event.timestamp}",
    ]
    if event.object_name:
        parts.append(f"object={event.object_name}")
    if event.owner_id:
        parts.append(f"owner={event.owner_id}")
    if event.symbol_table:
        parts.append(f"symbol_table={event.symbol_table}")
    if event.symbol_code:
        parts.append(f"symbol_code={event.symbol_code}")
    if event.message:
        parts.append(f"msg={event.message}")
    return "|".join(parts)


def encode_text_payload(event: MessageEvent) -> str:
    if event.target:
        if event.message_id:
            return f"[APRS {event.id}->{event.target} #{event.message_id}] {event.message}"
        return f"[APRS {event.id}->{event.target}] {event.message}"

    if event.message_id:
        return f"[APRS {event.id} #{event.message_id}] {event.message}"
    return f"[APRS {event.id}] {event.message}"


def build_waypoint_fields(event: PositionEvent) -> tuple[str, str]:
    label_source = event.object_name or event.tactical_name or event.id
    label = label_source.strip()[:30]
    if event.is_object():
        description_parts = [f"Object {event.object_name or event.id}"]
        if event.owner_id:
            description_parts.append(f"owner {event.owner_id}")
    else:
        description_parts = [f"Station {event.id}"]
    if event.message:
        description_parts.append(event.message.strip())
    return label, " | ".join(description_parts)[:120]


def build_waypoint_id(source_id: str) -> int:
    value = 0
    for char in source_id.upper():
        value = ((value * 33) + ord(char)) % 1_000_000_000
    return value or 1


def _apply_common_fields(packet: atak_pb2.TAKPacket, common) -> None:
    packet.contact.callsign = common.contact_callsign
    packet.contact.device_callsign = common.device_callsign
    packet.group.team = atak_pb2.Team.Value(common.mesh_team)
    packet.group.role = atak_pb2.MemberRole.Value(common.mesh_role)
    if common.battery is not None:
        packet.status.battery = int(common.battery)


def _encode_detail_payload(data: bytes, *, compress: bool, threshold: int) -> tuple[bool, bytes]:
    if compress and len(data) >= threshold:
        return True, zlib.compress(data)
    return False, data


__all__ = [
    "build_waypoint_fields",
    "build_waypoint_id",
    "encode_mesh_tak_packet",
    "encode_position_payload",
    "encode_text_payload",
]
