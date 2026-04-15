from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any

import meshtastic.tcp_interface
import meshtastic.stream_interface
from pubsub import pub

from core.model import MessageEvent, PositionEvent, Source
from core.router import EventRouter
from core.state import StateStore
from mesh.parser import canonical_to_event, parse_meshtastic_packet


APRS_CALLSIGN_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-[0-9]{1,2})?$")


@dataclass(slots=True)
class MeshtasticConfig:
    name: str = "mesh"
    host: str = "192.168.0.117"
    port: int = 4406
    enabled: bool = True
    destination_id: str = "^all"
    hop_limit: int | None = None
    aprs_channel_index: int = 0
    position_transport_mode: str = "waypoint"
    waypoint_expire_seconds: int = 1800
    waypoint_icon: int = 0
    outbound_echo_ttl_seconds: int = 30
    connect_quiet_seconds: float = 2.5
    read_timeout_seconds: float = 2.0
    reconnect_backoff_seconds: tuple[float, ...] = (2.0, 5.0, 10.0)
    callsign_aliases: dict[str, str] = field(default_factory=dict)


class BackoffTCPInterface(meshtastic.tcp_interface.TCPInterface):
    def __init__(
        self,
        *,
        hostname: str,
        port_number: int,
        quiet_seconds: float,
        read_timeout_seconds: float,
        socket_logger: logging.Logger,
        timeout: int = 30,
    ) -> None:
        self._quiet_seconds = quiet_seconds
        self._read_timeout_seconds = read_timeout_seconds
        self._socket_logger = socket_logger
        self._socket_endpoint = f"{hostname}:{port_number}"
        super().__init__(
            hostname=hostname,
            portNumber=port_number,
            connectNow=False,
            timeout=timeout,
        )

    def myConnect(self) -> None:
        self._socket_logger.debug("Opening Meshtastic TCP socket to %s", self._socket_endpoint)
        super().myConnect()
        if self.socket is not None:
            self.socket.settimeout(self._read_timeout_seconds)
        self._socket_logger.info(
            "Meshtastic TCP established to %s; quiet backoff %.1fs before handshake",
            self._socket_endpoint,
            self._quiet_seconds,
        )

    def connect(self) -> None:
        self.myConnect()
        time.sleep(self._quiet_seconds)

        if self._wantExit:
            self._socket_logger.debug(
                "Meshtastic connect aborted before handshake for %s",
                self._socket_endpoint,
            )
            return

        wake_bytes = bytearray([meshtastic.stream_interface.START2] * 32)
        self._writeBytes(wake_bytes)
        time.sleep(0.1)
        self._rxThread.start()
        self._startConfig()

        if not self.noProto:
            self._waitConnected()

    def _readBytes(self, length) -> bytes | None:
        if self.socket is None:
            self._wantExit = True
            self._socket_logger.warning(
                "Meshtastic socket missing locally for %s; reader exiting",
                self._socket_endpoint,
            )
            return None

        try:
            data = self.socket.recv(length)
        except socket.timeout:
            self._socket_logger.debug(
                "Meshtastic TCP read timeout on %s after %.1fs",
                self._socket_endpoint,
                self._read_timeout_seconds,
            )
            return None
        except ConnectionResetError as exc:
            self._socket_logger.warning(
                "Meshtastic TCP reset by remote host on %s: %s",
                self._socket_endpoint,
                exc,
            )
            self._wantExit = True
            return None
        except OSError as exc:
            self._socket_logger.warning(
                "Meshtastic TCP local recv exception on %s: %s",
                self._socket_endpoint,
                exc,
            )
            self._wantExit = True
            return None

        if data == b"":
            self._socket_logger.warning(
                "Meshtastic TCP remote EOF on %s; peer closed the socket",
                self._socket_endpoint,
            )
            self._wantExit = True
            return None

        return data


class MeshtasticAdapter:
    source_name = Source.MESHTASTIC

    def __init__(self, config: MeshtasticConfig | None = None) -> None:
        self.config = config or MeshtasticConfig()
        logger_suffix = self.config.name or f"{self.config.host}:{self.config.port}"
        self.log = logging.getLogger(f"meshtastic.{logger_suffix}")
        self.interface: BackoffTCPInterface | None = None
        self.callsign_to_node: dict[str, str] = {}
        self.node_to_callsign: dict[str, str] = {}
        self.router: EventRouter | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._subscribed = False
        self._recent_outbound_payloads: dict[str, float] = {}
        self._reconnect_task: asyncio.Task[None] | None = None
        self._reconnect_attempt = 0
        self.state_store: StateStore | None = None

    def attach_router(self, router: EventRouter) -> None:
        self.router = router
        self.loop = asyncio.get_running_loop()

    def attach_state_store(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self.state_store.update_status(self.config.name, "offline", "not connected")

    async def connect(self) -> None:
        if not self.config.enabled:
            self.log.info("Meshtastic adapter disabled")
            if self.state_store:
                self.state_store.update_status(self.config.name, "disabled", "adapter disabled")
            return

        try:
            if self.state_store:
                self.state_store.update_status(
                    self.config.name,
                    "connecting",
                    f"{self.config.host}:{self.config.port}",
                )
            self.interface = await asyncio.to_thread(self._connect_blocking)
            self._install_safe_heartbeat()
            self._refresh_callsign_table()
            self._subscribe_receivers()
            self._reconnect_attempt = 0
            self.log.info("Meshtastic connected to %s:%s", self.config.host, self.config.port)
            self.log.debug("Meshtastic callsign table: %s", self.callsign_to_node)
            if self.state_store:
                self.state_store.update_status(
                    self.config.name,
                    "online",
                    f"{self.config.host}:{self.config.port}",
                )
        except Exception as exc:
            self.interface = None
            self.callsign_to_node.clear()
            self.node_to_callsign.clear()
            self.log.warning("Meshtastic connection failed (%s:%s): %s", self.config.host, self.config.port, exc)
            if self.state_store:
                self.state_store.update_status(self.config.name, "reconnecting", str(exc))
            self._schedule_reconnect()

        self.log.debug("Meshtastic TODO: receive uplink packets from radio")
        self.log.debug("Meshtastic TODO: map SAR statuses into compact mesh payloads")
        self.log.debug("Meshtastic TODO: map SAR tasks / assignments into mesh payloads")

    async def send(self, event: PositionEvent | MessageEvent) -> None:
        if isinstance(event, PositionEvent):
            await self.send_position(event)
            return
        await self.send_message(event)

    async def send_position(self, event: PositionEvent) -> None:
        if not self.config.enabled:
            self.log.debug("Meshtastic position send skipped: adapter disabled")
            return
        self.log.info(
            "Meshtastic APRS position outbound entity=%s id=%s name=%s lat=%s lon=%s",
            event.entity_kind,
            event.id,
            event.tactical_name,
            event.lat,
            event.lon,
        )

        if not self.interface:
            self.log.warning("Meshtastic position send skipped: no active interface")
            return
        if event.lat is None or event.lon is None:
            self.log.debug("Meshtastic position send skipped: event id=%s has no coordinates", event.id)
            return

        try:
            if self.config.position_transport_mode == "waypoint":
                name, description = self._build_waypoint_fields(event)
                waypoint_id = self._build_waypoint_id(event.object_name or event.id)
                self.log.debug(
                    "Meshtastic APRS waypoint payload: entity=%s id=%s waypoint_id=%s name=%r description=%r lat=%s lon=%s",
                    event.entity_kind,
                    event.id,
                    waypoint_id,
                    name,
                    description,
                    event.lat,
                    event.lon,
                )
                await asyncio.to_thread(
                    self._send_waypoint_blocking,
                    event,
                    name,
                    description,
                    waypoint_id,
                )
                return

            payload = self._build_position_payload(event)
            self.log.debug("Meshtastic APRS position payload: %s", payload)
            self._remember_outbound_payload(payload)
            await asyncio.to_thread(self._send_text_blocking, payload, self.config.destination_id)
        except Exception as exc:
            self._handle_link_failure(exc, context=f"position id={event.id}")
            self.log.warning("Meshtastic position send failed for id=%s: %s", event.id, exc)

    async def send_message(self, event: MessageEvent) -> None:
        if not self.config.enabled:
            self.log.debug("Meshtastic message send skipped: adapter disabled")
            return
        payload = self._build_text_message(event)
        self.log.info("Meshtastic message outbound id=%s target=%s", event.id, event.target)
        self.log.debug("Meshtastic APRS message payload: %s", payload)

        if not self.interface:
            self.log.warning("Meshtastic message send skipped: no active interface")
            return

        self._refresh_callsign_table()

        destination_id = self.config.destination_id
        if event.target:
            destination_id = self._resolve_mesh_destination(event.target)
            if destination_id is None:
                self.log.warning(
                    "Meshtastic direct message dropped: no mesh mapping for APRS target %s",
                    event.target,
                )
                return

        try:
            self._remember_outbound_payload(payload)
            await asyncio.to_thread(self._send_text_blocking, payload, destination_id)
        except Exception as exc:
            self._handle_link_failure(exc, context=f"message id={event.id}")
            self.log.warning("Meshtastic message send failed for id=%s: %s", event.id, exc)

    def _connect_blocking(self) -> BackoffTCPInterface:
        interface = BackoffTCPInterface(
            hostname=self.config.host,
            port_number=self.config.port,
            quiet_seconds=self.config.connect_quiet_seconds,
            read_timeout_seconds=self.config.read_timeout_seconds,
            socket_logger=self.log,
        )
        interface.connect()
        interface.waitForConfig()
        return interface

    def _send_text_blocking(self, text: str, destination_id: str) -> Any:
        assert self.interface is not None
        return self.interface.sendText(
            text,
            destinationId=destination_id,
            wantAck=False,
            channelIndex=self.config.aprs_channel_index,
            hopLimit=self.config.hop_limit,
        )

    def _send_waypoint_blocking(
        self,
        event: PositionEvent,
        name: str,
        description: str,
        waypoint_id: int,
    ) -> Any:
        assert self.interface is not None
        return self.interface.sendWaypoint(
            name=name,
            description=description,
            icon=self.config.waypoint_icon,
            expire=int(time.time()) + self.config.waypoint_expire_seconds,
            waypoint_id=waypoint_id,
            latitude=float(event.lat),
            longitude=float(event.lon),
            destinationId=self.config.destination_id,
            wantAck=False,
            channelIndex=self.config.aprs_channel_index,
            hopLimit=self.config.hop_limit,
        )

    def _subscribe_receivers(self) -> None:
        if self._subscribed:
            return
        pub.subscribe(self._on_any_receive, "meshtastic.receive")
        pub.subscribe(self._on_text_receive, "meshtastic.receive.text")
        pub.subscribe(self._on_position_receive, "meshtastic.receive.position")
        pub.subscribe(self._on_connection_lost, "meshtastic.connection.lost")
        self._subscribed = True

    def _install_safe_heartbeat(self) -> None:
        if not self.interface:
            return

        original_send_heartbeat = self.interface.sendHeartbeat

        def safe_send_heartbeat() -> None:
            try:
                original_send_heartbeat()
            except Exception as exc:
                self._handle_link_failure(exc, context="heartbeat")
                self.log.warning("Meshtastic heartbeat failed: %s", exc)

        self.interface.sendHeartbeat = safe_send_heartbeat

    def _handle_link_failure(self, exc: Exception, *, context: str) -> None:
        if not isinstance(exc, (ConnectionError, OSError)):
            return

        self.log.warning("Meshtastic link failure during %s: %s", context, exc)
        if self.state_store:
            self.state_store.update_status(self.config.name, "reconnecting", f"{context}: {exc}")
        self._close_interface()
        self._schedule_reconnect()

    def _close_interface(self) -> None:
        interface = self.interface
        self.interface = None
        self.callsign_to_node.clear()
        self.node_to_callsign.clear()
        if interface is None:
            return
        try:
            interface.close()
        except Exception as exc:
            self.log.debug("Meshtastic close ignored exception: %s", exc)
        if self.state_store:
            self.state_store.update_status(self.config.name, "offline", "socket closed")

    def _schedule_reconnect(self) -> None:
        if not self.loop:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return
        self._reconnect_task = self.loop.create_task(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        while self.interface is None:
            if not self.config.enabled:
                if self.state_store:
                    self.state_store.update_status(self.config.name, "disabled", "adapter disabled")
                return
            delay = self._next_reconnect_delay()
            self.log.info(
                "Meshtastic reconnect scheduled in %.1f seconds (attempt %s)",
                delay,
                self._reconnect_attempt,
            )
            await asyncio.sleep(delay)
            await self.connect()

    def _next_reconnect_delay(self) -> float:
        schedule = self.config.reconnect_backoff_seconds
        if not schedule:
            return 5.0

        index = min(self._reconnect_attempt, len(schedule) - 1)
        delay = float(schedule[index])
        self._reconnect_attempt += 1
        return delay

    def _refresh_callsign_table(self) -> None:
        callsign_to_node: dict[str, str] = {}
        node_to_callsign: dict[str, str] = {}

        for callsign, node_id in self.config.callsign_aliases.items():
            normalized = self._normalize_callsign(callsign)
            if normalized:
                callsign_to_node[normalized] = node_id
                node_to_callsign[node_id] = normalized

        if self.interface:
            for node_id, node in self.interface.nodes.items():
                user = node.get("user", {})
                candidates = [
                    user.get("id"),
                    user.get("shortName"),
                    user.get("longName"),
                ]
                for candidate in candidates:
                    normalized = self._normalize_callsign(candidate)
                    if normalized:
                        callsign_to_node[normalized] = node_id
                        node_to_callsign[node_id] = normalized
                        break

        self.callsign_to_node = callsign_to_node
        self.node_to_callsign = node_to_callsign

    def _resolve_mesh_destination(self, callsign: str) -> str | None:
        normalized = self._normalize_callsign(callsign)
        if not normalized:
            return None
        return self.callsign_to_node.get(normalized)

    def _resolve_callsign_from_packet(self, packet: dict[str, Any]) -> str | None:
        self._refresh_callsign_table()

        candidates = [packet.get("fromId")]
        for candidate in candidates:
            if candidate and candidate in self.node_to_callsign:
                return self.node_to_callsign[candidate]
            normalized = self._normalize_callsign(candidate)
            if normalized:
                return normalized

        from_num = packet.get("from")
        if self.interface and from_num is not None:
            node = self.interface.nodesByNum.get(from_num)
            if node:
                user = node.get("user", {})
                for candidate in (user.get("id"), user.get("shortName"), user.get("longName")):
                    normalized = self._normalize_callsign(candidate)
                    if normalized:
                        return normalized

        return None

    def _resolve_target_from_packet(self, packet: dict[str, Any]) -> str | None:
        target_id = packet.get("toId")
        if target_id in self.node_to_callsign:
            return self.node_to_callsign[target_id]
        normalized = self._normalize_callsign(target_id)
        return normalized

    def _on_text_receive(self, packet: dict[str, Any], interface: Any = None, topic: Any = None) -> None:
        self.log.debug("Meshtastic raw text packet: %s", packet)
        canonical = parse_meshtastic_packet(packet)
        text = canonical.get("text", {}).get("text")
        if not text:
            return
        text = text.strip()

        if self._is_recent_outbound_payload(text):
            self.log.debug("Meshtastic RX text ignored as bridge echo: %r", text)
            return

        if text.startswith("APRS_POS|") or text.startswith("[APRS "):
            self.log.debug("Meshtastic RX text ignored as bridge-formatted payload: %r", text)
            return

        source_id = self._resolve_callsign_from_packet(packet)
        if not source_id:
            self.log.debug("Meshtastic RX text ignored: no APRS callsign mapping for packet %s", packet)
            return

        event = canonical_to_event(
            canonical,
            source_id=source_id,
            target=self._resolve_target_from_packet(packet),
            raw=packet,
        )
        if not isinstance(event, MessageEvent):
            self.log.warning("Meshtastic text packet could not be normalized into MessageEvent: %s", packet)
            return

        self.log.info("Meshtastic RX text source=%s target=%s msg=%r", event.id, event.target, event.message)
        self._publish_from_callback(event)

    def _on_position_receive(self, packet: dict[str, Any], interface: Any = None, topic: Any = None) -> None:
        self.log.debug("Meshtastic raw position packet: %s", packet)
        canonical = parse_meshtastic_packet(packet)
        position = canonical.get("position", {})
        lat = position.get("lat")
        lon = position.get("lon")
        if lat is None or lon is None:
            return

        source_id = self._resolve_callsign_from_packet(packet)
        if not source_id:
            self.log.debug("Meshtastic RX position ignored: no APRS callsign mapping for packet %s", packet)
            return

        event = canonical_to_event(
            canonical,
            source_id=source_id,
            raw=packet,
        )
        if not isinstance(event, PositionEvent):
            self.log.warning("Meshtastic position packet could not be normalized into PositionEvent: %s", packet)
            return

        self.log.info("Meshtastic RX position id=%s lat=%s lon=%s", event.id, event.lat, event.lon)
        self._publish_from_callback(event)

    def _on_any_receive(self, packet: dict[str, Any], interface: Any = None, topic: Any = None) -> None:
        if interface is not self.interface:
            return

        canonical = parse_meshtastic_packet(packet)
        topic_name = topic.getName() if topic is not None else "meshtastic.receive"
        decoded = packet.get("decoded", {})
        portnum = canonical.get("comms", {}).get("portnum")
        from_id = packet.get("fromId")
        to_id = packet.get("toId")
        packet_id = packet.get("id")

        self.log.debug(
            "Meshtastic RX topic=%s packet_id=%s from=%s to=%s portnum=%s payload_keys=%s canonical=%s packet=%s",
            topic_name,
            packet_id,
            from_id,
            to_id,
            portnum,
            sorted(decoded.keys()),
            canonical,
            packet,
        )

    def _publish_from_callback(self, event: PositionEvent | MessageEvent) -> None:
        if not self.router or not self.loop:
            self.log.debug("Meshtastic RX dropped: router is not attached")
            return
        if isinstance(event.raw, dict):
            event.raw["ingress_adapter"] = self.config.name
        self.loop.call_soon_threadsafe(asyncio.create_task, self.router.publish(event))

    def _on_connection_lost(self, interface: Any = None) -> None:
        if interface is not self.interface:
            return

        self.log.warning(
            "Meshtastic connection lost on %s:%s; remote or transport layer closed the session",
            self.config.host,
            self.config.port,
        )
        self._close_interface()
        self._schedule_reconnect()

    def get_runtime_config(self) -> dict[str, object]:
        return {
            "name": self.config.name,
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "destination_id": self.config.destination_id,
            "aprs_channel_index": self.config.aprs_channel_index,
            "position_transport_mode": self.config.position_transport_mode,
        }

    async def apply_runtime_config(self, updates: dict[str, object]) -> dict[str, object]:
        if "enabled" in updates:
            self.config.enabled = bool(updates["enabled"])
        if "host" in updates and updates["host"] is not None:
            self.config.host = str(updates["host"])
        if "port" in updates and updates["port"] is not None:
            self.config.port = int(updates["port"])
        if "destination_id" in updates and updates["destination_id"] is not None:
            self.config.destination_id = str(updates["destination_id"])
        if "aprs_channel_index" in updates and updates["aprs_channel_index"] is not None:
            self.config.aprs_channel_index = int(updates["aprs_channel_index"])
        if "position_transport_mode" in updates and updates["position_transport_mode"] is not None:
            self.config.position_transport_mode = str(updates["position_transport_mode"])

        self._close_interface()
        if self.state_store:
            state = "disabled" if not self.config.enabled else "reconnecting"
            self.state_store.update_status(self.config.name, state, "runtime config updated")
        if self.config.enabled:
            self._schedule_reconnect()
        return self.get_runtime_config()

    async def reconnect_now(self) -> None:
        self._close_interface()
        if self.state_store:
            self.state_store.update_status(self.config.name, "reconnecting", "manual reconnect requested")
        if self.config.enabled:
            self._schedule_reconnect()

    def _remember_outbound_payload(self, payload: str) -> None:
        self._prune_recent_outbound_payloads()
        self._recent_outbound_payloads[payload] = time.time()

    def _is_recent_outbound_payload(self, payload: str) -> bool:
        self._prune_recent_outbound_payloads()
        return payload in self._recent_outbound_payloads

    def _prune_recent_outbound_payloads(self) -> None:
        now = time.time()
        expired = [
            payload
            for payload, seen_at in self._recent_outbound_payloads.items()
            if now - seen_at > self.config.outbound_echo_ttl_seconds
        ]
        for payload in expired:
            self._recent_outbound_payloads.pop(payload, None)

    @staticmethod
    def _normalize_callsign(value: str | None) -> str | None:
        if not value:
            return None
        candidate = value.strip().upper()
        if APRS_CALLSIGN_RE.fullmatch(candidate):
            return candidate
        return None

    @staticmethod
    def _build_position_payload(event: PositionEvent) -> str:
        parts = [
            "APRS_POS",
            f"entity={event.entity_kind}",
            f"id={event.id}",
            f"name={event.tactical_name or ''}",
            f"lat={event.lat}",
            f"lon={event.lon}",
            f"ts={event.timestamp}",
        ]
        if event.object_name:
            parts.append(f"object={event.object_name}")
        if event.owner_id:
            parts.append(f"owner={event.owner_id}")
        if event.symbol_table:
            parts.append(f"symbol_table={event.symbol_table}")
        if event.symbol_code:
            parts.append(f"symbol_code={event.symbol_code}")
        if event.message:
            parts.append(f"msg={event.message}")
        return "|".join(parts)

    @staticmethod
    def _build_text_message(event: MessageEvent) -> str:
        if event.target:
            if event.message_id:
                return f"[APRS {event.id}->{event.target} #{event.message_id}] {event.message}"
            return f"[APRS {event.id}->{event.target}] {event.message}"

        if event.message_id:
            return f"[APRS {event.id} #{event.message_id}] {event.message}"
        return f"[APRS {event.id}] {event.message}"

    @staticmethod
    def _build_waypoint_fields(event: PositionEvent) -> tuple[str, str]:
        label_source = event.object_name or event.tactical_name or event.id
        label = label_source.strip()[:30]
        if event.is_object():
            description_parts = [f"APRS object {event.object_name or event.id}"]
            if event.owner_id:
                description_parts.append(f"owner {event.owner_id}")
        else:
            description_parts = [f"APRS station {event.id}"]
        if event.message:
            description_parts.append(event.message.strip())
        return label, " | ".join(description_parts)[:120]

    @staticmethod
    def _build_waypoint_id(source_id: str) -> int:
        value = 0
        for char in source_id.upper():
            value = ((value * 33) + ord(char)) % 1_000_000_000
        return value or 1
