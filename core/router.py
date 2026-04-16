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
            self.log.debug("DROP | duplicate | kind=%s id=%s source=%s", event.kind, event.id, event.source.value)
            if self.state_store:
                self.state_store.record_duplicate(event)
            return

        self.dedup.add(event_key)
        if self.state_store:
            self.state_store.record_event(
                event,
                stage="publish",
                adapter=self._ingress_label(event),
                outcome="accepted",
            )

        if isinstance(event, PositionEvent):
            self.log.info(
                "ROUTE | publish | kind=position id=%s source=%s lat=%s lon=%s msg=%r",
                event.id,
                event.source.value,
                event.lat,
                event.lon,
                event.message,
            )
        else:
            self.log.info(
                "ROUTE | publish | kind=message id=%s source=%s target=%s msg=%r",
                event.id,
                event.source.value,
                event.target,
                event.message,
            )

        tasks: list[asyncio.Task[object]] = []
        for adapter in self.adapters:
            if adapter.source_name == event.source:
                self.log.debug(
                    "ROUTE | skip-source-match | adapter=%s event_source=%s kind=%s id=%s",
                    self._adapter_label(adapter),
                    event.source.value,
                    event.kind,
                    event.id,
                )
                continue
            if not self._is_adapter_enabled(adapter):
                adapter_label = self._adapter_label(adapter)
                self.log.debug("ROUTE | skip-disabled | adapter=%s kind=%s id=%s", adapter_label, event.kind, event.id)
                continue
            tasks.append(asyncio.create_task(self._dispatch(adapter, event)))

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    self.log.exception("ROUTE | dispatch-error", exc_info=result)

    async def _dispatch(self, adapter: Adapter, event: PositionEvent | MessageEvent) -> None:
        adapter_label = self._adapter_label(adapter)
        try:
            self.log.debug(
                "ROUTE | dispatch-start | adapter=%s kind=%s id=%s source=%s",
                adapter_label,
                event.kind,
                event.id,
                event.source.value,
            )
            if isinstance(event, PositionEvent) and hasattr(adapter, "send_position"):
                await getattr(adapter, "send_position")(event)
            elif isinstance(event, MessageEvent) and hasattr(adapter, "send_message"):
                await getattr(adapter, "send_message")(event)
            else:
                await adapter.send(event)
            self.log.debug(
                "ROUTE | dispatch-done | adapter=%s kind=%s id=%s",
                adapter_label,
                event.kind,
                event.id,
            )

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

    @staticmethod
    def _is_adapter_enabled(adapter: Adapter) -> bool:
        config = getattr(adapter, "config", None)
        if config is None:
            return True
        enabled = getattr(config, "enabled", None)
        if enabled is None:
            return True
        return bool(enabled)

    @staticmethod
    def _adapter_label(adapter: Adapter) -> str:
        config = getattr(adapter, "config", None)
        if config is not None:
            name = getattr(config, "name", None)
            if name:
                return str(name)
        adapter_name = getattr(adapter, "source_name", None)
        if hasattr(adapter_name, "value"):
            return str(adapter_name.value)
        return str(adapter_name or type(adapter).__name__)

    @staticmethod
    def _ingress_label(event: PositionEvent | MessageEvent) -> str:
        if isinstance(event.raw, dict):
            ingress = event.raw.get("ingress_adapter")
            if ingress:
                return str(ingress)
        return event.source.value
