from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from aprs.generator import build_message_packet, build_object_packet, build_position_packet
from aprs.parser import APRSParseError, parse_aprs_event
from core.model import MessageEvent, PositionEvent, Source
from core.router import EventRouter
from core.state import StateStore


@dataclass(slots=True)
class APRSISServerConfig:
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 10152
    server_name: str = "Ham Router"


@dataclass(slots=True, eq=False)
class APRSISClientSession:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    peer: str
    login: str | None = None


class APRSISServerAdapter:
    source_name = Source.SARTRACK

    def __init__(self, config: APRSISServerConfig) -> None:
        self.config = config
        self.log = logging.getLogger("aprs.is")
        self.state_store: StateStore | None = None
        self.router: EventRouter | None = None
        self.server: asyncio.AbstractServer | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._clients: set[APRSISClientSession] = set()

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("aprs_is_server", "offline", "not listening")

    async def start(self, router: EventRouter) -> None:
        self.router = router
        await self._restart_server()

    async def _restart_server(self) -> None:
        await self.close()

        if not self.config.enabled:
            self.log.info("STATE | disabled | adapter=aprs.is")
            if self.state_store:
                self.state_store.update_status("aprs_is_server", "disabled", "server disabled")
            return

        self.server = await asyncio.start_server(self._handle_client, self.config.host, self.config.port)
        sockets = self.server.sockets or []
        bound = ", ".join(str(sock.getsockname()) for sock in sockets)
        self.log.info("STATE | listening | adapter=aprs.is bind=%s", bound)
        if self.state_store:
            self.state_store.update_status("aprs_is_server", "online", bound)
        self._serve_task = asyncio.create_task(self._serve())

    async def _serve(self) -> None:
        if not self.server:
            return
        async with self.server:
            await self.server.serve_forever()

    async def close(self) -> None:
        clients = list(self._clients)
        for session in clients:
            await self._close_client(session)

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
            self.state_store.update_status("aprs_is_server", "offline", "listener stopped")

    async def reconnect_now(self) -> None:
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "manual restart requested" if self.config.enabled else "server disabled"
            self.state_store.update_status("aprs_is_server", state, detail)
        await self._restart_server()

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "server_name": self.config.server_name,
            "client_count": len(self._clients),
            "active_clients": sorted(session.login or session.peer for session in self._clients),
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "host" in updates and updates["host"] is not None:
            self.config.host = str(updates["host"])
        if "port" in updates and updates["port"] is not None:
            self.config.port = int(updates["port"])
        if "server_name" in updates and updates["server_name"] is not None:
            self.config.server_name = str(updates["server_name"])

        await self._restart_server()
        return self.get_runtime_config()

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled or not self._clients:
            return

        if isinstance(event, PositionEvent):
            if not event.is_position():
                return
            if event.is_object():
                source_call = (event.owner_id or "N0CALL").strip().upper()
                frame = build_object_packet(event, source=source_call, destination="APRS", path="TCPIP*")
            else:
                frame = build_position_packet(event, destination="APRS", path="TCPIP*")
        else:
            if not event.target:
                return
            frame = build_message_packet(event, destination="APRS", path="TCPIP*")

        if isinstance(event, PositionEvent):
            self.log.info(
                "TX | frame | adapter=aprs.is kind=position subtype=%s owner=%s object=%s frame=%s",
                event.type,
                event.owner_id,
                event.object_name,
                frame,
            )
        else:
            self.log.info("TX | frame | adapter=aprs.is kind=message frame=%s", frame)
        await self._broadcast_frame(frame)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = str(writer.get_extra_info("peername"))
        session = APRSISClientSession(reader=reader, writer=writer, peer=peer)
        self._clients.add(session)
        self.log.info("STATE | client-connected | adapter=aprs.is peer=%s", peer)
        if self.state_store:
            self.state_store.update_status("aprs_is_client", "online", peer)

        try:
            await self._send_line(session, f"# {self.config.server_name} APRS-IS local server")
            while True:
                line = await reader.readline()
                if line == b"":
                    self.log.info("STATE | client-disconnected | adapter=aprs.is peer=%s", peer)
                    break

                raw = line.decode("utf-8", errors="ignore").strip()
                self.log.debug("RX | raw-line | adapter=aprs.is peer=%s line=%s", peer, raw)
                if not raw:
                    continue

                if raw.startswith("#"):
                    continue

                if raw.lower().startswith("user "):
                    session.login = _extract_login(raw)
                    self.log.info("STATE | login | adapter=aprs.is peer=%s user=%s", peer, session.login or "unknown")
                    await self._send_line(
                        session,
                        f"# logresp {session.login or 'NOCALL'} verified, server {self.config.server_name}",
                    )
                    continue

                if not _looks_like_aprs_frame(raw):
                    self.log.warning("RX | ignored | adapter=aprs.is peer=%s reason=non-aprs line=%s", peer, raw)
                    continue

                try:
                    event = parse_aprs_event(
                        raw,
                        source=Source.SARTRACK,
                        ingress_adapter="aprs_is_server",
                        raw_context={
                            "aprs_is_peer": peer,
                            "aprs_is_line": raw,
                        },
                    )
                except APRSParseError as exc:
                    self.log.warning("RX | unsupported | adapter=aprs.is peer=%s error=%s", peer, exc)
                    continue

                self.log.info("RX | accepted | adapter=aprs.is peer=%s frame=%s", peer, raw)
                if self.router:
                    await self.router.publish(event)
                await self._broadcast_frame(raw, exclude=session)
        except Exception as exc:
            self.log.warning("STATE | client-error | adapter=aprs.is peer=%s error=%s", peer, exc)
        finally:
            await self._close_client(session)

    async def _broadcast_frame(self, frame: str, exclude: APRSISClientSession | None = None) -> None:
        if not self._clients:
            return
        tasks: list[asyncio.Task[None]] = []
        for session in list(self._clients):
            if session is exclude:
                continue
            tasks.append(asyncio.create_task(self._send_line(session, frame)))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _send_line(self, session: APRSISClientSession, line: str) -> None:
        try:
            session.writer.write((line + "\r\n").encode("utf-8"))
            await session.writer.drain()
        except Exception as exc:
            self.log.warning("TX | send-failed | adapter=aprs.is peer=%s error=%s", session.peer, exc)
            await self._close_client(session)

    async def _close_client(self, session: APRSISClientSession) -> None:
        if session in self._clients:
            self._clients.remove(session)
        session.writer.close()
        try:
            await session.writer.wait_closed()
        except OSError:
            pass
        self.log.info("STATE | client-closed | adapter=aprs.is peer=%s", session.peer)
        if self.state_store:
            detail = f"{len(self._clients)} clients connected"
            state = "online" if self.server else "offline"
            self.state_store.update_status("aprs_is_client", state, detail)


def _looks_like_aprs_frame(value: str) -> bool:
    if ">" not in value or ":" not in value:
        return False
    return value.index(">") < value.index(":")


def _extract_login(line: str) -> str | None:
    parts = line.split()
    if len(parts) >= 2:
        return parts[1].strip().upper() or None
    return None
