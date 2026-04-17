from __future__ import annotations

"""Small TAK/CoT mapping helpers local to the CoT family.

These helpers are intentionally not a second runtime model. They only provide
reusable field bundles for transports such as XML CoT and MeshTAK protobuf.
"""

from dataclasses import dataclass
from typing import Any

from core.model import MessageEvent, PositionEvent


@dataclass(slots=True)
class TAKCommonFields:
    contact_callsign: str
    device_callsign: str
    cot_group_name: str
    cot_group_role: str
    mesh_team: str
    mesh_role: str
    battery: int | None


def position_event_to_tak_common(event: PositionEvent) -> TAKCommonFields:
    return TAKCommonFields(
        contact_callsign=_position_contact_callsign(event),
        device_callsign=_position_device_callsign(event),
        cot_group_name=_cot_group_name(event),
        cot_group_role=_cot_group_role(event),
        mesh_team=_mesh_team_name(event),
        mesh_role=_mesh_role_name(event),
        battery=_battery_pct(event),
    )


def message_event_to_tak_common(event: MessageEvent) -> TAKCommonFields:
    return TAKCommonFields(
        contact_callsign=(event.id or "UNKNOWN").strip() or "UNKNOWN",
        device_callsign=(event.id or "UNKNOWN").strip() or "UNKNOWN",
        cot_group_name=_cot_group_name(event),
        cot_group_role=_cot_group_role(event),
        mesh_team=_mesh_team_name(event),
        mesh_role=_mesh_role_name(event),
        battery=_battery_pct(event),
    )


def message_event_chat_route(event: MessageEvent) -> tuple[str, str]:
    target = (event.target or "").strip()
    subtype = message_event_subtype(event)

    if subtype == "bulletin":
        bulletin_room = target or "BULLETIN"
        return bulletin_room, bulletin_room

    if subtype == "group_message":
        source_chat = (event.id or "").strip() or "UNKNOWN"
        return source_chat, source_chat

    if not target:
        source_chat = (event.id or "").strip() or "UNKNOWN"
        return source_chat, source_chat

    return target, target


def message_event_subtype(event: MessageEvent) -> str:
    raw = event.raw if isinstance(event.raw, dict) else {}
    canonical = raw.get("canonical")
    if isinstance(canonical, dict):
        meta = canonical.get("meta")
        if isinstance(meta, dict):
            subtype = str(meta.get("source_subtype") or "").strip()
            if subtype:
                return subtype

    return classify_message_subtype(event.target, event.message)


def classify_message_subtype(target: str | None, message: str | None) -> str:
    target_upper = (target or "").strip().upper()
    message_upper = (message or "").strip().upper()
    message_text = (message or "").strip()

    if target_upper.startswith("BLN"):
        return "bulletin"
    if target_upper.startswith("TEAM") or target_upper in {"GRUPA", "GROUP", "ALL", "ALL CHAT ROOMS"}:
        return "group_message"
    if message_upper.startswith("PING"):
        return "ping"
    if message_text.startswith("?"):
        return "query"
    return "private_message"


def merge_tak_common_into_position_event(
    event: PositionEvent,
    *,
    contact_callsign: str | None,
    device_callsign: str | None,
) -> PositionEvent:
    updated_id = event.id
    updated_tactical = event.tactical_name
    updated_owner = event.owner_id

    if event.is_object():
        if contact_callsign and not updated_tactical:
            updated_tactical = contact_callsign
        if device_callsign and not updated_owner:
            updated_owner = device_callsign
    else:
        if contact_callsign:
            updated_id = contact_callsign
            if contact_callsign != event.id:
                updated_tactical = updated_tactical or contact_callsign

    return PositionEvent(
        id=updated_id,
        timestamp=event.timestamp,
        source=event.source,
        ttl=event.ttl,
        raw=event.raw,
        entity_kind=event.entity_kind,
        type=event.type,
        lat=event.lat,
        lon=event.lon,
        alt=event.alt,
        speed=event.speed,
        heading=event.heading,
        tactical_name=updated_tactical,
        message=event.message,
        symbol_table=event.symbol_table,
        symbol_code=event.symbol_code,
        object_name=event.object_name,
        owner_id=updated_owner,
    )


def apply_tak_metadata_to_canonical(
    canonical: dict[str, Any],
    *,
    contact_callsign: str | None = None,
    cot_group_name: str | None = None,
    cot_group_role: str | None = None,
    battery: int | None = None,
) -> dict[str, Any]:
    if contact_callsign:
        canonical["tak"]["contact_callsign"] = contact_callsign
    if cot_group_name:
        canonical["tak"]["tak_group_name"] = cot_group_name
    if cot_group_role:
        canonical["tak"]["tak_group_role"] = cot_group_role
    if battery is not None:
        canonical["telemetry"]["battery_pct"] = battery
    return canonical


def _position_contact_callsign(event: PositionEvent) -> str:
    if event.is_object():
        return event.tactical_name or event.object_name or event.id
    return event.tactical_name or event.id


def _position_device_callsign(event: PositionEvent) -> str:
    if event.is_object():
        return event.owner_id or event.id
    return event.id


def _cot_group_name(event: PositionEvent | MessageEvent) -> str:
    canonical = _raw_canonical(event)
    tak = canonical.get("tak") if isinstance(canonical, dict) else None
    if isinstance(tak, dict):
        value = str(tak.get("tak_group_name") or "").strip()
        if value:
            return value
    return "Ham Router"


def _cot_group_role(event: PositionEvent | MessageEvent) -> str:
    canonical = _raw_canonical(event)
    tak = canonical.get("tak") if isinstance(canonical, dict) else None
    if isinstance(tak, dict):
        value = str(tak.get("tak_group_role") or "").strip()
        if value:
            return value
    if isinstance(event, PositionEvent) and event.is_object():
        return "Waypoint"
    return "Team Member"


def _mesh_team_name(event: PositionEvent | MessageEvent) -> str:
    canonical = _raw_canonical(event)
    tak = canonical.get("tak") if isinstance(canonical, dict) else None
    candidate = None
    if isinstance(tak, dict):
        candidate = str(tak.get("tak_group_name") or "").strip()
    if candidate in {
        "White",
        "Yellow",
        "Orange",
        "Magenta",
        "Red",
        "Maroon",
        "Purple",
        "Dark_Blue",
        "Blue",
        "Cyan",
        "Teal",
        "Green",
        "Dark_Green",
        "Brown",
    }:
        return candidate
    return "Cyan"


def _mesh_role_name(event: PositionEvent | MessageEvent) -> str:
    canonical = _raw_canonical(event)
    tak = canonical.get("tak") if isinstance(canonical, dict) else None
    candidate = None
    if isinstance(tak, dict):
        candidate = str(tak.get("tak_group_role") or "").strip()
    role_map = {
        "Team Member": "TeamMember",
        "Waypoint": "Unspecifed",
        "Unknown Team Member": "TeamMember",
        "TeamMember": "TeamMember",
        "TeamLead": "TeamLead",
        "HQ": "HQ",
        "Sniper": "Sniper",
        "Medic": "Medic",
        "ForwardObserver": "ForwardObserver",
        "RTO": "RTO",
        "K9": "K9",
        "Unspecifed": "Unspecifed",
    }
    if candidate and candidate in role_map:
        return role_map[candidate]
    if isinstance(event, PositionEvent) and event.is_object():
        return "Unspecifed"
    return "TeamMember"


def _battery_pct(event: PositionEvent | MessageEvent) -> int | None:
    canonical = _raw_canonical(event)
    telemetry = canonical.get("telemetry") if isinstance(canonical, dict) else None
    if isinstance(telemetry, dict):
        value = telemetry.get("battery_pct")
        try:
            if value is None:
                return None
            return max(0, min(100, int(round(float(value)))))
        except (TypeError, ValueError):
            return None
    return None


def _raw_canonical(event: PositionEvent | MessageEvent) -> dict[str, Any]:
    raw = event.raw if isinstance(event.raw, dict) else {}
    canonical = raw.get("canonical")
    return canonical if isinstance(canonical, dict) else {}


__all__ = [
    "TAKCommonFields",
    "apply_tak_metadata_to_canonical",
    "classify_message_subtype",
    "merge_tak_common_into_position_event",
    "message_event_chat_route",
    "message_event_subtype",
    "message_event_to_tak_common",
    "position_event_to_tak_common",
]
