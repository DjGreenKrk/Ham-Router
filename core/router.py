from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from core.dedup import DedupCache
from core.model import MessageEvent, PositionEvent, Source
from core.state import StateStore


class Adapter(Protocol):
    source_name: Source

    async def send(self, event: PositionEvent | MessageEvent) -> None: ...


class EventRouter:
    def __init__(
        self,
        adapters: list[Adapter],
        dedup: DedupCache | None = None,
        state_store: StateStore | None = None,
    ) -> None:
        self.adapters = adapters
        self.dedup = dedup or DedupCache()
        self.log = logging.getLogger("router")
        self.state_store = state_store

    async def publish(self, event: PositionEvent | MessageEvent) -> None:
        event_key = event.dedup_key
        if self.dedup.seen(event_key):
            self.log.debug("Dropped duplicate %s event %s from %s", event.kind, event.id, event.source.value)
            if self.state_store:
                self.state_store.record_duplicate(event)
            return

        self.dedup.add(event_key)
        if self.state_store:
            self.state_store.record_event(event, stage="publish", outcome="accepted")

        if isinstance(event, PositionEvent):
            self.log.info(
                "Routing position id=%s source=%s lat=%s lon=%s msg=%r",
                event.id,
                event.source.value,
                event.lat,
                event.lon,
                event.message,
            )
        else:
            self.log.info(
                "Routing message id=%s source=%s target=%s msg=%r",
                event.id,
                event.source.value,
                event.target,
                event.message,
            )

        tasks: list[asyncio.Task[object]] = []
        for adapter in self.adapters:
            if adapter.source_name == event.source:
                continue
            tasks.append(asyncio.create_task(self._dispatch(adapter, event)))

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    self.log.exception("Adapter send failed", exc_info=result)

    async def _dispatch(self, adapter: Adapter, event: PositionEvent | MessageEvent) -> None:
        adapter_name = getattr(adapter, "source_name", None)
        adapter_label = adapter_name.value if hasattr(adapter_name, "value") else str(adapter_name)
        try:
            if isinstance(event, PositionEvent) and hasattr(adapter, "send_position"):
                await getattr(adapter, "send_position")(event)
            elif isinstance(event, MessageEvent) and hasattr(adapter, "send_message"):
                await getattr(adapter, "send_message")(event)
            else:
                await adapter.send(event)

            if self.state_store:
                self.state_store.record_event(
                    event,
                    stage="dispatch",
                    adapter=adapter_label,
                    outcome="sent",
                )
        except Exception as exc:
            if self.state_store:
                self.state_store.record_dispatch_failure(adapter_label, event, exc)
            raise
