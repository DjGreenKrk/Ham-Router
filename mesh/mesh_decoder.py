from __future__ import annotations

"""Legacy Meshtastic decoder implementation behind mesh.decoder."""

import re
from typing import Any

from core.model import MessageEvent, PositionEvent, Source
from mesh.parser import canonical_to_event, parse_meshtastic_packet


APRS_TEXT_RE = re.compile(
    r"^\[APRS (?P<source>.+?)(?:->(?P<target>.+?))?(?: #(?P<message_id>[^\]]+))?\] (?P<message>.*)$"
)


def decode_mesh_packet(
    packet: dict[str, Any],
    *,
    source_id: str,
    target_id: str | None = None,
) -> PositionEvent | MessageEvent | None:
    canonical = parse_meshtastic_packet(packet)
    decoded = packet.get("decoded") or {}
    portnum = canonical.get("comms", {}).get("portnum")

    if "position" in decoded or portnum == "POSITION_APP":
        native_position = decode_mesh_position_packet(packet, source_id=source_id, canonical=canonical)
        if native_position is not None:
            return native_position

    text_event = decode_mesh_text_packet(
        packet,
        source_id=source_id,
        target_id=target_id,
    )
    if text_event is not None:
        return text_event

    return canonical_to_event(
        canonical,
        source_id=source_id,
        target_id=target_id,
        raw=packet,
    )


def decode_mesh_text_packet(
    packet: dict[str, Any],
    *,
    source_id: str,
    target_id: str | None = None,
) -> PositionEvent | MessageEvent | None:
    decoded = packet.get("decoded") or {}
    text = decoded.get("text")
    if not text:
        return None
    return decode_mesh_text_payload(str(text).strip(), source_id=source_id, target_id=target_id, raw=packet)


def decode_mesh_text_payload(
    text: str,
    *,
    source_id: str,
    target_id: str | None = None,
    raw: dict[str, Any] | None = None,
) -> PositionEvent | MessageEvent | None:
    if not text:
        return None

    if text.startswith("APRS_POS|"):
        values = _parse_pipe_payload(text)
        event_id = values.get("id") or source_id
        lat = _parse_float(values.get("lat"))
        lon = _parse_float(values.get("lon"))
        if lat is None or lon is None:
            return None
        return PositionEvent(
            id=event_id,
            entity_kind=values.get("entity") or ("object" if values.get("object") else "station"),
            type="object" if values.get("entity") == "object" or values.get("object") else "position",
            lat=lat,
            lon=lon,
            tactical_name=values.get("name") or None,
            message=values.get("msg") or None,
            object_name=values.get("object") or None,
            owner_id=values.get("owner") or None,
            symbol_table=values.get("symbol_table") or None,
            symbol_code=values.get("symbol_code") or None,
            source=Source.MESHTASTIC,
            raw=raw or {"mesh_text": text},
        )

    aprs_match = APRS_TEXT_RE.match(text)
    if aprs_match:
        event_source = (aprs_match.group("source") or source_id).strip()
        event_target = (aprs_match.group("target") or target_id or "").strip() or None
        event_message = (aprs_match.group("message") or "").strip()
        return MessageEvent(
            id=event_source,
            target=event_target,
            message=event_message,
            message_id=(aprs_match.group("message_id") or "").strip() or None,
            source=Source.MESHTASTIC,
            raw=raw or {"mesh_text": text},
        )

    return MessageEvent(
        id=source_id,
        target=target_id,
        message=text,
        source=Source.MESHTASTIC,
        raw=raw or {"mesh_text": text},
    )


def decode_mesh_position_packet(
    packet: dict[str, Any],
    *,
    source_id: str,
    canonical: dict[str, Any] | None = None,
) -> PositionEvent | None:
    position = (canonical or {}).get("position", {})
    if not position:
        canonical = canonical or parse_meshtastic_packet(packet)
        position = canonical.get("position", {})

    lat = position.get("lat")
    lon = position.get("lon")
    if lat is None or lon is None:
        return None
    return PositionEvent(
        id=source_id,
        entity_kind="station",
        type="position",
        lat=float(lat),
        lon=float(lon),
        alt=position.get("alt_m"),
        source=Source.MESHTASTIC,
        raw=packet,
    )


def _parse_pipe_payload(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for part in text.split("|")[1:]:
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _parse_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None
