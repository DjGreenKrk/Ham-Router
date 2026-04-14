from __future__ import annotations

import asyncio
import logging
import re
import struct
from dataclasses import dataclass

from aprs.generator import build_message_packet, build_position_packet
from aprs.parser import APRSParseError, parse_aprs_frame
from core.model import MessageEvent, PositionEvent, Source
from core.router import EventRouter
from core.state import StateStore


AGWPE_HEADER = struct.Struct("<BBBBBBBB10s10sII")
MAX_AGWPE_PAYLOAD = 2048
MONITOR_COMMAND = "m"
MONITORED_FRAME_KINDS = {"U", "T"}
APRS_NO_LAYER3_PID = 0xF0
APRS_INFO_PREFIXES = ("!", "=", ":", ";", "/", "@", ">", "}", "`", "'")
APRS_CALLSIGN_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-[0-9]{1,2})?$")
UNPROTO_FRAME_COMMAND = "M"
REGISTER_CALLSIGN_COMMAND = "X"


class AGWPEProtocolError(ValueError):
    pass


@dataclass(slots=True)
class AGWPEConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8000
    channel: int = 0
    reconnect_delay: float = 3.0
    rx_monitor_enabled: bool = True
    tx_callsign: str = "N2CALL-10"
    tx_destination: str = "APSAR"
    tx_path: str = "WIDE2-2"


class AGWPEAdapter:
    source_name = Source.APRS

    def __init__(self, config: AGWPEConfig) -> None:
        self.config = config
        self.log = logging.getLogger("agwpe")
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._registered_callsigns: set[str] = set()
        self.state_store: StateStore | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("agwpe", "offline", "not connected")

    async def connect(self) -> None:
        if not self.config.enabled:
            self.log.info("AGWPE adapter disabled")
            if self.state_store:
                self.state_store.update_status("agwpe", "disabled", "adapter disabled")
            return
        self.log.info("Connecting to AGWPE %s:%s", self.config.host, self.config.port)
        if self.state_store:
            self.state_store.update_status("agwpe", "connecting", f"{self.config.host}:{self.config.port}")
        self.reader, self.writer = await asyncio.open_connection(self.config.host, self.config.port)
        self.log.info("Connected to AGWPE")
        if self.state_store:
            self.state_store.update_status("agwpe", "online", f"{self.config.host}:{self.config.port}")
        self._registered_callsigns.clear()

        if self.config.rx_monitor_enabled:
            await self._send_command(MONITOR_COMMAND)
            self.log.info("Enabled AGWPE RX monitor on channel %s", self.config.channel)

    def is_connected(self) -> bool:
        return bool(self.writer and not self.writer.is_closing())

    async def run(self, router: EventRouter) -> None:
        while True:
            if not self.config.enabled:
                if self.state_store:
                    self.state_store.update_status("agwpe", "disabled", "adapter disabled")
                await self.close()
                await asyncio.sleep(self.config.reconnect_delay)
                continue
            try:
                await self.connect()
                if not self.is_connected():
                    await asyncio.sleep(self.config.reconnect_delay)
                    continue
                await self.read_loop(router)
            except OSError as exc:
                self.log.warning("AGWPE connection problem: %s", exc)
                if self.state_store:
                    self.state_store.update_status("agwpe", "reconnecting", str(exc))
            except asyncio.IncompleteReadError:
                self.log.warning("AGWPE connection closed by peer")
                if self.state_store:
                    self.state_store.update_status("agwpe", "reconnecting", "peer closed connection")
            except AGWPEProtocolError as exc:
                self.log.warning("AGWPE protocol error: %s", exc)
                if self.state_store:
                    self.state_store.update_status("agwpe", "reconnecting", str(exc))
            except Exception:
                self.log.exception("Unexpected AGWPE loop failure")
                if self.state_store:
                    self.state_store.update_status("agwpe", "error", "unexpected loop failure")
            finally:
                await self.close()

            await asyncio.sleep(self.config.reconnect_delay)

    async def read_loop(self, router: EventRouter) -> None:
        if not self.reader:
            raise RuntimeError("AGWPEAdapter is not connected")

        while True:
            header_bytes = await self.reader.readexactly(AGWPE_HEADER.size)
            header = self._unpack_header(header_bytes)

            if header["data_len"] > MAX_AGWPE_PAYLOAD:
                raise AGWPEProtocolError(
                    f"payload too large ({header['data_len']} bytes, max {MAX_AGWPE_PAYLOAD})"
                )

            payload = await self.reader.readexactly(header["data_len"]) if header["data_len"] else b""
            self.log.debug(
                "AGWPE RX kind=%s port=%s from=%s to=%s pid=0x%02X len=%s",
                header["kind"],
                header["port"],
                header["from_call"],
                header["to_call"],
                header["pid"],
                header["data_len"],
            )

            event = self._decode_aprs_event(header, payload)
            if event is None:
                continue

            if isinstance(event, PositionEvent):
                self.log.info(
                    "APRS RX position id=%s lat=%s lon=%s msg=%r",
                    event.id,
                    event.lat,
                    event.lon,
                    event.message,
                )
            else:
                self.log.info(
                    "APRS RX message source=%s target=%s msg=%r message_id=%r",
                    event.id,
                    event.target,
                    event.message,
                    event.message_id,
                )

            await router.publish(event)

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.writer:
            self.log.debug("AGWPE TX skipped: not connected")
            return

        source_call = self._select_tx_callsign(event.id)
        if not source_call:
            self.log.warning("AGWPE TX skipped: no valid source callsign for event id=%s", event.id)
            return

        if source_call not in self._registered_callsigns:
            await self._register_callsign(source_call)
            self._registered_callsigns.add(source_call)

        if isinstance(event, PositionEvent):
            if not event.is_position():
                self.log.debug("AGWPE TX skipped: event id=%s has no position", event.id)
                return

            tx_event = PositionEvent(
                id=source_call,
                lat=event.lat,
                lon=event.lon,
                alt=event.alt,
                speed=event.speed,
                heading=event.heading,
                tactical_name=event.tactical_name,
                message=event.message,
                source=event.source,
                timestamp=event.timestamp,
                ttl=event.ttl,
                raw=event.raw,
            )
            frame = build_position_packet(
                tx_event,
                destination=self.config.tx_destination,
                path=self.config.tx_path,
            )
        else:
            if not event.target:
                self.log.debug("AGWPE TX skipped: message event id=%s has no target", event.id)
                return
            tx_event = MessageEvent(
                id=source_call,
                target=event.target,
                message=event.message,
                message_id=event.message_id,
                source=event.source,
                timestamp=event.timestamp,
                ttl=event.ttl,
                raw=event.raw,
            )
            frame = build_message_packet(
                tx_event,
                destination=self.config.tx_destination,
                path=self.config.tx_path,
            )

        source, rest = frame.split(">", 1)
        destination_path, payload = rest.split(":", 1)
        destination = destination_path.split(",", 1)[0]

        self.log.info("AGWPE TX test frame: %s", frame)
        if "," in destination_path:
            self.log.warning(
                "AGWPE UNPROTO TX currently sends destination=%s only; configured path %r is kept for APRS frame formatting but not transmitted via AGWPE 'M'",
                destination,
                destination_path.split(",", 1)[1],
            )
        await self._send_command(
            UNPROTO_FRAME_COMMAND,
            payload.encode("utf-8"),
            call_from=source,
            call_to=destination,
            pid=APRS_NO_LAYER3_PID,
        )

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass
        self.reader = None
        self.writer = None
        self._registered_callsigns.clear()
        if self.state_store:
            self.state_store.update_status("agwpe", "offline", "socket closed")

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "channel": self.config.channel,
            "rx_monitor_enabled": self.config.rx_monitor_enabled,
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
        if "tx_callsign" in updates and updates["tx_callsign"] is not None:
            self.config.tx_callsign = str(updates["tx_callsign"])
        if "tx_destination" in updates and updates["tx_destination"] is not None:
            self.config.tx_destination = str(updates["tx_destination"])
        if "tx_path" in updates and updates["tx_path"] is not None:
            self.config.tx_path = str(updates["tx_path"])

        await self.close()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            self.state_store.update_status("agwpe", state, "runtime config updated")
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        await self.close()
        if self.state_store:
            self.state_store.update_status("agwpe", "reconnecting", "manual reconnect requested")

    def _unpack_header(self, header_bytes: bytes) -> dict[str, object]:
        portx, _, _, _, datakind, _, pid, _, call_from, call_to, data_len, _ = AGWPE_HEADER.unpack(header_bytes)
        kind = chr(datakind)

        if portx != self.config.channel:
            self.log.debug("Ignoring AGWPE frame for channel %s, expected %s", portx, self.config.channel)

        return {
            "port": portx,
            "kind": kind,
            "pid": pid,
            "from_call": self._decode_call(call_from),
            "to_call": self._decode_call(call_to),
            "data_len": data_len,
        }

    def _decode_aprs_event(self, header: dict[str, object], payload: bytes) -> PositionEvent | MessageEvent | None:
        kind = header["kind"]
        if kind not in MONITORED_FRAME_KINDS:
            self.log.debug("Ignoring AGWPE frame kind=%s", kind)
            return None

        from_call = str(header["from_call"] or "")
        to_call = str(header["to_call"] or "APRS")
        text = self._normalize_monitor_payload(payload)

        if not text:
            self.log.debug("Ignoring empty AGWPE payload for kind=%s", kind)
            return None
        if not from_call:
            self.log.warning("Ignoring AGWPE APRS frame without source callsign")
            return None

        frame = f"{from_call}>{to_call}:{text}"
        self.log.debug("Decoded APRS candidate: %s", frame)

        try:
            event = parse_aprs_frame(frame)
            if isinstance(event.raw, dict):
                event.raw["ingress_adapter"] = "agwpe"
            return event
        except APRSParseError as exc:
            self.log.warning("Unsupported APRS payload from Dire Wolf: %s", exc)
            return None

    def _normalize_monitor_payload(self, payload: bytes) -> str:
        raw_text = payload.decode("utf-8", errors="ignore").replace("\x00", "")
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        if not lines:
            return ""

        for line in reversed(lines):
            if line.startswith(APRS_INFO_PREFIXES):
                if line != raw_text.strip():
                    self.log.debug("Extracted APRS info field from monitor payload: %s", line)
                return line

        candidate = lines[-1]
        if re.match(r"^\d+:Fm\s", lines[0]):
            self.log.debug("Monitor payload did not contain recognizable APRS info field: %r", raw_text)
        return candidate

    async def _register_callsign(self, callsign: str) -> None:
        self.log.info("Registering AGWPE callsign %s", callsign)
        await self._send_command(REGISTER_CALLSIGN_COMMAND, call_from=callsign)

    def _select_tx_callsign(self, source_id: str) -> str | None:
        if self._is_valid_aprs_callsign(source_id):
            return source_id.upper()

        fallback = self.config.tx_callsign.strip().upper()
        if self._is_valid_aprs_callsign(fallback):
            self.log.warning(
                "AGWPE TX source %r is not a valid APRS callsign, using fallback %s",
                source_id,
                fallback,
            )
            return fallback

        self.log.warning("AGWPE fallback tx_callsign %r is not a valid APRS callsign", self.config.tx_callsign)
        return None

    @staticmethod
    def _is_valid_aprs_callsign(value: str) -> bool:
        return bool(APRS_CALLSIGN_RE.fullmatch(value.strip().upper()))

    async def _send_command(
        self,
        datakind: str,
        payload: bytes = b"",
        *,
        call_from: str = "",
        call_to: str = "",
        pid: int = 0,
    ) -> None:
        if not self.writer:
            raise RuntimeError("AGWPEAdapter is not connected")

        header = AGWPE_HEADER.pack(
            self.config.channel & 0xFF,
            0,
            0,
            0,
            ord(datakind),
            0,
            pid & 0xFF,
            0,
            self._encode_call(call_from),
            self._encode_call(call_to),
            len(payload),
            0,
        )
        self.writer.write(header + payload)
        await self.writer.drain()

    @staticmethod
    def _encode_call(value: str) -> bytes:
        text = value.strip().upper().encode("ascii", errors="ignore")[:9]
        return text.ljust(10, b"\x00")

    @staticmethod
    def _decode_call(value: bytes) -> str:
        return value.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
