from __future__ import annotations

"""SARTrack line parser producing runtime events plus optional canonical metadata."""

import logging
from typing import Iterable

from core.canonical import empty_canonical_event, iso_utc_now
from core.model import MessageEvent, PositionEvent, Source, build_raw_payload


log = logging.getLogger("sartrack.parser")


class SARTrackParseError(ValueError):
    pass


def parse_sartrack_event(
    line: str,
    *,
    source: Source = Source.SARTRACK,
    ingress_adapter: str | None = None,
    raw_context: dict[str, object] | None = None,
) -> PositionEvent | MessageEvent | None:
    """Parse a SARTrack text line into the runtime model."""
    raw = line.strip()
    if not raw:
        return None

    try:
        canonical = parse_sartrack_canonical(raw)
        event = canonical_to_sartrack_event(
            canonical,
            source=source,
            ingress_adapter=ingress_adapter,
            raw_context=raw_context,
        )
        log.debug(
            "SARTrack canonical -> %s source=%s subtype=%s target=%r",
            event.kind,
            event.id,
            canonical["meta"]["source_subtype"],
            canonical["sartrack"]["receiver"],
        )
        return event
    except SARTrackParseError as exc:
        log.warning("Unsupported SARTrack record: %s", exc)
        return None


def parse_line(line: str) -> PositionEvent | MessageEvent | None:
    return parse_sartrack_event(line)


def decode_sartrack_line(line: str) -> PositionEvent | MessageEvent | None:
    """Operator-friendly alias for SARTrack RX decoding."""
    return parse_sartrack_event(line)


def parse_sartrack_canonical(line: str) -> dict[str, object]:
    upper = line.upper()

    if "|" in line:
        parts = [part.strip() for part in line.split("|")]
        record_type = parts[0].upper()
        if record_type in {"POS", "POSITION"} and len(parts) >= 4:
            canonical = _build_position_canonical(
                id_value=parts[1],
                lat_value=parts[2],
                lon_value=parts[3],
                message="|".join(parts[4:]).strip() or None,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s lat=%s lon=%s",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["position"]["lat"],
                canonical["position"]["lon"],
            )
            return canonical
        if record_type in {"MSG", "MESSAGE"} and len(parts) >= 3:
            target = parts[2] if len(parts) >= 4 else None
            message_index = 3 if len(parts) >= 4 else 2
            canonical = _build_message_canonical(
                id_value=parts[1],
                message_value="|".join(parts[message_index:]).strip(),
                target=target,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s target=%r",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["sartrack"]["receiver"],
            )
            return canonical

    if "," in line:
        parts = [part.strip() for part in line.split(",")]
        record_type = parts[0].upper()
        if record_type in {"POS", "POSITION"} and len(parts) >= 4:
            canonical = _build_position_canonical(
                id_value=parts[1],
                lat_value=parts[2],
                lon_value=parts[3],
                message=",".join(parts[4:]).strip() or None,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s lat=%s lon=%s",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["position"]["lat"],
                canonical["position"]["lon"],
            )
            return canonical
        if record_type in {"MSG", "MESSAGE"} and len(parts) >= 3:
            target = parts[2] if len(parts) >= 4 else None
            message_index = 3 if len(parts) >= 4 else 2
            canonical = _build_message_canonical(
                id_value=parts[1],
                message_value=",".join(parts[message_index:]).strip(),
                target=target,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s target=%r",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["sartrack"]["receiver"],
            )
            return canonical

    if upper.startswith(("POS ", "POSITION ", "MSG ", "MESSAGE ")):
        tokens = line.split()
        record_type = tokens[0].upper()
        if record_type in {"POS", "POSITION"} and len(tokens) >= 4:
            canonical = _build_position_canonical(
                id_value=tokens[1],
                lat_value=tokens[2],
                lon_value=tokens[3],
                message=" ".join(tokens[4:]).strip() or None,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s lat=%s lon=%s",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["position"]["lat"],
                canonical["position"]["lon"],
            )
            return canonical
        if record_type in {"MSG", "MESSAGE"} and len(tokens) >= 3:
            canonical = _build_message_canonical(
                id_value=tokens[1],
                message_value=" ".join(tokens[2:]).strip(),
                target=None,
                raw_line=line,
            )
            log.debug(
                "SARTrack canonical event created format=%s subtype=%s callsign=%s target=%r",
                canonical["meta"]["source_format"],
                canonical["meta"]["source_subtype"],
                canonical["identity"]["callsign"],
                canonical["sartrack"]["receiver"],
            )
            return canonical

    kv = _parse_key_values(line)
    record_type = (kv.get("type") or kv.get("record") or "").upper()
    if record_type in {"POS", "POSITION"}:
        canonical = _build_position_canonical(
            id_value=kv.get("id") or kv.get("callsign") or kv.get("unit"),
            lat_value=kv.get("lat"),
            lon_value=kv.get("lon"),
            message=kv.get("msg") or kv.get("message"),
            raw_line=line,
        )
        log.debug(
            "SARTrack canonical event created format=%s subtype=%s callsign=%s lat=%s lon=%s",
            canonical["meta"]["source_format"],
            canonical["meta"]["source_subtype"],
            canonical["identity"]["callsign"],
            canonical["position"]["lat"],
            canonical["position"]["lon"],
        )
        return canonical
    if record_type in {"MSG", "MESSAGE"}:
        canonical = _build_message_canonical(
            id_value=kv.get("id") or kv.get("callsign") or kv.get("unit"),
            message_value=kv.get("msg") or kv.get("message") or "",
            target=kv.get("target") or kv.get("to"),
            raw_line=line,
        )
        log.debug(
            "SARTrack canonical event created format=%s subtype=%s callsign=%s target=%r",
            canonical["meta"]["source_format"],
            canonical["meta"]["source_subtype"],
            canonical["identity"]["callsign"],
            canonical["sartrack"]["receiver"],
        )
        return canonical

    raise SARTrackParseError(f"unknown record type in line: {line}")


def canonical_to_sartrack_event(
    canonical: dict[str, object],
    *,
    source: Source = Source.SARTRACK,
    ingress_adapter: str | None = None,
    raw_context: dict[str, object] | None = None,
) -> PositionEvent | MessageEvent:
    identity = canonical["identity"]
    position = canonical["position"]
    text = canonical["text"]
    source_id = identity["callsign"] or canonical["sartrack"]["sender"]
    if not source_id:
        raise SARTrackParseError("canonical SARTrack event missing source id")

    raw_payload = build_raw_payload(
        canonical=canonical,
        ingress_adapter=ingress_adapter,
        raw_context=raw_context,
    )

    if text["text"]:
        return MessageEvent(
            id=str(source_id),
            message=str(text["text"]),
            target=str(canonical["sartrack"]["receiver"]) if canonical["sartrack"]["receiver"] else None,
            source=source,
            raw=raw_payload,
        )

    if position["lat"] is None or position["lon"] is None:
        raise SARTrackParseError("canonical SARTrack event missing coordinates")

    return PositionEvent(
        id=str(source_id),
        lat=float(position["lat"]),
        lon=float(position["lon"]),
        message=str(text["comment"]) if text["comment"] else None,
        source=source,
        raw=raw_payload,
    )


def _parse_key_values(line: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for token in _tokenize_key_values(line):
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        data[key.strip().lower()] = value.strip()
    return data


def _tokenize_key_values(line: str) -> Iterable[str]:
    if ";" in line:
        return [part.strip() for part in line.split(";") if part.strip()]
    return [part.strip() for part in line.split(",") if part.strip()]


def _build_position_canonical(
    *,
    id_value: str | None,
    lat_value: str | None,
    lon_value: str | None,
    message: str | None,
    raw_line: str,
) -> dict[str, object]:
    if not id_value:
        raise SARTrackParseError(f"missing id in position record: {raw_line}")
    if lat_value is None or lon_value is None:
        raise SARTrackParseError(f"missing coordinates in position record: {raw_line}")

    try:
        lat = float(lat_value)
        lon = float(lon_value)
    except ValueError as exc:
        raise SARTrackParseError(f"invalid coordinates in position record: {raw_line}") from exc

    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "sartrack_custom"
    canonical["meta"]["source_subtype"] = "position"
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = raw_line
    canonical["meta"]["received_at_utc"] = iso_utc_now()
    canonical["identity"]["uid"] = id_value.strip()
    canonical["identity"]["callsign"] = id_value.strip()
    canonical["position"]["lat"] = lat
    canonical["position"]["lon"] = lon
    canonical["text"]["comment"] = message
    canonical["sartrack"]["record_type"] = "position"
    canonical["sartrack"]["sender"] = id_value.strip()
    canonical["sartrack"]["custom"] = {"line": raw_line}
    return canonical


def _build_message_canonical(
    *,
    id_value: str | None,
    message_value: str,
    target: str | None,
    raw_line: str,
) -> dict[str, object]:
    if not id_value:
        raise SARTrackParseError(f"missing id in message record: {raw_line}")
    if not message_value.strip():
        raise SARTrackParseError(f"empty message record: {raw_line}")

    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "sartrack_custom"
    canonical["meta"]["source_subtype"] = "message"
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = raw_line
    canonical["meta"]["received_at_utc"] = iso_utc_now()
    canonical["identity"]["uid"] = id_value.strip()
    canonical["identity"]["callsign"] = id_value.strip()
    canonical["text"]["text"] = message_value.strip()
    canonical["sartrack"]["record_type"] = "message"
    canonical["sartrack"]["sender"] = id_value.strip()
    canonical["sartrack"]["receiver"] = target.strip() if target else None
    canonical["sartrack"]["custom"] = {"line": raw_line}
    return canonical
