from __future__ import annotations

"""CoT XML parser producing runtime position events plus canonical metadata."""

import xml.etree.ElementTree as ET

from core.canonical import empty_canonical_event
from core.model import PositionEvent, Source, build_raw_payload


class CoTParseError(ValueError):
    pass


OBJECT_COT_TYPES = {"b-m-p-s-p-loc", "b-m-p-w"}


def parse_cot_xml(xml_text: str) -> PositionEvent:
    canonical = parse_cot_canonical(xml_text)
    return canonical_to_cot_event(canonical, raw={"cot_xml": xml_text})


def decode_cot_xml(xml_text: str) -> PositionEvent:
    """Operator-friendly alias for CoT RX decoding."""
    return parse_cot_xml(xml_text)


def parse_cot_canonical(xml_text: str) -> dict[str, object]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CoTParseError(str(exc)) from exc

    if root.tag != "event":
        raise CoTParseError(f"unsupported root tag: {root.tag}")

    point = root.find("point")
    if point is None:
        raise CoTParseError("missing point element")

    uid = root.attrib.get("uid")
    if not uid:
        raise CoTParseError("missing uid")

    try:
        lat = float(point.attrib["lat"])
        lon = float(point.attrib["lon"])
    except (KeyError, ValueError) as exc:
        raise CoTParseError("invalid point coordinates") from exc

    detail = root.find("detail")
    remarks = None
    object_meta: dict[str, str] = {}
    if detail is not None:
        remarks_elem = detail.find("remarks")
        if remarks_elem is not None and remarks_elem.text:
            remarks = remarks_elem.text.strip() or None
        object_elem = detail.find("ham_router_object")
        if object_elem is not None:
            object_meta = {str(key): str(value) for key, value in object_elem.attrib.items()}

    cot_type = root.attrib.get("type", "")
    entity_kind = "object" if cot_type in OBJECT_COT_TYPES else "station"
    canonical = empty_canonical_event()
    canonical["meta"]["source_format"] = "cot_xml"
    canonical["meta"]["source_subtype"] = "object" if entity_kind == "object" else "position"
    canonical["meta"]["parser_version"] = 1
    canonical["meta"]["raw_message"] = xml_text
    canonical["identity"]["uid"] = uid
    canonical["identity"]["callsign"] = uid
    canonical["identity"]["short_name"] = uid
    canonical["identity"]["object_type"] = "unknown" if entity_kind == "object" else "person"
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
    canonical["sartrack"]["custom"] = object_meta or None
    return canonical


def canonical_to_cot_event(
    canonical: dict[str, object],
    *,
    raw: dict[str, object] | None = None,
) -> PositionEvent:
    identity = canonical["identity"]
    position = canonical["position"]
    text = canonical["text"]
    tak = canonical["tak"]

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
    symbol_table = None
    symbol_code = None

    custom = canonical.get("sartrack", {}).get("custom")
    if entity_kind == "object" and isinstance(custom, dict):
        object_name = str(custom.get("name") or "").strip() or None
        owner_id = str(custom.get("owner") or "").strip() or None
        tactical_name = str(custom.get("tactical_name") or "").strip() or None
        symbol_table = str(custom.get("symbol_table") or "").strip() or None
        symbol_code = str(custom.get("symbol_code") or "").strip() or None

    return PositionEvent(
        id=str(object_name or uid),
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


def _optional_float(value: object) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "CoTParseError",
    "canonical_to_cot_event",
    "decode_cot_xml",
    "parse_cot_canonical",
    "parse_cot_xml",
]
