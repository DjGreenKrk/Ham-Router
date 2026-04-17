from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from aprs.parser import APRSParseError, parse_aprs_event
from core.model import Source
from core.router import EventRouter
from core.state import StateStore


@dataclass(slots=True)
class SARTrackAPRSServerConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 10152
    reconnect_delay: float = 5.0


class SARTrackAPRSServerClient:
    def __init__(self, config: SARTrackAPRSServerConfig) -> None:
        self.config = config
        self.log = logging.getLogger("sartrack.aprs")
        self.state_store: StateStore | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("sartrack_aprs", "offline", "not connected")

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "reconnect_delay": self.config.reconnect_delay,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "host" in updates and updates["host"] is not None:
            self.config.host = str(updates["host"])
        if "port" in updates and updates["port"] is not None:
            self.config.port = int(updates["port"])
        if "reconnect_delay" in updates and updates["reconnect_delay"] is not None:
            self.config.reconnect_delay = float(updates["reconnect_delay"])
        await self.close()
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        await self.close()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "client disabled" if not self.config.enabled else "manual reconnect requested"
            self.state_store.update_status("sartrack_aprs", state, detail)

    async def run(self, router: EventRouter) -> None:
        while True:
            if not self.config.enabled:
                if self.state_store:
                    self.state_store.update_status("sartrack_aprs", "disabled", "client disabled")
                await asyncio.sleep(max(self.config.reconnect_delay, 1.0))
                continue

            try:
                self.state_store and self.state_store.update_status(
                    "sartrack_aprs",
                    "connecting",
                    f"{self.config.host}:{self.config.port}",
                )
                self._reader, self._writer = await asyncio.open_connection(self.config.host, self.config.port)
                peer = self._writer.get_extra_info("peername")
                self.log.info("STATE | connected | adapter=sartrack.aprs peer=%s", peer)
                if self.state_store:
                    self.state_store.update_status("sartrack_aprs", "online", f"{self.config.host}:{self.config.port}")

                await self._read_loop(router)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log.warning(
                    "STATE | connection-failed | adapter=sartrack.aprs host=%s port=%s error=%s",
                    self.config.host,
                    self.config.port,
                    exc,
                )
                if self.state_store:
                    self.state_store.update_status("sartrack_aprs", "offline", str(exc))
            finally:
                await self.close()

            await asyncio.sleep(max(self.config.reconnect_delay, 1.0))

    async def close(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def _read_loop(self, router: EventRouter) -> None:
        assert self._reader is not None
        while True:
            line = await self._reader.readline()
            if line == b"":
                self.log.info("STATE | remote-closed | adapter=sartrack.aprs")
                if self.state_store:
                    self.state_store.update_status("sartrack_aprs", "offline", "remote closed connection")
                return

            raw = line.decode("utf-8", errors="ignore").strip()
            self.log.debug("RX | raw-line | adapter=sartrack.aprs line=%s", raw)
            if not raw:
                continue

            if not _looks_like_aprs_frame(raw):
                self.log.debug("RX | ignored | adapter=sartrack.aprs reason=non-aprs line=%s", raw)
                continue

            try:
                event = parse_aprs_event(
                    raw,
                    source=Source.SARTRACK,
                    ingress_adapter="sartrack_aprs",
                    raw_context={"sartrack_aprs_line": raw},
                )
            except APRSParseError as exc:
                self.log.warning("RX | unsupported | adapter=sartrack.aprs error=%s", exc)
                continue

            await router.publish(event)


def _looks_like_aprs_frame(value: str) -> bool:
    if ">" not in value or ":" not in value:
        return False
    return value.index(">") < value.index(":")
