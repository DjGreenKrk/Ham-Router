from __future__ import annotations

"""Meshtastic RX parser/decoder producing runtime events plus canonical metadata."""

import base64
import logging
import re
import zlib
from typing import Any

from meshtastic.protobuf import atak_pb2

from core.canonical import empty_canonical_event, iso_utc_now, to_iso_utc
from core.model import MessageEvent, PositionEvent, Source, build_raw_payload
from cot.parser import CoTParseError, parse_cot_xml
from cot.tak_mapper import (
    apply_tak_metadata_to_canonical,
    classify_message_subtype,
    merge_tak_common_into_position_event,
)


log = logging.getLogger("mesh.parser")

APRS_TEXT_RE = re.compile(
    r"^\[APRS (?P<source>.+?)(?:->(?P<target>.+?))?(?: #(?P<message_id>[^\]]+))?\] (?P<message>.*)$"
)


class MeshtasticParseError(ValueError):
    def __init__(self, message: str, *, packet: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.packet = packet or {}


def parse_meshtastic_packet(packet: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(packet, dict):
        raise MeshtasticParseError("Meshtastic packet must be a dict")

    canonical = empty_canonical_event()
    decoded = packet.get("decoded") or {}
    if not isinstance(decoded, dict):
        decoded = {}

    effective_portnum = _effective_portnum(decoded)

    canonical["meta"]["source_format"] = "meshtastic_protobuf"
    canonical["meta"]["source_subtype"] = effective_portnum
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = repr(packet)
    canonical["meta"]["received_at_utc"] = iso_utc_now()
    canonical["meta"]["message_id"] = _safe_str(packet.get("id"))
    canonical["meta"]["raw_bytes_b64"] = _extract_payload_b64(decoded)

    canonical["identity"]["uid"] = _safe_str(packet.get("id")) or packet.get("fromId")
    canonical["identity"]["device_id"] = packet.get("fromId")
    canonical["identity"]["node_id"] = packet.get("fromId")

    canonical["comms"]["channel_index"] = packet.get("channel")
    canonical["comms"]["portnum"] = effective_portnum
    canonical["comms"]["hop_limit"] = packet.get("hopLimit") or packet.get("hop_limit")
    canonical["comms"]["hop_start"] = packet.get("hopStart") or packet.get("hop_start")
    canonical["comms"]["want_ack"] = packet.get("wantAck") or packet.get("want_ack")
    canonical["comms"]["want_response"] = decoded.get("wantResponse") or decoded.get("want_response")
    canonical["comms"]["priority"] = packet.get("priority")
    canonical["comms"]["rx_time_utc"] = to_iso_utc(packet.get("rxTime") or packet.get("rx_time"))
    canonical["comms"]["rx_rssi_dbm"] = packet.get("rxRssi") or packet.get("rx_rssi")
    canonical["comms"]["rx_snr_db"] = packet.get("rxSnr") or packet.get("rx_snr")
    canonical["comms"]["destination"] = packet.get("toId")

    _apply_user_fields(canonical, decoded.get("user"))
    _apply_position_fields(canonical, decoded.get("position"))
    _apply_text_fields(canonical, decoded)
    _apply_telemetry_fields(canonical, decoded.get("telemetry"))
    _apply_simulator_fields(canonical, decoded.get("simulator"))
    _apply_tak_fields(canonical, decoded)

    log.debug(
        "Meshtastic canonical event created format=%s subtype=%s from=%s to=%s portnum=%s raw_b64=%s",
        canonical["meta"]["source_format"],
        canonical["meta"]["source_subtype"],
        canonical["identity"]["device_id"],
        canonical["comms"]["destination"],
        canonical["comms"]["portnum"],
        bool(canonical["meta"]["raw_bytes_b64"]),
    )

    return canonical


def canonical_to_mesh_event(
    canonical: dict[str, Any],
    *,
    source_id: str | None,
    target_id: str | None = None,
    raw: dict[str, Any] | None = None,
) -> PositionEvent | MessageEvent | None:
    position = canonical.get("position", {})
    text = canonical.get("text", {})
    meta = canonical.get("meta", {})
    identity = canonical.get("identity", {})

    if not source_id:
        return None

    if text.get("text"):
        event = MessageEvent(
            id=source_id,
            target=target_id,
            message=text["text"],
            message_id=meta.get("message_id"),
            source=Source.MESHTASTIC,
            raw=build_raw_payload(canonical=canonical, raw_context=raw),
        )
        log.debug(
            "Meshtastic canonical -> %s source=%s subtype=%s target=%r msg_id=%r",
            event.kind,
            event.id,
            canonical.get("meta", {}).get("source_subtype"),
            event.target,
            event.message_id,
        )
        return event

    if position.get("lat") is not None and position.get("lon") is not None:
        tactical_name = identity.get("callsign") or identity.get("short_name") or source_id
        message = text.get("comment") or text.get("status_text") or text.get("remarks")
        event = PositionEvent(
            id=source_id,
            entity_kind="station",
            lat=float(position["lat"]),
            lon=float(position["lon"]),
            alt=position.get("alt_m"),
            speed=canonical.get("motion", {}).get("speed_mps"),
            heading=canonical.get("motion", {}).get("course_deg"),
            tactical_name=tactical_name,
            message=message,
            source=Source.MESHTASTIC,
            raw=build_raw_payload(canonical=canonical, raw_context=raw),
        )
        log.debug(
            "Meshtastic canonical -> %s source=%s subtype=%s lat=%s lon=%s",
            event.kind,
            event.id,
            canonical.get("meta", {}).get("source_subtype"),
            event.lat,
            event.lon,
        )
        return event

    return None


def decode_mesh_packet(
    packet: dict[str, Any],
    *,
    source_id: str,
    target_id: str | None = None,
) -> PositionEvent | MessageEvent | None:
    canonical = parse_meshtastic_packet(packet)
    decoded = packet.get("decoded") or {}
    portnum = canonical.get("comms", {}).get("portnum")

    if portnum == "ATAK_PLUGIN":
        payload_b64 = canonical.get("meta", {}).get("raw_bytes_b64")
        if not payload_b64:
            log.warning("Meshtastic RX | mesh-tak | dropped | reason=missing-payload packet=%s", packet)
            return None
        try:
            payload = base64.b64decode(payload_b64)
        except (TypeError, ValueError) as exc:
            log.warning("Meshtastic RX | mesh-tak | dropped | reason=payload-b64 error=%s", exc)
            return None
        return decode_mesh_tak_packet_payload(
            payload,
            source_id=source_id,
            target_id=target_id,
            packet=packet,
            canonical=canonical,
        )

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

    return canonical_to_mesh_event(
        canonical,
        source_id=source_id,
        target_id=target_id,
        raw=packet,
    )


def decode_mesh_tak_packet_payload(
    payload: bytes,
    *,
    source_id: str,
    target_id: str | None = None,
    packet: dict[str, Any] | None = None,
    canonical: dict[str, Any] | None = None,
) -> PositionEvent | MessageEvent | None:
    tak_packet = atak_pb2.TAKPacket()
    try:
        tak_packet.ParseFromString(payload)
    except Exception as exc:
        log.warning("Meshtastic RX | mesh-tak | dropped | reason=protobuf error=%s", exc)
        return None

    common = _tak_common_fields(tak_packet, source_id)
    variant = _tak_variant(tak_packet)
    log.debug(
        "Meshtastic RX | mesh-tak | decoded | variant=%s compressed=%s source=%s target=%s",
        variant,
        tak_packet.is_compressed,
        common["contact_callsign"],
        target_id,
    )

    if tak_packet.HasField("chat"):
        event = MessageEvent(
            id=common["contact_callsign"],
            target=(tak_packet.chat.to_callsign or tak_packet.chat.to or target_id or "").strip() or None,
            message=tak_packet.chat.message,
            message_id=str(packet.get("id")) if isinstance(packet, dict) and packet.get("id") is not None else None,
            source=Source.MESHTASTIC,
            raw=build_raw_payload(
                canonical=_mesh_tak_canonical_for_message(
                    tak_packet,
                    source_id=source_id,
                    target_id=target_id,
                    common=common,
                    packet_id=packet.get("id") if isinstance(packet, dict) else None,
                ),
                raw_context={
                    "mesh_packet": packet,
                    "mesh_tak_variant": variant,
                    "mesh_tak_compressed": tak_packet.is_compressed,
                },
            ),
        )
        log.debug(
            "Meshtastic RX | mesh-tak | event | variant=chat source=%s target=%s subtype=%s",
            event.id,
            event.target,
            classify_message_subtype(event.target, event.message),
        )
        return event

    detail_event = None
    if tak_packet.detail:
        detail_payload = bytes(tak_packet.detail)
        if tak_packet.is_compressed:
            try:
                detail_payload = zlib.decompress(detail_payload)
            except zlib.error as exc:
                log.warning("Meshtastic RX | mesh-tak | dropped | reason=detail-decompress error=%s", exc)
                return None
        try:
            detail_text = detail_payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            log.warning("Meshtastic RX | mesh-tak | detail-ignored | reason=utf8 error=%s", exc)
            detail_text = None
        if detail_text:
            try:
                detail_event = parse_cot_xml(detail_text)
            except CoTParseError as exc:
                log.warning("Meshtastic RX | mesh-tak | detail-ignored | reason=cot-parse error=%s", exc)

    if detail_event is not None:
        if isinstance(detail_event, PositionEvent):
            detail_event = merge_tak_common_into_position_event(
                detail_event,
                contact_callsign=common["contact_callsign"],
                device_callsign=common["device_callsign"],
            )
            detail_event = PositionEvent(
                id=detail_event.id,
                timestamp=detail_event.timestamp,
                source=Source.MESHTASTIC,
                ttl=detail_event.ttl,
                raw=detail_event.raw,
                entity_kind=detail_event.entity_kind,
                type=detail_event.type,
                lat=detail_event.lat,
                lon=detail_event.lon,
                alt=detail_event.alt,
                speed=detail_event.speed,
                heading=detail_event.heading,
                tactical_name=detail_event.tactical_name,
                message=detail_event.message,
                symbol_table=detail_event.symbol_table,
                symbol_code=detail_event.symbol_code,
                object_name=detail_event.object_name,
                owner_id=detail_event.owner_id,
            )
            if tak_packet.HasField("pli") and (detail_event.lat is None or detail_event.lon is None):
                detail_event = PositionEvent(
                    id=detail_event.id,
                    timestamp=detail_event.timestamp,
                    source=Source.MESHTASTIC,
                    ttl=detail_event.ttl,
                    raw=detail_event.raw,
                    entity_kind=detail_event.entity_kind,
                    type=detail_event.type,
                    lat=float(tak_packet.pli.latitude_i) / 10_000_000.0,
                    lon=float(tak_packet.pli.longitude_i) / 10_000_000.0,
                    alt=float(tak_packet.pli.altitude) if tak_packet.pli.altitude else detail_event.alt,
                    speed=detail_event.speed,
                    heading=detail_event.heading,
                    tactical_name=detail_event.tactical_name,
                    message=detail_event.message,
                    symbol_table=detail_event.symbol_table,
                    symbol_code=detail_event.symbol_code,
                    object_name=detail_event.object_name,
                    owner_id=detail_event.owner_id,
                )
            if isinstance(detail_event.raw, dict):
                detail_event.raw["mesh_packet"] = packet
                detail_event.raw["mesh_tak_variant"] = variant
                detail_event.raw["mesh_tak_compressed"] = tak_packet.is_compressed
            return detail_event
        if isinstance(detail_event, MessageEvent):
            detail_event = MessageEvent(
                id=detail_event.id,
                timestamp=detail_event.timestamp,
                source=Source.MESHTASTIC,
                ttl=detail_event.ttl,
                raw=detail_event.raw,
                message=detail_event.message,
                target=detail_event.target,
                message_id=detail_event.message_id,
            )
            if isinstance(detail_event.raw, dict):
                detail_event.raw["mesh_packet"] = packet
                detail_event.raw["mesh_tak_variant"] = variant
                detail_event.raw["mesh_tak_compressed"] = tak_packet.is_compressed
            return detail_event

    if tak_packet.HasField("pli"):
        canonical_payload = canonical or empty_canonical_event()
        canonical_payload["meta"]["source_format"] = "meshtastic_tak"
        canonical_payload["meta"]["source_subtype"] = "position"
        canonical_payload["identity"]["callsign"] = common["contact_callsign"]
        canonical_payload["identity"]["uid"] = common["device_callsign"]
        canonical_payload["position"]["lat"] = float(tak_packet.pli.latitude_i) / 10_000_000.0
        canonical_payload["position"]["lon"] = float(tak_packet.pli.longitude_i) / 10_000_000.0
        canonical_payload["position"]["alt_m"] = float(tak_packet.pli.altitude) if tak_packet.pli.altitude else None
        canonical_payload["motion"]["speed_mps"] = float(tak_packet.pli.speed) if tak_packet.pli.speed else None
        canonical_payload["motion"]["course_deg"] = float(tak_packet.pli.course) if tak_packet.pli.course else None
        apply_tak_metadata_to_canonical(
            canonical_payload,
            contact_callsign=common["contact_callsign"],
            cot_group_name=common["group_name"],
            cot_group_role=common["group_role"],
            battery=common["battery"],
        )
        event = PositionEvent(
            id=common["contact_callsign"],
            entity_kind="station",
            type="position",
            lat=float(tak_packet.pli.latitude_i) / 10_000_000.0,
            lon=float(tak_packet.pli.longitude_i) / 10_000_000.0,
            alt=float(tak_packet.pli.altitude) if tak_packet.pli.altitude else None,
            speed=float(tak_packet.pli.speed) if tak_packet.pli.speed else None,
            heading=float(tak_packet.pli.course) if tak_packet.pli.course else None,
            tactical_name=common["contact_callsign"],
            source=Source.MESHTASTIC,
            raw=build_raw_payload(
                canonical=canonical_payload,
                raw_context={
                    "mesh_packet": packet,
                    "mesh_tak_variant": variant,
                    "mesh_tak_compressed": tak_packet.is_compressed,
                },
            ),
        )
        log.debug(
            "Meshtastic RX | mesh-tak | event | variant=pli source=%s lat=%s lon=%s",
            event.id,
            event.lat,
            event.lon,
        )
        return event

    log.warning("Meshtastic RX | mesh-tak | dropped | reason=unsupported-variant")
    return None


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
            raw=build_raw_payload(raw_context=raw or {"mesh_text": text}),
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
            raw=build_raw_payload(raw_context=raw or {"mesh_text": text}),
        )

    return MessageEvent(
        id=source_id,
        target=target_id,
        message=text,
        source=Source.MESHTASTIC,
        raw=build_raw_payload(raw_context=raw or {"mesh_text": text}),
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
        raw=build_raw_payload(canonical=canonical, raw_context=packet),
    )


def _apply_user_fields(canonical: dict[str, Any], user: Any) -> None:
    if not isinstance(user, dict):
        return

    identity = canonical["identity"]
    identity["node_id"] = user.get("id") or identity["node_id"]
    identity["device_id"] = user.get("id") or identity["device_id"]
    identity["short_name"] = user.get("shortName")
    identity["long_name"] = user.get("longName")
    identity["hw_model"] = user.get("hwModel")
    identity["callsign"] = _prefer_callsign(user.get("shortName"), user.get("longName"))


def _apply_position_fields(canonical: dict[str, Any], position: Any) -> None:
    if not isinstance(position, dict):
        return

    pos = canonical["position"]
    motion = canonical["motion"]
    pos["lat"] = _coerce_coordinate(position.get("latitude"), position.get("latitudeI"))
    pos["lon"] = _coerce_coordinate(position.get("longitude"), position.get("longitudeI"))
    pos["alt_m"] = position.get("altitude")
    pos["alt_source"] = "gps" if position.get("altitude") is not None else None
    pos["precision_bits"] = position.get("precisionBits")
    pos["fix_quality"] = position.get("fixQuality")
    pos["sats_in_view"] = position.get("satsInView")
    pos["timestamp_utc"] = to_iso_utc(position.get("time") or position.get("timestamp"))
    pos["location_source"] = position.get("locationSource")

    motion["speed_mps"] = position.get("groundSpeed")
    motion["speed_kph"] = _mps_to_kph(position.get("groundSpeed"))
    motion["course_deg"] = position.get("groundTrack")
    motion["track_deg"] = position.get("groundTrack")


def _apply_text_fields(canonical: dict[str, Any], decoded: dict[str, Any]) -> None:
    text = canonical["text"]
    payload_text = decoded.get("text")
    if payload_text is None:
        data = decoded.get("data")
        if isinstance(data, dict):
            payload_text = data.get("text")

    if payload_text:
        text["text"] = str(payload_text).strip()


def _apply_telemetry_fields(canonical: dict[str, Any], telemetry: Any) -> None:
    if not isinstance(telemetry, dict):
        return

    dest = canonical["telemetry"]
    device_metrics = telemetry.get("deviceMetrics")
    if isinstance(device_metrics, dict):
        dest["battery_pct"] = device_metrics.get("batteryLevel")
        dest["voltage_v"] = device_metrics.get("voltage")
        dest["channel_utilization_pct"] = device_metrics.get("channelUtilization")
        dest["air_util_tx_pct"] = device_metrics.get("airUtilTx")
        dest["uptime_s"] = device_metrics.get("uptimeSeconds")


def _apply_simulator_fields(canonical: dict[str, Any], simulator: Any) -> None:
    if not isinstance(simulator, dict):
        return

    portnum = simulator.get("portnum")
    # meshtasticd wraps simulated packets as SIMULATOR_APP but preserves the
    # inner application in decoded.simulator.portnum. We only promote that
    # embedded port when it exists; real hardware never uses this wrapper.
    if portnum and canonical["comms"]["portnum"] == "SIMULATOR_APP":
        canonical["meta"]["source_subtype"] = portnum
        canonical["comms"]["portnum"] = portnum
    elif portnum and not canonical["meta"]["source_subtype"]:
        canonical["meta"]["source_subtype"] = portnum
    if portnum and not canonical["comms"]["portnum"]:
        canonical["comms"]["portnum"] = portnum

    data_b64 = simulator.get("data")
    if data_b64 and not canonical["meta"]["raw_bytes_b64"]:
        canonical["meta"]["raw_bytes_b64"] = data_b64


def _apply_tak_fields(canonical: dict[str, Any], decoded: dict[str, Any]) -> None:
    portnum = _effective_portnum(decoded)
    if portnum != "ATAK_PLUGIN":
        return

    canonical["tak"]["detail_xml"] = canonical["meta"]["raw_bytes_b64"]
    if canonical["identity"]["object_type"] is None:
        canonical["identity"]["object_type"] = "person"


def _extract_payload_b64(decoded: dict[str, Any]) -> str | None:
    simulator = decoded.get("simulator")
    if decoded.get("portnum") == "SIMULATOR_APP" and isinstance(simulator, dict):
        data_b64 = simulator.get("data")
        if isinstance(data_b64, str) and data_b64:
            return data_b64

    payload = decoded.get("payload")
    if isinstance(payload, bytes):
        return base64.b64encode(payload).decode("ascii")

    data = decoded.get("data")
    if isinstance(data, dict):
        payload = data.get("payload")
        if isinstance(payload, bytes):
            return base64.b64encode(payload).decode("ascii")

    if isinstance(simulator, dict):
        data_b64 = simulator.get("data")
        if isinstance(data_b64, str) and data_b64:
            return data_b64

    return None


def _effective_portnum(decoded: dict[str, Any]) -> Any:
    portnum = decoded.get("portnum")
    if portnum == "SIMULATOR_APP":
        simulator = decoded.get("simulator")
        if isinstance(simulator, dict) and simulator.get("portnum"):
            return simulator.get("portnum")
    return portnum


def _parse_pipe_payload(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for part in text.split("|")[1:]:
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _coerce_coordinate(decimal_value: Any, integer_value: Any) -> float | None:
    if decimal_value is not None:
        try:
            return float(decimal_value)
        except (TypeError, ValueError):
            return None

    if integer_value is not None:
        try:
            return float(integer_value) / 10_000_000.0
        except (TypeError, ValueError):
            return None

    return None


def _parse_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _mps_to_kph(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value) * 3.6
    except (TypeError, ValueError):
        return None


def _prefer_callsign(short_name: Any, long_name: Any) -> str | None:
    for candidate in (short_name, long_name):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _safe_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _tak_variant(packet: atak_pb2.TAKPacket) -> str:
    if packet.HasField("chat"):
        return "chat"
    if packet.HasField("pli") and packet.detail:
        return "pli+detail"
    if packet.HasField("pli"):
        return "pli"
    if packet.detail:
        return "detail"
    return "unknown"


def _tak_common_fields(packet: atak_pb2.TAKPacket, source_id: str) -> dict[str, Any]:
    contact_callsign = packet.contact.callsign.strip() if packet.HasField("contact") and packet.contact.callsign else source_id
    device_callsign = (
        packet.contact.device_callsign.strip()
        if packet.HasField("contact") and packet.contact.device_callsign
        else source_id
    )
    group_name = atak_pb2.Team.Name(packet.group.team) if packet.HasField("group") else "Cyan"
    group_role = atak_pb2.MemberRole.Name(packet.group.role) if packet.HasField("group") else "TeamMember"
    battery = int(packet.status.battery) if packet.HasField("status") else None
    role_display = {
        "TeamMember": "Team Member",
        "TeamLead": "TeamLead",
        "HQ": "HQ",
        "Sniper": "Sniper",
        "Medic": "Medic",
        "ForwardObserver": "ForwardObserver",
        "RTO": "RTO",
        "K9": "K9",
        "Unspecifed": "Unspecifed",
    }.get(group_role, group_role)
    return {
        "contact_callsign": contact_callsign,
        "device_callsign": device_callsign,
        "group_name": group_name,
        "group_role": role_display,
        "battery": battery,
    }


def _mesh_tak_canonical_for_message(
    packet: atak_pb2.TAKPacket,
    *,
    source_id: str,
    target_id: str | None,
    common: dict[str, Any],
    packet_id: Any,
) -> dict[str, Any]:
    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "meshtastic_tak"
    canonical["meta"]["source_subtype"] = classify_message_subtype(
        packet.chat.to_callsign or packet.chat.to or target_id,
        packet.chat.message,
    )
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["message_id"] = str(packet_id) if packet_id is not None else None
    canonical["identity"]["uid"] = common["device_callsign"] or source_id
    canonical["identity"]["callsign"] = common["contact_callsign"] or source_id
    canonical["identity"]["short_name"] = common["contact_callsign"] or source_id
    canonical["text"]["text"] = packet.chat.message
    canonical["sartrack"]["receiver"] = packet.chat.to_callsign or packet.chat.to or target_id
    apply_tak_metadata_to_canonical(
        canonical,
        contact_callsign=common["contact_callsign"],
        cot_group_name=common["group_name"],
        cot_group_role=common["group_role"],
        battery=common["battery"],
    )
    return canonical


__all__ = [
    "MeshtasticParseError",
    "canonical_to_mesh_event",
    "decode_mesh_packet",
    "decode_mesh_position_packet",
    "decode_mesh_tak_packet_payload",
    "decode_mesh_text_packet",
    "decode_mesh_text_payload",
    "parse_meshtastic_packet",
]
