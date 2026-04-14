from __future__ import annotations

from core.model import MessageEvent, PositionEvent


DEFAULT_SYMBOL_TABLE = "/"
DEFAULT_SYMBOL = ">"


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


def build_position_packet(
    event: PositionEvent,
    destination: str = "APRS",
    path: str | None = None,
) -> str:
    if event.lat is None or event.lon is None:
        raise ValueError("Cannot build APRS position packet without lat/lon")

    comment = (event.message or "")[:67]
    payload = (
        f"!{_format_lat(event.lat)}{DEFAULT_SYMBOL_TABLE}"
        f"{_format_lon(event.lon)}{DEFAULT_SYMBOL}{comment}"
    )
    header = _build_header(event.id, destination, path)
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
