from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from core.router import EventRouter
from core.state import StateStore
from sartrack.parser import parse_sartrack_event


@dataclass(slots=True)
class SARTrackTCPConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 8005


class SARTrackTCPServer:
    def __init__(self, config: SARTrackTCPConfig) -> None:
        self.config = config
        self.log = logging.getLogger("sartrack.tcp")
        self.server: asyncio.AbstractServer | None = None
        self.router: EventRouter | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self.state_store: StateStore | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("sartrack_tcp", "offline", "not listening")

    async def start(self, router: EventRouter) -> None:
        self.router = router
        await self._restart_server()

    async def _restart_server(self) -> None:
        await self.close()

        if not self.config.enabled:
            self.log.info("SARTrack TCP server disabled")
            if self.state_store:
                self.state_store.update_status("sartrack_tcp", "disabled", "server disabled")
            return

        if not self.router:
            raise RuntimeError("SARTrack TCP router is not attached")

        self.server = await asyncio.start_server(
            lambda reader, writer: self._handle_client(reader, writer, self.router),
            self.config.host,
            self.config.port,
        )
        sockets = self.server.sockets or []
        bound = ", ".join(str(sock.getsockname()) for sock in sockets)
        self.log.info("SARTrack TCP server listening on %s", bound)
        if self.state_store:
            self.state_store.update_status("sartrack_tcp", "online", bound)
        self._serve_task = asyncio.create_task(self._serve())

    async def _serve(self) -> None:
        if not self.server:
            return
        async with self.server:
            await self.server.serve_forever()

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        if self._serve_task:
            self._serve_task.cancel()
            try:
                await self._serve_task
            except asyncio.CancelledError:
                pass
            self._serve_task = None
        if self.state_store and self.config.enabled:
            self.state_store.update_status("sartrack_tcp", "offline", "listener stopped")

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "host" in updates and updates["host"] is not None:
            self.config.host = str(updates["host"])
        if "port" in updates and updates["port"] is not None:
            self.config.port = int(updates["port"])

        await self._restart_server()
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        if not self.config.enabled:
            if self.state_store:
                self.state_store.update_status("sartrack_tcp", "disabled", "server disabled")
            return
        if self.state_store:
            self.state_store.update_status("sartrack_tcp", "reconnecting", "manual restart requested")
        await self._restart_server()

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        router: EventRouter,
    ) -> None:
        peer = writer.get_extra_info("peername")
        self.log.info("SARTrack client connected: %s", peer)
        if self.state_store:
            self.state_store.update_status("sartrack_client", "online", str(peer))

        try:
            while True:
                line = await reader.readline()
                if not line:
                    break

                raw = line.decode("utf-8", errors="ignore").strip()
                self.log.debug("SARTrack raw data received from %s: %s", peer, raw)
                if not raw:
                    continue

                event = parse_sartrack_event(
                    raw,
                    ingress_adapter="sartrack_tcp",
                    raw_context={"sartrack_tcp_peer": str(peer)},
                )
                if event is None:
                    continue

                await router.publish(event)
        except (ConnectionResetError, BrokenPipeError) as exc:
            self.log.info("SARTrack client disconnected abruptly: %s (%s)", peer, exc)
        except Exception:
            self.log.exception("SARTrack client handler failed for %s", peer)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            self.log.info("SARTrack client disconnected: %s", peer)
            if self.state_store:
                self.state_store.update_status("sartrack_client", "offline", str(peer))
