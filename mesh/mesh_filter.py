from __future__ import annotations

import math
from dataclasses import dataclass, field

from core.model import MessageEvent, PositionEvent


@dataclass(slots=True)
class MeshFilterDecision:
    allowed: bool
    reason: str


@dataclass(slots=True)
class MeshFilter:
    min_position_interval_seconds: int = 180
    min_position_distance_meters: float = 75.0
    last_positions: dict[str, tuple[float, float, int]] = field(default_factory=dict)
    last_objects: dict[str, tuple[str | None, float | None, float | None]] = field(default_factory=dict)
    last_status: dict[str, str] = field(default_factory=dict)

    def allow_position(self, event: PositionEvent) -> MeshFilterDecision:
        uid = event.object_name or event.id
        if event.lat is None or event.lon is None:
            return MeshFilterDecision(False, "missing-coordinates")

        if event.is_object():
            previous = self.last_objects.get(uid)
            current = (event.tactical_name, event.lat, event.lon)
            if previous is None:
                self.last_objects[uid] = current
                return MeshFilterDecision(True, "new-object")
            if previous != current:
                self.last_objects[uid] = current
                return MeshFilterDecision(True, "object-changed")
            return MeshFilterDecision(False, "object-refresh")

        previous = self.last_positions.get(uid)
        if previous is None:
            self.last_positions[uid] = (event.lat, event.lon, event.timestamp)
            return MeshFilterDecision(True, "new-station")

        prev_lat, prev_lon, prev_ts = previous
        time_delta = event.timestamp - prev_ts
        distance = _haversine_meters(prev_lat, prev_lon, event.lat, event.lon)
        if time_delta >= self.min_position_interval_seconds:
            self.last_positions[uid] = (event.lat, event.lon, event.timestamp)
            return MeshFilterDecision(True, "time-threshold")
        if distance >= self.min_position_distance_meters:
            self.last_positions[uid] = (event.lat, event.lon, event.timestamp)
            return MeshFilterDecision(True, "distance-threshold")
        return MeshFilterDecision(False, "position-throttled")

    def allow_message(self, event: MessageEvent) -> MeshFilterDecision:
        return MeshFilterDecision(True, "message-pass")


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return radius * c
