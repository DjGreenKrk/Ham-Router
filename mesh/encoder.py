from __future__ import annotations

"""Meshtastic payload encoder for compact APRS-derived mesh transport."""

from core.model import MessageEvent, PositionEvent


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

__all__ = [
    "build_waypoint_fields",
    "build_waypoint_id",
    "encode_position_payload",
    "encode_text_payload",
]
