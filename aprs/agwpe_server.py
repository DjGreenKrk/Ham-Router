from __future__ import annotations

import asyncio
import logging
import re
import struct
from dataclasses import dataclass

from aprs.generator import build_message_packet, build_object_packet, build_position_packet
from aprs.parser import APRSParseError, parse_aprs_event
from core.model import MessageEvent, PositionEvent, Source
from core.router import EventRouter
from core.state import StateStore


AGWPE_HEADER = struct.Struct("<BBBBBBBB10s10sII")
MAX_AGWPE_PAYLOAD = 2048
APRS_NO_LAYER3_PID = 0xF0
APRS_INFO_PREFIXES = ("!", "=", ":", ";", "/", "@", ">", "}", "`", "'")
MONITORED_FRAME_KINDS = {"T", "U"}
REGISTER_CALLSIGN_COMMAND = "X"
MONITOR_COMMAND = "m"
UNPROTO_FRAME_COMMAND = "M"
APRS_CALLSIGN_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-[0-9]{1,2})?$")


def _is_object_position(event: PositionEvent) -> bool:
    return event.is_object()


class AGWPEServerProtocolError(ValueError):
    pass


@dataclass(slots=True)
class AGWPEServerConfig:
    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 8002
    channel: int = 0
    rx_monitor_enabled: bool = True
    tx_send_monitor_t: bool = True
    tx_send_sartrack_v: bool = True
    tx_callsign: str = "N2CALL-10"
    tx_destination: str = "APSAR"
    tx_path: str = "WIDE2-2"


@dataclass(slots=True, eq=False)
class AGWPEClientSession:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    peer: str
    monitoring_enabled: bool = False
    prefers_v_frames: bool = False
    registered_callsigns: set[str] | None = None

    def __post_init__(self) -> None:
        if self.registered_callsigns is None:
            self.registered_callsigns = set()


class AGWPEServerAdapter:
    source_name = Source.APRS

    def __init__(self, config: AGWPEServerConfig) -> None:
        self.config = config
        self.log = logging.getLogger("agwpe.server")
        self.state_store: StateStore | None = None
        self.router: EventRouter | None = None
        self.server: asyncio.AbstractServer | None = None
        self._serve_task: asyncio.Task[None] | None = None
        self._clients: set[AGWPEClientSession] = set()

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("agwpe_server", "offline", "not listening")

    async def start(self, router: EventRouter) -> None:
        self.router = router
        await self._restart_server()

    async def _restart_server(self) -> None:
        await self.close()

        if not self.config.enabled:
            self.log.info("STATE | disabled | adapter=agwpe.server")
            if self.state_store:
                self.state_store.update_status("agwpe_server", "disabled", "server disabled")
            return

        self.server = await asyncio.start_server(self._handle_client, self.config.host, self.config.port)
        sockets = self.server.sockets or []
        bound = ", ".join(str(sock.getsockname()) for sock in sockets)
        self.log.info("STATE | listening | adapter=agwpe.server bind=%s", bound)
        if self.state_store:
            self.state_store.update_status("agwpe_server", "online", bound)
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
            self.state_store.update_status("agwpe_server", "offline", "listener stopped")

    async def reconnect_now(self) -> None:
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "manual restart requested" if self.config.enabled else "server disabled"
            self.state_store.update_status("agwpe_server", state, detail)
        await self._restart_server()

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "channel": self.config.channel,
            "rx_monitor_enabled": self.config.rx_monitor_enabled,
            "tx_send_monitor_t": self.config.tx_send_monitor_t,
            "tx_send_sartrack_v": self.config.tx_send_sartrack_v,
            "tx_callsign": self.config.tx_callsign,
            "tx_destination": self.config.tx_destination,
            "tx_path": self.config.tx_path,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "host" in updates and updates["host"] is not None:
            self.config.host = str(updates["host"])
        if "port" in updates and updates["port"] is not None:
            self.config.port = int(updates["port"])
        if "channel" in updates and updates["channel"] is not None:
            self.config.channel = int(updates["channel"])
        if "rx_monitor_enabled" in updates:
            self.config.rx_monitor_enabled = bool(updates["rx_monitor_enabled"])
        if "tx_send_monitor_t" in updates:
            self.config.tx_send_monitor_t = bool(updates["tx_send_monitor_t"])
        if "tx_send_sartrack_v" in updates:
            self.config.tx_send_sartrack_v = bool(updates["tx_send_sartrack_v"])
        if "tx_callsign" in updates and updates["tx_callsign"] is not None:
            self.config.tx_callsign = str(updates["tx_callsign"])
        if "tx_destination" in updates and updates["tx_destination"] is not None:
            self.config.tx_destination = str(updates["tx_destination"])
        if "tx_path" in updates and updates["tx_path"] is not None:
            self.config.tx_path = str(updates["tx_path"])

        await self._restart_server()
        return self.get_runtime_config()

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled or not self._clients:
            return

        source_call = self._select_tx_callsign(event)
        if not source_call:
            self.log.debug("TX | skip | adapter=agwpe.server reason=invalid-source event_id=%s", event.id)
            return

        if isinstance(event, PositionEvent):
            if not event.is_position():
                return
            tx_event = PositionEvent(
                id=source_call,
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
                source=event.source,
                timestamp=event.timestamp,
                ttl=event.ttl,
                raw=event.raw,
            )
            if _is_object_position(tx_event):
                frame = build_object_packet(
                    tx_event,
                    source=source_call,
                    destination=self.config.tx_destination,
                    path=self.config.tx_path,
                )
            else:
                frame = build_position_packet(
                    tx_event,
                    destination=self.config.tx_destination,
                    path=self.config.tx_path,
                )
        else:
            if not event.target:
                return
            frame = build_message_packet(
                MessageEvent(
                    id=source_call,
                    target=event.target,
                    message=event.message,
                    message_id=event.message_id,
                    source=event.source,
                    timestamp=event.timestamp,
                    ttl=event.ttl,
                    raw=event.raw,
                ),
                destination=self.config.tx_destination,
                path=self.config.tx_path,
            )

        source, rest = frame.split(">", 1)
        destination_path, payload = rest.split(":", 1)
        destination_parts = destination_path.split(",")
        destination = destination_parts[0]
        path = ",".join(destination_parts[1:]).strip() or None
        if isinstance(event, PositionEvent):
            self.log.info(
                "TX | frame | adapter=agwpe.server kind=position subtype=%s owner=%s object=%s frame=%s",
                event.type,
                event.owner_id,
                event.object_name,
                frame,
            )
        else:
            self.log.info("TX | frame | adapter=agwpe.server kind=message frame=%s", frame)
        await self._broadcast_monitor_frame(source, destination, payload, path)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = str(writer.get_extra_info("peername"))
        session = AGWPEClientSession(reader=reader, writer=writer, peer=peer)
        self._clients.add(session)
        self.log.info("STATE | client-connected | adapter=agwpe.server peer=%s", peer)
        if self.state_store:
            self.state_store.update_status("agwpe_server_client", "online", peer)

        try:
            while True:
                header_bytes = await reader.readexactly(AGWPE_HEADER.size)
                header = self._unpack_header(header_bytes)
                if header["data_len"] > MAX_AGWPE_PAYLOAD:
                    raise AGWPEServerProtocolError(
                        f"client payload too large ({header['data_len']} bytes, max {MAX_AGWPE_PAYLOAD})"
                    )
                payload = await reader.readexactly(header["data_len"]) if header["data_len"] else b""
                await self._handle_command(session, header, payload)
        except asyncio.IncompleteReadError:
            self.log.info("STATE | client-disconnected | adapter=agwpe.server peer=%s", peer)
        except Exception as exc:
            self.log.warning("STATE | client-error | adapter=agwpe.server peer=%s error=%s", peer, exc)
        finally:
            await self._close_client(session)

    async def _handle_command(
        self,
        session: AGWPEClientSession,
        header: dict[str, object],
        payload: bytes,
    ) -> None:
        kind = str(header["kind"])
        self.log.info(
            "RX | frame | adapter=agwpe.server kind=%s port=%s from=%s to=%s pid=0x%02X len=%s peer=%s",
            kind,
            header["port"],
            header["from_call"],
            header["to_call"],
            header["pid"],
            header["data_len"],
            session.peer,
        )

        if kind == MONITOR_COMMAND:
            session.monitoring_enabled = self.config.rx_monitor_enabled
            self.log.info("STATE | rx-monitor-enabled | adapter=agwpe.server peer=%s", session.peer)
            return

        if kind == REGISTER_CALLSIGN_COMMAND:
            callsign = str(header["from_call"] or "").upper()
            if callsign:
                session.registered_callsigns.add(callsign)
                self.log.info("STATE | register-callsign | adapter=agwpe.server callsign=%s peer=%s", callsign, session.peer)
            return

        if kind == UNPROTO_FRAME_COMMAND:
            event = self._decode_unproto_event(header, payload)
            if event is None:
                return
            if isinstance(event.raw, dict):
                event.raw["ingress_adapter"] = "agwpe_server"
                event.raw["agwpe_server_peer"] = session.peer
            if self.router:
                await self.router.publish(event)
            return

        if kind == "V":
            session.prefers_v_frames = True
            event = self._decode_v_event(header, payload)
            if event is None:
                return
            if isinstance(event.raw, dict):
                event.raw["ingress_adapter"] = "agwpe_server"
                event.raw["agwpe_server_peer"] = session.peer
                event.raw["agwpe_kind"] = "V"
            if self.router:
                await self.router.publish(event)
            return

        text = payload.decode("utf-8", errors="ignore").replace("\x00", "")
        if text:
            self.log.debug("RX | raw-payload | adapter=agwpe.server kind=%s peer=%s payload=%r", kind, session.peer, text)

    def _decode_unproto_event(
        self,
        header: dict[str, object],
        payload: bytes,
    ) -> PositionEvent | MessageEvent | None:
        from_call = str(header["from_call"] or "")
        to_call = str(header["to_call"] or self.config.tx_destination)
        text = self._normalize_payload_text(payload)
        if not from_call or not text:
            self.log.debug("RX | skip | adapter=agwpe.server kind=M reason=empty from=%r text=%r", from_call, text)
            return None
        frame = f"{from_call}>{to_call}:{text}"
        self.log.info("RX | decoded-frame | adapter=agwpe.server frame=%s", frame)
        try:
            return parse_aprs_event(
                frame,
                source=Source.APRS,
                ingress_adapter="agwpe_server",
            )
        except APRSParseError as exc:
            self.log.warning("RX | unsupported | adapter=agwpe.server error=%s", exc)
            return None

    def _decode_v_event(
        self,
        header: dict[str, object],
        payload: bytes,
    ) -> PositionEvent | MessageEvent | None:
        from_call = str(header["from_call"] or "")
        to_call = str(header["to_call"] or self.config.tx_destination)
        if not from_call:
            self.log.debug("RX | skip | adapter=agwpe.server kind=V reason=missing-source-callsign")
            return None

        raw_text = payload.decode("utf-8", errors="ignore").replace("\x00", "")
        normalized = raw_text.lstrip("\x01").strip()
        if not normalized:
            self.log.debug("RX | skip | adapter=agwpe.server kind=V reason=empty-payload")
            return None

        body_start = self._find_body_start(normalized)
        if body_start is None:
            self.log.warning("RX | unsupported | adapter=agwpe.server kind=V body=%r", normalized)
            return None

        prefix = normalized[:body_start]
        body = normalized[body_start:]
        path = prefix.strip(", ")
        path_parts = [part for part in path.split(",") if part]
        frame_destination = to_call
        if path_parts and path_parts[0].upper() == to_call.upper():
            path_parts = path_parts[1:]
        frame_path = ",".join(path_parts)
        frame = f"{from_call}>{frame_destination}"
        if frame_path:
            frame += f",{frame_path}"
        frame += f":{body}"

        self.log.info("RX | decoded-v-frame | adapter=agwpe.server frame=%s", frame)
        if body.startswith(":"):
            self._log_special_message_type(from_call, body)

        try:
            event = parse_aprs_event(
                frame,
                source=Source.APRS,
                ingress_adapter="agwpe_server",
                raw_context={
                    "agwpe_v_prefix": prefix,
                    "agwpe_v_body": body,
                    "agwpe_v_path": frame_path,
                },
            )
        except APRSParseError as exc:
            self.log.warning("RX | unsupported | adapter=agwpe.server kind=V error=%s", exc)
            return None
        return event

    def _log_special_message_type(self, source_id: str, body: str) -> None:
        try:
            target = body[1:10].strip()
            message = body[11:]
        except Exception:
            return
        if not target:
            return

        if message.startswith("?"):
            self.log.info(
                "RX | query | adapter=agwpe.server source=%s target=%s query=%r",
                source_id,
                target,
                message,
            )
            return

        upper = message.upper()
        if upper.startswith("PING"):
            self.log.info(
                "RX | ping | adapter=agwpe.server source=%s target=%s payload=%r",
                source_id,
                target,
                message,
            )
            return

        if target.upper() == "GRUPA":
            self.log.info(
                "RX | group-message | adapter=agwpe.server source=%s target=%s message=%r",
                source_id,
                target,
                message,
            )

    async def _broadcast_monitor_frame(
        self,
        source: str,
        destination: str,
        payload: str,
        path: str | None,
    ) -> None:
        if not self._clients:
            return
        tasks: list[asyncio.Task[None]] = []
        for session in list(self._clients):
            if not session.monitoring_enabled:
                continue

            if self.config.tx_send_sartrack_v and session.prefers_v_frames:
                v_payload = self._build_v_payload(payload, path)
                self.log.debug(
                    "TX | v-frame | adapter=agwpe.server peer=%s source=%s destination=%s path=%s payload=%r",
                    session.peer,
                    source,
                    destination,
                    path,
                    v_payload.decode("utf-8", errors="ignore"),
                )
                tasks.append(asyncio.create_task(self._send_to_client(session, "V", v_payload, source, destination)))
                continue

            if self.config.tx_send_monitor_t:
                t_payload = payload.encode("utf-8")
                self.log.debug(
                    "TX | t-frame | adapter=agwpe.server peer=%s source=%s destination=%s payload=%r",
                    session.peer,
                    source,
                    destination,
                    payload,
                )
                tasks.append(asyncio.create_task(self._send_to_client(session, "T", t_payload, source, destination)))

            if self.config.tx_send_sartrack_v:
                v_payload = self._build_v_payload(payload, path)
                self.log.debug(
                    "TX | fallback-v-frame | adapter=agwpe.server peer=%s source=%s destination=%s path=%s payload=%r",
                    session.peer,
                    source,
                    destination,
                    path,
                    v_payload.decode("utf-8", errors="ignore"),
                )
                tasks.append(asyncio.create_task(self._send_to_client(session, "V", v_payload, source, destination)))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _send_to_client(
        self,
        session: AGWPEClientSession,
        datakind: str,
        payload: bytes,
        call_from: str,
        call_to: str,
    ) -> None:
        try:
            header = AGWPE_HEADER.pack(
                self.config.channel & 0xFF,
                0,
                0,
                0,
                ord(datakind),
                0,
                APRS_NO_LAYER3_PID & 0xFF,
                0,
                self._encode_call(call_from),
                self._encode_call(call_to),
                len(payload),
                0,
            )
            session.writer.write(header + payload)
            await session.writer.drain()
        except Exception as exc:
            self.log.warning("TX | send-failed | adapter=agwpe.server peer=%s error=%s", session.peer, exc)
            await self._close_client(session)

    async def _close_client(self, session: AGWPEClientSession) -> None:
        if session in self._clients:
            self._clients.remove(session)
        session.writer.close()
        try:
            await session.writer.wait_closed()
        except OSError:
            pass
        self.log.info("STATE | client-closed | adapter=agwpe.server peer=%s", session.peer)
        if self.state_store:
            detail = f"{len(self._clients)} clients connected"
            state = "online" if self.server else "offline"
            self.state_store.update_status("agwpe_server_client", state, detail)

    def _unpack_header(self, header_bytes: bytes) -> dict[str, object]:
        portx, _, _, _, datakind, _, pid, _, call_from, call_to, data_len, _ = AGWPE_HEADER.unpack(header_bytes)
        return {
            "port": portx,
            "kind": chr(datakind),
            "pid": pid,
            "from_call": self._decode_call(call_from),
            "to_call": self._decode_call(call_to),
            "data_len": data_len,
        }

    @staticmethod
    def _normalize_payload_text(payload: bytes) -> str:
        raw_text = payload.decode("utf-8", errors="ignore").replace("\x00", "")
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        if not lines:
            return ""
        for line in reversed(lines):
            if line.startswith(APRS_INFO_PREFIXES):
                return line
        return lines[-1]

    @staticmethod
    def _find_body_start(value: str) -> int | None:
        for index, char in enumerate(value):
            if char in APRS_INFO_PREFIXES:
                return index
        return None

    def _select_tx_callsign(self, event: PositionEvent | MessageEvent) -> str | None:
        owner_candidate = self._extract_owner_callsign(event)
        if owner_candidate and APRS_CALLSIGN_RE.fullmatch(owner_candidate.strip().upper()):
            return owner_candidate.strip().upper()

        candidate = event.id.strip().upper()
        if APRS_CALLSIGN_RE.fullmatch(candidate):
            return candidate
        fallback = self.config.tx_callsign.strip().upper()
        if APRS_CALLSIGN_RE.fullmatch(fallback):
            return fallback
        return None

    @staticmethod
    def _extract_owner_callsign(event: PositionEvent | MessageEvent) -> str | None:
        if isinstance(event, PositionEvent) and event.owner_id:
            return event.owner_id
        if isinstance(event.raw, dict):
            canonical = event.raw.get("canonical")
            if isinstance(canonical, dict):
                custom = canonical.get("sartrack", {}).get("custom")
                if isinstance(custom, dict):
                    owner = custom.get("owner_callsign")
                    if owner:
                        return str(owner)
        return None

    @staticmethod
    def _build_v_payload(body: str, path: str | None) -> bytes:
        prefix = (path or "").strip().upper()
        return f"\x01{prefix}{body}".encode("utf-8")

    @staticmethod
    def _encode_call(value: str) -> bytes:
        text = value.strip().upper().encode("ascii", errors="ignore")[:9]
        return text.ljust(10, b"\x00")

    @staticmethod
    def _decode_call(value: bytes) -> str:
        return value.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
