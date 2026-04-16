from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def empty_canonical_event() -> dict[str, Any]:
    """Return the normalization schema used between protocol parsers and model events.

    This dict is not the router runtime language. The router and adapters should exchange
    `PositionEvent` / `MessageEvent` from `core.model`, while protocol-specific parsers and
    encoders may use this schema as a temporary normalization envelope.
    """
    return {
        "meta": {
            "source_format": None,
            "source_subtype": None,
            "parser_version": None,
            "raw_message": None,
            "raw_bytes_b64": None,
            "received_at_utc": None,
            "message_id": None,
            "correlation_id": None,
            "gateway_id": None,
        },
        "identity": {
            "uid": None,
            "callsign": None,
            "short_name": None,
            "long_name": None,
            "node_id": None,
            "device_id": None,
            "hw_model": None,
            "object_type": None,
            "affiliation": "unknown",
            "role": None,
        },
        "position": {
            "lat": None,
            "lon": None,
            "alt_m": None,
            "alt_source": None,
            "ce_m": None,
            "le_m": None,
            "precision_bits": None,
            "fix_quality": None,
            "sats_in_view": None,
            "timestamp_utc": None,
            "location_source": None,
        },
        "motion": {
            "speed_mps": None,
            "speed_kph": None,
            "course_deg": None,
            "track_deg": None,
        },
        "comms": {
            "channel_index": None,
            "channel_name": None,
            "portnum": None,
            "hop_limit": None,
            "hop_start": None,
            "want_ack": None,
            "want_response": None,
            "priority": None,
            "rx_time_utc": None,
            "rx_rssi_dbm": None,
            "rx_snr_db": None,
            "path": [],
            "destination": None,
            "symbol_table": None,
            "symbol_code": None,
        },
        "telemetry": {
            "battery_pct": None,
            "voltage_v": None,
            "current_a": None,
            "power_w": None,
            "channel_utilization_pct": None,
            "air_util_tx_pct": None,
            "uptime_s": None,
            "temperature_c": None,
            "humidity_pct": None,
            "pressure_hpa": None,
            "gas_resistance_mohm": None,
            "rainfall_1h": None,
            "rainfall_24h": None,
            "wind_dir_deg": None,
            "wind_speed": None,
            "wind_gust": None,
            "analog_channels": [],
            "digital_bits": None,
        },
        "text": {
            "text": None,
            "comment": None,
            "remarks": None,
            "status_text": None,
        },
        "tasking": {
            "task_id": None,
            "task_name": None,
            "assignment": None,
            "task_status": None,
            "priority": None,
        },
        "tak": {
            "cot_version": None,
            "cot_type": None,
            "how": None,
            "access": None,
            "qos": None,
            "opex": None,
            "stale_utc": None,
            "start_utc": None,
            "detail_xml": None,
            "contact_callsign": None,
            "contact_endpoint": None,
            "tak_device": None,
            "tak_platform": None,
            "tak_version": None,
            "tak_group_name": None,
            "tak_group_role": None,
        },
        "sartrack": {
            "record_type": None,
            "local_object_id": None,
            "team_id": None,
            "team_name": None,
            "sender": None,
            "receiver": None,
            "custom": None,
        },
    }


def iso_utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def to_iso_utc(value: Any) -> str | None:
    if value in (None, 0, "0"):
        return None
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(timestamp, UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
