from __future__ import annotations

"""CoT XML parser producing runtime position/message events plus canonical metadata."""

import logging
import xml.etree.ElementTree as ET

from core.canonical import empty_canonical_event
from core.model import MessageEvent, PositionEvent, Source, build_raw_payload
from cot.symbol_mapper import categorize_cot_type, map_cot_type_to_aprs_symbol
from cot.tak_mapper import apply_tak_metadata_to_canonical, classify_message_subtype, merge_tak_common_into_position_event


class CoTParseError(ValueError):
    pass


OBJECT_COT_TYPES = {"b-m-p-s-p-loc", "b-m-p-w"}
_log = logging.getLogger("cot.parser")


def parse_cot_xml(xml_text: str) -> PositionEvent | MessageEvent:
    canonical = parse_cot_canonical(xml_text)
    event = canonical_to_cot_event(canonical, raw={"cot_xml": xml_text})
    if isinstance(event, PositionEvent):
        _log.debug(
            "CoT xml -> position id=%s entity=%s lat=%s lon=%s symbol=%s%s",
            event.id,
            event.entity_kind,
            event.lat,
            event.lon,
            event.symbol_table or "",
            event.symbol_code or "",
        )
    else:
        _log.debug(
            "CoT xml -> message source=%s target=%s message_id=%r text=%r",
            event.id,
            event.target,
            event.message_id,
            event.message,
        )
    return event


def decode_cot_xml(xml_text: str) -> PositionEvent | MessageEvent:
    """Operator-friendly alias for CoT RX decoding."""
    return parse_cot_xml(xml_text)


def parse_cot_canonical(xml_text: str) -> dict[str, object]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CoTParseError(str(exc)) from exc

    if root.tag != "event":
        raise CoTParseError(f"unsupported root tag: {root.tag}")

    uid = root.attrib.get("uid")
    if not uid:
        raise CoTParseError("missing uid")

    detail = root.find("detail")
    remarks = None
    remarks_source = None
    remarks_source_id = None
    remarks_target = None
    object_meta: dict[str, str] = {}
    aprs_meta: dict[str, str] = {}
    chat_meta: dict[str, str] = {}
    marti_dest: str | None = None
    contact_callsign: str | None = None
    droid_callsign: str | None = None
    group_name: str | None = None
    group_role: str | None = None
    battery_pct: int | None = None
    if detail is not None:
        remarks_elem = detail.find("remarks")
        if remarks_elem is not None:
            if remarks_elem.text:
                remarks = remarks_elem.text.strip() or None
            remarks_source = remarks_elem.attrib.get("source")
            remarks_source_id = remarks_elem.attrib.get("sourceID")
            remarks_target = remarks_elem.attrib.get("to")
        contact_elem = detail.find("contact")
        if contact_elem is not None and contact_elem.attrib.get("callsign"):
            contact_callsign = str(contact_elem.attrib.get("callsign")).strip() or None
        droid_elem = detail.find("uid")
        if droid_elem is not None and droid_elem.attrib.get("Droid"):
            droid_callsign = str(droid_elem.attrib.get("Droid")).strip() or None
        group_elem = detail.find("__group")
        if group_elem is not None:
            group_name = str(group_elem.attrib.get("name") or "").strip() or None
            group_role = str(group_elem.attrib.get("role") or "").strip() or None
        status_elem = detail.find("status")
        if status_elem is not None and status_elem.attrib.get("battery") not in (None, ""):
            try:
                battery_pct = int(float(status_elem.attrib.get("battery")))
            except (TypeError, ValueError):
                battery_pct = None
        object_elem = detail.find("ham_router_object")
        if object_elem is not None:
            object_meta = {str(key): str(value) for key, value in object_elem.attrib.items()}
        aprs_elem = detail.find("ham_router_aprs")
        if aprs_elem is not None:
            aprs_meta = {str(key): str(value) for key, value in aprs_elem.attrib.items()}
        chat_elem = detail.find("__chat")
        if chat_elem is not None:
            chat_meta = {str(key): str(value) for key, value in chat_elem.attrib.items()}
        marti_dest_elem = detail.find("marti/dest")
        if marti_dest_elem is not None and marti_dest_elem.attrib.get("callsign"):
            marti_dest = str(marti_dest_elem.attrib.get("callsign"))

    cot_type = root.attrib.get("type", "")
    if _is_chat_event(cot_type, chat_meta):
        preferred_sender = (
            _clean_callsign_like(chat_meta.get("senderCallsign"))
            or _clean_callsign_like(contact_callsign)
            or _clean_callsign_like(droid_callsign)
            or _clean_callsign_like(remarks_source_id)
            or _clean_callsign_like(remarks_source)
            or uid
        )
        preferred_target = (
            _clean_callsign_like(remarks_target)
            or _clean_callsign_like(marti_dest)
            or _clean_callsign_like(chat_meta.get("chatroom"))
        )
        preferred_message_id = (
            str(chat_meta.get("messageId") or "").strip()
            or str(chat_meta.get("id") or "").strip()
            or None
        )
        _log.debug(
            "Parsed CoT chat uid=%s cot_type=%s sender=%s target=%s chatroom=%s message_id=%r",
            uid,
            cot_type,
            preferred_sender,
            preferred_target,
            chat_meta.get("chatroom"),
            preferred_message_id,
        )
        canonical = empty_canonical_event()
        canonical["meta"]["source_format"] = "cot_xml"
        canonical["meta"]["source_subtype"] = "message"
        canonical["meta"]["parser_version"] = 1
        canonical["meta"]["raw_message"] = xml_text
        canonical["identity"]["uid"] = uid
        canonical["identity"]["callsign"] = preferred_sender
        canonical["identity"]["short_name"] = canonical["identity"]["callsign"]
        canonical["text"]["message"] = remarks
        canonical["text"]["comment"] = remarks
        canonical["tak"]["cot_version"] = root.attrib.get("version")
        canonical["tak"]["cot_type"] = cot_type or None
        canonical["tak"]["how"] = root.attrib.get("how")
        canonical["tak"]["start_utc"] = root.attrib.get("start")
        canonical["tak"]["stale_utc"] = root.attrib.get("stale")
        canonical["tak"]["chat"] = {
            "chatroom": chat_meta.get("chatroom"),
            "message_id": preferred_message_id,
            "sender_callsign": chat_meta.get("senderCallsign"),
            "target": preferred_target,
        }
        return apply_tak_metadata_to_canonical(
            canonical,
            contact_callsign=contact_callsign or droid_callsign,
            cot_group_name=group_name,
            cot_group_role=group_role,
            battery=battery_pct,
        )

    point = root.find("point")
    if point is None:
        raise CoTParseError("missing point element")

    try:
        lat = float(point.attrib["lat"])
        lon = float(point.attrib["lon"])
    except (KeyError, ValueError) as exc:
        raise CoTParseError("invalid point coordinates") from exc

    entity_kind = "object" if cot_type in OBJECT_COT_TYPES else "station"
    aprs_symbol = map_cot_type_to_aprs_symbol(cot_type)
    _log.debug(
        "Parsed CoT position uid=%s cot_type=%s entity=%s lat=%s lon=%s mapped_symbol=%s%s remarks=%r",
        uid,
        cot_type,
        entity_kind,
        lat,
        lon,
        aprs_meta.get("symbol_table") or aprs_symbol.symbol_table or "",
        aprs_meta.get("symbol_code") or aprs_symbol.symbol_code or "",
        remarks,
    )
    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "cot_xml"
    canonical["meta"]["source_subtype"] = "object" if entity_kind == "object" else "position"
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = xml_text
    canonical["identity"]["uid"] = uid
    canonical["identity"]["callsign"] = (
        _clean_callsign_like(contact_callsign)
        or _clean_callsign_like(droid_callsign)
        or uid
    )
    canonical["identity"]["short_name"] = (
        _clean_callsign_like(contact_callsign)
        or _clean_callsign_like(droid_callsign)
        or uid
    )
    canonical["identity"]["object_type"] = categorize_cot_type(cot_type)
    canonical["position"]["lat"] = lat
    canonical["position"]["lon"] = lon
    canonical["position"]["alt_m"] = _optional_float(point.attrib.get("hae"))
    canonical["position"]["ce_m"] = _optional_float(point.attrib.get("ce"))
    canonical["position"]["le_m"] = _optional_float(point.attrib.get("le"))
    canonical["position"]["timestamp_utc"] = root.attrib.get("time")
    canonical["text"]["remarks"] = remarks
    canonical["text"]["comment"] = remarks
    canonical["tak"]["cot_version"] = root.attrib.get("version")
    canonical["tak"]["cot_type"] = cot_type or None
    canonical["tak"]["how"] = root.attrib.get("how")
    canonical["tak"]["start_utc"] = root.attrib.get("start")
    canonical["tak"]["stale_utc"] = root.attrib.get("stale")
    canonical["comms"]["symbol_table"] = aprs_meta.get("symbol_table") or aprs_symbol.symbol_table
    canonical["comms"]["symbol_code"] = aprs_meta.get("symbol_code") or aprs_symbol.symbol_code
    canonical["sartrack"]["custom"] = object_meta or None
    return apply_tak_metadata_to_canonical(
        canonical,
        contact_callsign=contact_callsign or droid_callsign,
        cot_group_name=group_name,
        cot_group_role=group_role,
        battery=battery_pct,
    )


def canonical_to_cot_event(
    canonical: dict[str, object],
    *,
    raw: dict[str, object] | None = None,
) -> PositionEvent | MessageEvent:
    identity = canonical["identity"]
    text = canonical["text"]
    tak = canonical["tak"]
    meta = canonical["meta"]

    if meta.get("source_subtype") == "message":
        source_id = str(identity["callsign"] or identity["uid"] or "")
        if not source_id:
            raise CoTParseError("canonical CoT message missing source id")
        chat = tak.get("chat") if isinstance(tak.get("chat"), dict) else {}
        target = None
        message_id = None
        if isinstance(chat, dict):
            target = str(chat.get("target") or "").strip() or None
            message_id = str(chat.get("message_id") or "").strip() or None
        message = str(text.get("message") or text.get("comment") or text.get("remarks") or "")
        event = MessageEvent(
            id=source_id,
            message=message,
            target=target,
            message_id=message_id,
            source=Source.COT,
            raw=build_raw_payload(canonical=canonical, raw_context=raw),
        )
        canonical["meta"]["source_subtype"] = classify_message_subtype(event.target, event.message)
        _log.debug(
            "CoT canonical -> message source=%s target=%s message_id=%r",
            event.id,
            event.target,
            event.message_id,
        )
        return event

    position = canonical["position"]

    uid = identity["uid"]
    if not uid:
        raise CoTParseError("canonical CoT event missing uid")
    if position["lat"] is None or position["lon"] is None:
        raise CoTParseError("canonical CoT event missing coordinates")

    cot_type = str(tak["cot_type"] or "")
    entity_kind = "object" if cot_type in OBJECT_COT_TYPES else "station"
    position_type = "object" if entity_kind == "object" else "position"
    remarks = str(text["remarks"]) if text["remarks"] else None
    object_name = None
    owner_id = None
    message = remarks
    tactical_name = None
    symbol_mapping = map_cot_type_to_aprs_symbol(cot_type)
    symbol_table = canonical.get("comms", {}).get("symbol_table") or symbol_mapping.symbol_table
    symbol_code = canonical.get("comms", {}).get("symbol_code") or symbol_mapping.symbol_code

    custom = canonical.get("sartrack", {}).get("custom")
    if entity_kind == "object" and isinstance(custom, dict):
        object_name = str(custom.get("name") or "").strip() or None
        owner_id = str(custom.get("owner") or "").strip() or None
        tactical_name = str(custom.get("tactical_name") or "").strip() or None
        symbol_table = str(custom.get("symbol_table") or symbol_table or "").strip() or None
        symbol_code = str(custom.get("symbol_code") or symbol_code or "").strip() or None

    display_id = str(object_name or identity.get("callsign") or uid)
    event = PositionEvent(
        id=display_id,
        entity_kind=entity_kind,
        type=position_type,
        lat=float(position["lat"]),
        lon=float(position["lon"]),
        alt=_optional_float(position.get("alt_m")),
        message=message,
        tactical_name=tactical_name,
        object_name=object_name,
        owner_id=owner_id,
        symbol_table=symbol_table,
        symbol_code=symbol_code,
        source=Source.COT,
        raw=build_raw_payload(canonical=canonical, raw_context=raw),
    )
    event = merge_tak_common_into_position_event(
        event,
        contact_callsign=str(tak.get("contact_callsign") or "").strip() or None,
        device_callsign=str(identity.get("callsign") or "").strip() or None,
    )
    _log.debug(
        "CoT canonical -> position id=%s entity=%s object=%s owner=%s tactical=%r",
        event.id,
        event.entity_kind,
        event.object_name,
        event.owner_id,
        event.tactical_name,
    )
    return event


def _optional_float(value: object) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_callsign_like(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text


def _is_chat_event(cot_type: str, chat_meta: dict[str, str]) -> bool:
    return bool(chat_meta) or cot_type.startswith("b-t-f")


__all__ = [
    "CoTParseError",
    "canonical_to_cot_event",
    "decode_cot_xml",
    "parse_cot_canonical",
    "parse_cot_xml",
]
