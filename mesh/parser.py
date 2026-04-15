from __future__ import annotations

import base64
import logging
from typing import Any

from core.canonical import empty_canonical_event, iso_utc_now, to_iso_utc
from core.model import MessageEvent, PositionEvent, Source


log = logging.getLogger("mesh.parser")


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

    canonical["meta"]["source_format"] = "meshtastic_protobuf"
    canonical["meta"]["source_subtype"] = decoded.get("portnum")
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = repr(packet)
    canonical["meta"]["received_at_utc"] = iso_utc_now()
    canonical["meta"]["message_id"] = _safe_str(packet.get("id"))
    canonical["meta"]["raw_bytes_b64"] = _extract_payload_b64(decoded)

    canonical["identity"]["uid"] = _safe_str(packet.get("id")) or packet.get("fromId")
    canonical["identity"]["device_id"] = packet.get("fromId")
    canonical["identity"]["node_id"] = packet.get("fromId")

    canonical["comms"]["channel_index"] = packet.get("channel")
    canonical["comms"]["portnum"] = decoded.get("portnum")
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


def canonical_to_event(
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
            raw=raw or canonical,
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
            raw=raw or canonical,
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

    environment_metrics = telemetry.get("environmentMetrics")
    if isinstance(environment_metrics, dict):
        dest["temperature_c"] = environment_metrics.get("temperature")
        dest["humidity_pct"] = environment_metrics.get("relativeHumidity")
        dest["pressure_hpa"] = environment_metrics.get("barometricPressure")
        dest["gas_resistance_mohm"] = environment_metrics.get("gasResistance")

    power_metrics = telemetry.get("powerMetrics")
    if isinstance(power_metrics, dict):
        dest["voltage_v"] = power_metrics.get("voltage") or dest["voltage_v"]
        dest["current_a"] = power_metrics.get("current")
        dest["power_w"] = power_metrics.get("power")

    local_stats = telemetry.get("localStats")
    if isinstance(local_stats, dict):
        dest["uptime_s"] = local_stats.get("uptimeSeconds") or dest["uptime_s"]
        dest["channel_utilization_pct"] = (
            local_stats.get("channelUtilization") or dest["channel_utilization_pct"]
        )
        dest["air_util_tx_pct"] = local_stats.get("airUtilTx") or dest["air_util_tx_pct"]


def _apply_simulator_fields(canonical: dict[str, Any], simulator: Any) -> None:
    if not isinstance(simulator, dict):
        return

    portnum = simulator.get("portnum")
    if portnum and not canonical["meta"]["source_subtype"]:
        canonical["meta"]["source_subtype"] = portnum
    if portnum and not canonical["comms"]["portnum"]:
        canonical["comms"]["portnum"] = portnum

    data_b64 = simulator.get("data")
    if data_b64 and not canonical["meta"]["raw_bytes_b64"]:
        canonical["meta"]["raw_bytes_b64"] = data_b64


def _apply_tak_fields(canonical: dict[str, Any], decoded: dict[str, Any]) -> None:
    portnum = decoded.get("portnum")
    if portnum != "TAK_APP":
        return

    canonical["tak"]["detail_xml"] = canonical["meta"]["raw_bytes_b64"]
    if canonical["identity"]["object_type"] is None:
        canonical["identity"]["object_type"] = "person"


def _extract_payload_b64(decoded: dict[str, Any]) -> str | None:
    payload = decoded.get("payload")
    if isinstance(payload, bytes):
        return base64.b64encode(payload).decode("ascii")

    data = decoded.get("data")
    if isinstance(data, dict):
        payload = data.get("payload")
        if isinstance(payload, bytes):
            return base64.b64encode(payload).decode("ascii")

    simulator = decoded.get("simulator")
    if isinstance(simulator, dict):
        data_b64 = simulator.get("data")
        if isinstance(data_b64, str) and data_b64:
            return data_b64

    return None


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
