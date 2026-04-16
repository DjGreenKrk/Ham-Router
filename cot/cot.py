from __future__ import annotations

import asyncio
import configparser
import logging
from dataclasses import dataclass
from urllib.parse import urlparse

from core.model import MessageEvent, PositionEvent, Source
from core.state import StateStore
from cot.encoder import encode_event_to_cot_xml, position_event_to_canonical

try:
    import pytak
except ImportError:  # pragma: no cover - exercised indirectly in runtime
    pytak = None


@dataclass(slots=True)
class CoTConfig:
    enabled: bool = True
    cot_url: str = "udp://127.0.0.1:4242"
    pytak_no_hello: bool = True
    tak_proto: int = 0
    stale_seconds: int = 300


class CoTAdapter:
    source_name = Source.COT

    def __init__(self, config: CoTConfig | None = None) -> None:
        self.config = config or CoTConfig()
        self.log = logging.getLogger("cot")
        self.state_store: StateStore | None = None
        self._tool: object | None = None
        self._tx_queue: asyncio.Queue[bytes] | None = None
        self._run_task: asyncio.Task[None] | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("cot", "offline", "not connected")

    async def connect(self) -> None:
        if not self.config.enabled:
            self.log.info("STATE | disabled | adapter=cot")
            if self.state_store:
                self.state_store.update_status("cot", "disabled", "adapter disabled")
            return

        if pytak is None:
            self.log.warning("STATE | unavailable | adapter=cot reason=pytak-not-installed")
            if self.state_store:
                self.state_store.update_status("cot", "error", "PyTAK not installed")
            return

        await self._close_transport()

        try:
            effective_cot_url = _effective_cot_url(self.config.cot_url)
            if self.state_store:
                self.state_store.update_status("cot", "connecting", effective_cot_url)
            tool = pytak.CLITool(_build_pytak_config(self.config))
            await tool.setup()
            self._tool = tool
            self._tx_queue = tool.tx_queue
            self._run_task = asyncio.create_task(self._run_tool(tool))
            self.log.info(
                "STATE | online | adapter=cot cot_url=%s effective_cot_url=%s tak_proto=%s no_hello=%s",
                self.config.cot_url,
                effective_cot_url,
                self.config.tak_proto,
                self.config.pytak_no_hello,
            )
            if self.state_store:
                self.state_store.update_status("cot", "online", effective_cot_url)
        except Exception as exc:
            self.log.warning("STATE | error | adapter=cot cot_url=%s error=%s", self.config.cot_url, exc)
            if self.state_store:
                self.state_store.update_status("cot", "error", str(exc))
            await self._close_transport()

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled:
            self.log.debug("TX | skip | adapter=cot reason=disabled")
            return
        if not isinstance(event, PositionEvent):
            self.log.debug("TX | skip | adapter=cot reason=unsupported-event event_type=%s", type(event).__name__)
            return
        if not event.is_position():
            self.log.debug("TX | skip | adapter=cot reason=no-position event_id=%s", event.id)
            return
        if not self._tx_queue:
            self.log.warning("TX | skip | adapter=cot reason=not-connected event_id=%s", event.id)
            return

        if self.config.stale_seconds > event.ttl:
            event = PositionEvent(
                id=event.id,
                timestamp=event.timestamp,
                source=event.source,
                ttl=self.config.stale_seconds,
                entity_kind=event.entity_kind,
                type=event.type,
                lat=event.lat,
                lon=event.lon,
                alt=event.alt,
                speed=event.speed,
                heading=event.heading,
                tactical_name=event.tactical_name,
                message=event.message,
                symbol_table=event.symbol_table,
                symbol_code=event.symbol_code,
                object_name=event.object_name,
                owner_id=event.owner_id,
            )
        xml = build_cot_event(event)
        self.log.info(
            "TX | cot | adapter=cot entity=%s id=%s cot_url=%s stale_seconds=%s",
            event.entity_kind,
            event.id,
            self.config.cot_url,
            event.ttl,
        )
        self.log.debug("TX | cot-xml | adapter=cot payload=%s", xml)
        await self._tx_queue.put(xml.encode("utf-8"))

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "cot_url": self.config.cot_url,
            "pytak_no_hello": self.config.pytak_no_hello,
            "tak_proto": self.config.tak_proto,
            "stale_seconds": self.config.stale_seconds,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "cot_url" in updates and updates["cot_url"] is not None:
            self.config.cot_url = str(updates["cot_url"])
        if "pytak_no_hello" in updates:
            self.config.pytak_no_hello = bool(updates["pytak_no_hello"])
        if "tak_proto" in updates and updates["tak_proto"] is not None:
            self.config.tak_proto = int(updates["tak_proto"])
        if "stale_seconds" in updates and updates["stale_seconds"] is not None:
            self.config.stale_seconds = int(updates["stale_seconds"])

        await self._close_transport()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "runtime config updated" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        if self.config.enabled:
            await self.connect()
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        await self._close_transport()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "manual reconnect requested" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        if self.config.enabled:
            await self.connect()

    async def _run_tool(self, tool: object) -> None:
        try:
            await tool.run()
        except asyncio.CancelledError:
            self.log.debug("STATE | stopped | adapter=cot reason=task-cancelled")
            raise
        except Exception as exc:
            self.log.warning("STATE | transport-error | adapter=cot error=%s", exc)
            if self.state_store:
                self.state_store.update_status("cot", "error", str(exc))
        finally:
            if self._tool is tool:
                self._tool = None
                self._tx_queue = None
                self._run_task = None
                if self.state_store and self.config.enabled:
                    self.state_store.update_status("cot", "offline", "transport stopped")

    async def _close_transport(self) -> None:
        task = self._run_task
        self._run_task = None
        self._tool = None
        self._tx_queue = None

        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        if self.state_store and self.config.enabled:
            self.state_store.update_status("cot", "offline", "transport stopped")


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


def _build_pytak_config(config: CoTConfig) -> configparser.SectionProxy:
    parser = configparser.ConfigParser()
    section_name = "ham-router-cot"
    parser.add_section(section_name)
    parser.set(section_name, "COT_URL", _effective_cot_url(config.cot_url))
    parser.set(section_name, "PYTAK_NO_HELLO", "1" if config.pytak_no_hello else "0")
    parser.set(section_name, "TAK_PROTO", str(config.tak_proto))
    return parser[section_name]


def _effective_cot_url(cot_url: str) -> str:
    parsed = urlparse(cot_url)
    scheme = parsed.scheme.lower()
    if "udp" in scheme and "+wo" not in scheme:
        effective_scheme = f"{scheme}+wo"
        return parsed._replace(scheme=effective_scheme).geturl()
    return cot_url
