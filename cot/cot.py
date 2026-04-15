from __future__ import annotations

import logging
from dataclasses import dataclass

from core.model import MessageEvent, PositionEvent, Source
from core.state import StateStore
from cot.cot_encoder import encode_event_to_cot_xml, position_event_to_canonical


@dataclass(slots=True)
class CoTConfig:
    enabled: bool = True


class CoTAdapter:
    source_name = Source.COT

    def __init__(self, config: CoTConfig | None = None) -> None:
        self.config = config or CoTConfig()
        self.log = logging.getLogger("cot")
        self.state_store: StateStore | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("cot", "offline", "not connected")

    async def connect(self) -> None:
        if not self.config.enabled:
            self.log.info("CoT adapter disabled")
            if self.state_store:
                self.state_store.update_status("cot", "disabled", "adapter disabled")
            return
        self.log.info("CoT adapter stub ready")
        if self.state_store:
            self.state_store.update_status("cot", "online", "stub ready")

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled:
            self.log.debug("CoT send skipped: adapter disabled")
            return
        if not isinstance(event, PositionEvent):
            self.log.debug("CoT send skipped: unsupported event type %s", type(event).__name__)
            return
        if not event.is_position():
            self.log.debug("CoT send skipped: no position")
            return
        xml = build_cot_event(event)
        self.log.info("CoT stub send: %s", xml)

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if self.state_store:
            state = "disabled" if not self.config.enabled else "online"
            detail = "runtime config updated" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        if self.state_store:
            state = "disabled" if not self.config.enabled else "online"
            detail = "manual reconnect requested" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        self.log.info("CoT reconnect requested (stub)")


def build_cot_event(event: PositionEvent) -> str:
    canonical = position_event_to_canonical(event)
    logging.getLogger("cot").debug(
        "CoT canonical -> xml source=%s lat=%s lon=%s type=%s",
        canonical["identity"]["uid"],
        canonical["position"]["lat"],
        canonical["position"]["lon"],
        canonical["tak"]["cot_type"] or "a-f-G-U-C",
    )
    return encode_event_to_cot_xml(event)
