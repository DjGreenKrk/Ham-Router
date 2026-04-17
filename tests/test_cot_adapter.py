from __future__ import annotations

import asyncio
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from core.model import MessageEvent, PositionEvent, Source
from cot.cot import CoTAdapter, CoTConfig, _build_pytak_config, _effective_cot_url


class CoTAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_enqueues_xml_payload(self) -> None:
        adapter = CoTAdapter(CoTConfig(enabled=True, cot_url="udp://127.0.0.1:4242"))
        adapter._tx_queue = asyncio.Queue()
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.1,
            lon=19.1,
            message="hello",
            source=Source.SARTRACK,
        )

        await adapter.send(event)

        payload = await adapter._tx_queue.get()
        self.assertIsInstance(payload, bytes)
        self.assertIn(b"<event", payload)
        self.assertIn(b'N0CALL-10', payload)

    async def test_send_ignores_message_events(self) -> None:
        adapter = CoTAdapter(CoTConfig(enabled=True))
        adapter._tx_queue = asyncio.Queue()
        event = MessageEvent(
            id="N0CALL-10",
            target="SP9PET-10",
            message="hello",
            source=Source.SARTRACK,
        )

        await adapter.send(event)

        payload = await adapter._tx_queue.get()
        self.assertIsInstance(payload, bytes)
        self.assertIn(b"<event", payload)
        self.assertIn(b"__chat", payload)
        self.assertIn(b"N0CALL-10", payload)

    async def test_send_group_message_uses_source_chatroom(self) -> None:
        adapter = CoTAdapter(CoTConfig(enabled=True))
        adapter._tx_queue = asyncio.Queue()
        event = MessageEvent(
            id="N0CALL-10",
            target="TEAM1",
            message="group hello",
            source=Source.SARTRACK,
            raw={
                "canonical": {
                    "meta": {
                        "source_subtype": "group_message",
                    }
                }
            },
        )

        await adapter.send(event)

        payload = await adapter._tx_queue.get()
        xml = payload.decode("utf-8")
        self.assertIn('chatroom="N0CALL-10"', xml)
        self.assertIn('callsign="N0CALL-10"', xml)

    def test_build_pytak_config(self) -> None:
        config = CoTConfig(
            enabled=True,
            cot_url="udp://127.0.0.1:4242",
            pytak_no_hello=True,
            tak_proto=0,
            stale_seconds=300,
        )

        section = _build_pytak_config(config)

        self.assertEqual(section["COT_URL"], "udp+wo://127.0.0.1:4242")
        self.assertEqual(section["PYTAK_NO_HELLO"], "1")
        self.assertEqual(section["TAK_PROTO"], "0")

    def test_effective_udp_cot_url_is_write_only(self) -> None:
        self.assertEqual(_effective_cot_url("udp://127.0.0.1:4242"), "udp+wo://127.0.0.1:4242")
        self.assertEqual(_effective_cot_url("udp+wo://127.0.0.1:4242"), "udp+wo://127.0.0.1:4242")
        self.assertEqual(_effective_cot_url("tcp://127.0.0.1:4242"), "tcp://127.0.0.1:4242")

    async def test_send_uses_configured_stale_seconds(self) -> None:
        adapter = CoTAdapter(CoTConfig(enabled=True, stale_seconds=300))
        adapter._tx_queue = asyncio.Queue()
        event = PositionEvent(
            id="N0CALL-10",
            timestamp=1_765_843_200,
            entity_kind="station",
            type="position",
            lat=50.1,
            lon=19.1,
            message="hello",
            source=Source.SARTRACK,
        )

        await adapter.send(event)

        payload = await adapter._tx_queue.get()
        root = ET.fromstring(payload.decode("utf-8"))
        time_value = datetime.fromisoformat(root.attrib["time"].replace("Z", "+00:00"))
        stale_value = datetime.fromisoformat(root.attrib["stale"].replace("Z", "+00:00"))
        self.assertEqual(time_value.tzinfo, UTC)
        self.assertEqual(stale_value.tzinfo, UTC)
        self.assertEqual(int((stale_value - time_value).total_seconds()), 300)


if __name__ == "__main__":
    unittest.main()
