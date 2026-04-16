from __future__ import annotations

"""APRS packet encoder for position, object and message TX."""

import time

from core.model import MessageEvent, PositionEvent


DEFAULT_SYMBOL_TABLE = "/"
DEFAULT_SYMBOL = ">"


def _coalesce_symbol_table(event: PositionEvent) -> str:
    return event.symbol_table or DEFAULT_SYMBOL_TABLE


def _coalesce_symbol_code(event: PositionEvent) -> str:
    return event.symbol_code or DEFAULT_SYMBOL


def _format_lat(lat: float) -> str:
    hemi = "N" if lat >= 0 else "S"
    lat = abs(lat)
    degrees = int(lat)
    minutes = (lat - degrees) * 60
    return f"{degrees:02d}{minutes:05.2f}{hemi}"


def _format_lon(lon: float) -> str:
    hemi = "E" if lon >= 0 else "W"
    lon = abs(lon)
    degrees = int(lon)
    minutes = (lon - degrees) * 60
    return f"{degrees:03d}{minutes:05.2f}{hemi}"


def _build_header(source: str, destination: str, path: str | None = None) -> str:
    header = f"{source}>{destination}"
    if path:
        cleaned = path.strip()
        if cleaned:
            header += f",{cleaned}"
    return header


def _format_object_timestamp(timestamp: int | float) -> str:
    utc = time.gmtime(timestamp)
    return time.strftime("%d%H%Mz", utc)


def build_position_packet(
    event: PositionEvent,
    destination: str = "APRS",
    path: str | None = None,
) -> str:
    if event.lat is None or event.lon is None:
        raise ValueError("Cannot build APRS position packet without lat/lon")

    comment = (event.message or "")[:67]
    payload = (
        f"!{_format_lat(event.lat)}{_coalesce_symbol_table(event)}"
        f"{_format_lon(event.lon)}{_coalesce_symbol_code(event)}{comment}"
    )
    header = _build_header(event.id, destination, path)
    return f"{header}:{payload}"


def build_object_packet(
    event: PositionEvent,
    *,
    source: str,
    destination: str = "APRS",
    path: str | None = None,
) -> str:
    if event.lat is None or event.lon is None:
        raise ValueError("Cannot build APRS object packet without lat/lon")

    object_name = (event.object_name or event.id or "").strip()[:9].ljust(9)
    comment = event.message or ""
    if event.tactical_name:
        comment = f"{comment}[:{event.tactical_name}" if comment else f"[:{event.tactical_name}"
    comment = comment[:67]

    payload = (
        f";{object_name}*{_format_object_timestamp(event.timestamp)}"
        f"{_format_lat(event.lat)}{_coalesce_symbol_table(event)}"
        f"{_format_lon(event.lon)}{_coalesce_symbol_code(event)}{comment}"
    )
    header = _build_header(source, destination, path)
    return f"{header}:{payload}"


def build_message_packet(
    event: MessageEvent,
    destination: str = "APRS",
    path: str | None = None,
) -> str:
    if not event.target:
        raise ValueError("Cannot build APRS message packet without target")
    if not event.message:
        raise ValueError("Cannot build APRS message packet without message text")

    target = event.target.strip().upper()[:9].ljust(9)
    text = event.message[:67]
    payload = f":{target}:{text}"
    if event.message_id:
        payload += f"{{{event.message_id[:5]}"
    header = _build_header(event.id, destination, path)
    return f"{header}:{payload}"

__all__ = [
    "build_message_packet",
    "build_object_packet",
    "build_position_packet",
]
