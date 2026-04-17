from __future__ import annotations

import asyncio
import configparser
import logging
import socket
import struct
import warnings
from dataclasses import dataclass
from urllib.parse import urlparse

from core.model import MessageEvent, PositionEvent, Source
from core.router import EventRouter
from core.state import StateStore
from cot.encoder import encode_event_to_cot_xml, encode_message_to_cot_xml, position_event_to_canonical
from cot.parser import CoTParseError, parse_cot_xml

try:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r"No module named 'cryptography'", category=UserWarning)
        warnings.filterwarnings("ignore", message=r"No module named 'aiohttp'", category=UserWarning)
        import pytak
except ImportError:  # pragma: no cover - exercised indirectly in runtime
    pytak = None


@dataclass(slots=True)
class CoTConfig:
    enabled: bool = True
    cot_url: str = "udp://127.0.0.1:4242"
    rx_enabled: bool = True
    listen_url: str = "udp://0.0.0.0:4243"
    chat_listen_url: str = "udp://224.10.10.1:17012"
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
        self._rx_servers: list[tuple[str, asyncio.base_events.Server]] = []
        self._rx_transports: list[tuple[str, asyncio.DatagramTransport]] = []
        self._router: EventRouter | None = None

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status("cot", "offline", "not connected")

    def attach_router(self, router: EventRouter) -> None:
        self._router = router
        self.log.debug("STATE | router-attached | adapter=cot")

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
        await self._close_rx_listener()

        try:
            effective_cot_url = _effective_cot_url(self.config.cot_url)
            self.log.info(
                "STATE | connect-config | adapter=cot tx_url=%s effective_tx_url=%s rx_enabled=%s listen_url=%s chat_listen_url=%s tak_proto=%s no_hello=%s",
                self.config.cot_url,
                effective_cot_url,
                self.config.rx_enabled,
                self.config.listen_url,
                self.config.chat_listen_url,
                self.config.tak_proto,
                self.config.pytak_no_hello,
            )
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
            await self._start_rx_listener()
            if self.state_store:
                self.state_store.update_status("cot", "online", effective_cot_url)
        except Exception as exc:
            self.log.warning("STATE | error | adapter=cot cot_url=%s error=%s", self.config.cot_url, exc)
            if self.state_store:
                self.state_store.update_status("cot", "error", str(exc))
            await self._close_transport()
            await self._close_rx_listener()

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if not self.config.enabled:
            self.log.debug("TX | skip | adapter=cot reason=disabled")
            return
        if not self._tx_queue:
            self.log.warning("TX | skip | adapter=cot reason=not-connected event_id=%s", event.id)
            return

        if isinstance(event, PositionEvent):
            if not event.is_position():
                self.log.debug("TX | skip | adapter=cot reason=no-position event_id=%s", event.id)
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
            self.log.debug(
                "TX | cot-summary | adapter=cot id=%s entity=%s tactical=%r object=%s owner=%s lat=%s lon=%s symbol=%s%s",
                event.id,
                event.entity_kind,
                event.tactical_name,
                event.object_name,
                event.owner_id,
                event.lat,
                event.lon,
                event.symbol_table or "",
                event.symbol_code or "",
            )
            self.log.debug("TX | cot-xml | adapter=cot payload=%s", xml)
        else:
            xml = encode_message_to_cot_xml(event)
            self.log.info(
                "TX | cot-chat | adapter=cot source=%s target=%s cot_url=%s",
                event.id,
                event.target or "All Chat Rooms",
                self.config.cot_url,
            )
            self.log.debug(
                "TX | cot-chat-summary | adapter=cot source=%s target=%s message_id=%r text=%r raw_keys=%s",
                event.id,
                event.target,
                event.message_id,
                event.message,
                sorted(event.raw.keys()) if isinstance(event.raw, dict) else [],
            )
            self.log.debug("TX | cot-chat-xml | adapter=cot payload=%s", xml)
        xml_bytes = xml.encode("utf-8")
        await self._tx_queue.put(xml_bytes)
        self.log.debug("TX | queued | adapter=cot bytes=%s", len(xml_bytes))

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "enabled": self.config.enabled,
            "cot_url": self.config.cot_url,
            "rx_enabled": self.config.rx_enabled,
            "listen_url": self.config.listen_url,
            "chat_listen_url": self.config.chat_listen_url,
            "pytak_no_hello": self.config.pytak_no_hello,
            "tak_proto": self.config.tak_proto,
            "stale_seconds": self.config.stale_seconds,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "cot_url" in updates and updates["cot_url"] is not None:
            self.config.cot_url = str(updates["cot_url"])
        if "rx_enabled" in updates:
            self.config.rx_enabled = bool(updates["rx_enabled"])
        if "listen_url" in updates and updates["listen_url"] is not None:
            self.config.listen_url = str(updates["listen_url"])
        if "chat_listen_url" in updates and updates["chat_listen_url"] is not None:
            self.config.chat_listen_url = str(updates["chat_listen_url"])
        if "pytak_no_hello" in updates:
            self.config.pytak_no_hello = bool(updates["pytak_no_hello"])
        if "tak_proto" in updates and updates["tak_proto"] is not None:
            self.config.tak_proto = int(updates["tak_proto"])
        if "stale_seconds" in updates and updates["stale_seconds"] is not None:
            self.config.stale_seconds = int(updates["stale_seconds"])

        await self._close_transport()
        await self._close_rx_listener()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            detail = "runtime config updated" if self.config.enabled else "adapter disabled"
            self.state_store.update_status("cot", state, detail)
        if self.config.enabled:
            await self.connect()
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        await self._close_transport()
        await self._close_rx_listener()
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

    async def _start_rx_listener(self) -> None:
        if not self.config.rx_enabled:
            self.log.info("STATE | rx-disabled | adapter=cot")
            return
        if self._router is None:
            self.log.warning("STATE | rx-skipped | adapter=cot reason=router-not-attached")
            return

        started = 0
        for listen_url in _iter_listen_urls(self.config):
            try:
                await self._start_single_rx_listener(listen_url)
                started += 1
            except Exception as exc:
                self._log_rx_listener_error(listen_url, exc)

        if started == 0:
            self.log.warning("STATE | rx-unavailable | adapter=cot reason=no-listeners-started")
        else:
            self.log.info("STATE | rx-ready | adapter=cot listeners=%s", started)

    async def _close_rx_listener(self) -> None:
        for listen_url, transport in self._rx_transports:
            self.log.debug("STATE | rx-transport-closing | adapter=cot listen_url=%s", listen_url)
            transport.close()
        self._rx_transports.clear()

        for listen_url, server in self._rx_servers:
            self.log.debug("STATE | rx-server-closing | adapter=cot listen_url=%s", listen_url)
            server.close()
            await server.wait_closed()
        self._rx_servers.clear()

    async def _start_single_rx_listener(self, listen_url: str) -> None:
        parsed = urlparse(listen_url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or "0.0.0.0"
        port = parsed.port
        if port is None:
            raise ValueError(f"listen_url must include port: {listen_url}")

        if scheme == "udp":
            loop = asyncio.get_running_loop()
            if _is_multicast_host(host):
                sock = _build_multicast_socket(host, port)
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _CoTRxDatagramProtocol(self, listen_url),
                    sock=sock,
                )
                self._rx_transports.append((listen_url, transport))
                self.log.info(
                    "STATE | rx-listening | adapter=cot listen_url=%s scheme=udp mode=multicast group=%s port=%s",
                    listen_url,
                    host,
                    port,
                )
                return

            transport, _ = await loop.create_datagram_endpoint(
                lambda: _CoTRxDatagramProtocol(self, listen_url),
                local_addr=(host, port),
            )
            self._rx_transports.append((listen_url, transport))
            self.log.info(
                "STATE | rx-listening | adapter=cot listen_url=%s scheme=udp mode=unicast host=%s port=%s",
                listen_url,
                host,
                port,
            )
            return

        if scheme == "tcp":
            server = await asyncio.start_server(
                lambda reader, writer: self._handle_tcp_client(reader, writer, listen_url),
                host,
                port,
            )
            self._rx_servers.append((listen_url, server))
            self.log.info(
                "STATE | rx-listening | adapter=cot listen_url=%s scheme=tcp host=%s port=%s",
                listen_url,
                host,
                port,
            )
            return

        raise ValueError(f"unsupported CoT listen scheme: {scheme}")

    async def _handle_incoming_xml(self, xml_text: str, peer: object, listen_url: str) -> None:
        if self._router is None:
            self.log.warning("RX | dropped | adapter=cot listen_url=%s peer=%s reason=no-router", listen_url, peer)
            return
        self.log.debug(
            "RX | raw-cot | adapter=cot listen_url=%s peer=%s bytes=%s payload=%s",
            listen_url,
            peer,
            len(xml_text.encode("utf-8")),
            xml_text,
        )
        try:
            event = parse_cot_xml(xml_text)
        except CoTParseError as exc:
            self.log.warning("RX | invalid | adapter=cot listen_url=%s peer=%s error=%s", listen_url, peer, exc)
            return
        except Exception as exc:
            self.log.warning("RX | dropped | adapter=cot listen_url=%s peer=%s reason=unexpected-parse-error error=%s", listen_url, peer, exc)
            return

        if isinstance(event.raw, dict):
            event.raw["ingress_adapter"] = "cot"
            event.raw["peer"] = str(peer)
            event.raw["listen_url"] = listen_url
        if isinstance(event, PositionEvent):
            self.log.info(
                "RX | accepted | adapter=cot listen_url=%s peer=%s kind=position id=%s lat=%s lon=%s",
                listen_url,
                peer,
                event.id,
                event.lat,
                event.lon,
            )
            self.log.debug(
                "RX | mapped-position | adapter=cot listen_url=%s peer=%s id=%s entity=%s tactical=%r object=%s owner=%s symbol=%s%s",
                listen_url,
                peer,
                event.id,
                event.entity_kind,
                event.tactical_name,
                event.object_name,
                event.owner_id,
                event.symbol_table or "",
                event.symbol_code or "",
            )
        else:
            self.log.info(
                "RX | accepted | adapter=cot listen_url=%s peer=%s kind=message id=%s target=%s",
                listen_url,
                peer,
                event.id,
                event.target,
            )
            self.log.debug(
                "RX | mapped-message | adapter=cot listen_url=%s peer=%s source=%s target=%s message_id=%r text=%r",
                listen_url,
                peer,
                event.id,
                event.target,
                event.message_id,
                event.message,
            )
        self.log.debug("RX | publish | adapter=cot listen_url=%s peer=%s kind=%s id=%s", listen_url, peer, event.kind, event.id)
        await self._router.publish(event)

    async def _handle_tcp_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, listen_url: str) -> None:
        peer = writer.get_extra_info("peername")
        self.log.info("STATE | rx-client-connected | adapter=cot listen_url=%s peer=%s", listen_url, peer)
        buffer = ""
        try:
            while not reader.at_eof():
                chunk = await reader.read(4096)
                if not chunk:
                    self.log.debug("RX | tcp-eof | adapter=cot listen_url=%s peer=%s", listen_url, peer)
                    break
                self.log.debug("RX | tcp-chunk | adapter=cot listen_url=%s peer=%s bytes=%s", listen_url, peer, len(chunk))
                buffer += chunk.decode("utf-8", errors="replace")
                while "</event>" in buffer:
                    xml_text, buffer = buffer.split("</event>", 1)
                    self.log.debug(
                        "RX | tcp-event-boundary | adapter=cot listen_url=%s peer=%s buffered_remaining=%s",
                        listen_url,
                        peer,
                        len(buffer),
                    )
                    await self._handle_incoming_xml(f"{xml_text}</event>", peer, listen_url)
        except Exception as exc:
            self.log.warning("STATE | rx-client-error | adapter=cot listen_url=%s peer=%s error=%s", listen_url, peer, exc)
        finally:
            writer.close()
            await writer.wait_closed()
            self.log.info("STATE | rx-client-disconnected | adapter=cot listen_url=%s peer=%s", listen_url, peer)

    def _log_rx_listener_error(self, listen_url: str, exc: Exception) -> None:
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 10013:
            self.log.info(
                "STATE | rx-listener-skipped | adapter=cot listen_url=%s reason=permission-denied detail=%s",
                listen_url,
                exc,
            )
            return
        self.log.warning(
            "STATE | rx-listener-error | adapter=cot listen_url=%s error=%s",
            listen_url,
            exc,
        )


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


def _iter_listen_urls(config: CoTConfig) -> list[str]:
    seen: set[str] = set()
    values: list[str] = []
    for candidate in (config.listen_url, config.chat_listen_url):
        normalized = str(candidate or "").strip()
        if not normalized or normalized in seen:
            continue
        values.append(normalized)
        seen.add(normalized)
    return values


def _is_multicast_host(host: str) -> bool:
    try:
        first_octet = int(host.split(".", 1)[0])
    except (ValueError, IndexError):
        return False
    return 224 <= first_octet <= 239


def _build_multicast_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    try:
        sock.bind(("", port))
    except OSError:
        sock.close()
        raise

    membership = struct.pack("=4s4s", socket.inet_aton(host), socket.inet_aton("0.0.0.0"))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
    sock.setblocking(False)
    return sock


class _CoTRxDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, adapter: CoTAdapter, listen_url: str) -> None:
        self.adapter = adapter
        self.listen_url = listen_url

    def datagram_received(self, data: bytes, addr) -> None:
        self.adapter.log.debug(
            "RX | udp-datagram | adapter=cot listen_url=%s peer=%s bytes=%s",
            self.listen_url,
            addr,
            len(data),
        )
        xml_text = data.decode("utf-8", errors="replace")
        asyncio.create_task(self.adapter._handle_incoming_xml(xml_text, addr, self.listen_url))
