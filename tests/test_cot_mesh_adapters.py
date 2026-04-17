from __future__ import annotations

import unittest

from aprs.encoder import build_object_packet, build_position_packet
from cot.encoder import encode_event_to_cot_xml
from cot.parser import canonical_to_cot_event, parse_cot_canonical, parse_cot_xml
from cot.symbol_mapper import categorize_cot_type, map_aprs_symbol_to_cot, map_cot_type_to_aprs_symbol
from core.model import MessageEvent, PositionEvent, Source
from mesh.parser import decode_mesh_packet, decode_mesh_text_payload
from mesh.encoder import encode_mesh_tak_packet, encode_position_payload, encode_text_payload
from mesh.mesh_filter import MeshFilter


class MeshDecoderTests(unittest.TestCase):
    def test_decode_native_mesh_position_packet(self) -> None:
        packet = {
            "fromId": "!abcd1234",
            "decoded": {
                "portnum": "POSITION_APP",
                "position": {
                    "latitudeI": 500647000,
                    "longitudeI": 199450000,
                    "altitude": 200,
                },
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.id, "N0CALL-10")
        self.assertEqual(decoded.entity_kind, "station")
        self.assertAlmostEqual(decoded.lat or 0.0, 50.0647, places=4)
        self.assertAlmostEqual(decoded.lon or 0.0, 19.9450, places=4)
        self.assertEqual(decoded.alt, 200)

    def test_roundtrip_object_position_payload(self) -> None:
        event = PositionEvent(
            id="OBJ1",
            entity_kind="object",
            type="object",
            lat=50.1,
            lon=19.1,
            tactical_name="pin-1",
            message="marker",
            object_name="OBJ1",
            owner_id="N0CALL-10",
            source=Source.SARTRACK,
        )

        payload = encode_position_payload(event)
        decoded = decode_mesh_text_payload(payload, source_id="N0CALL-10")

        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.entity_kind, "object")
        self.assertEqual(decoded.type, "object")
        self.assertEqual(decoded.object_name, "OBJ1")
        self.assertEqual(decoded.owner_id, "N0CALL-10")
        self.assertEqual(decoded.tactical_name, "pin-1")
        self.assertEqual(decoded.message, "marker")

    def test_roundtrip_aprs_text_message_payload(self) -> None:
        event = MessageEvent(
            id="N0CALL-10",
            target="SP9PET-10",
            message="test",
            message_id="01",
            source=Source.SARTRACK,
        )

        payload = encode_text_payload(event)
        decoded = decode_mesh_text_payload(payload, source_id="fallback")

        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.id, "N0CALL-10")
        self.assertEqual(decoded.target, "SP9PET-10")
        self.assertEqual(decoded.message, "test")
        self.assertEqual(decoded.message_id, "01")

    def test_roundtrip_mesh_tak_station_position(self) -> None:
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.0647,
            lon=19.9450,
            alt=200,
            source=Source.SARTRACK,
        )

        payload, summary = encode_mesh_tak_packet(event)
        packet = {
            "id": 101,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertEqual(summary["variant"], "pli")
        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.id, "N0CALL-10")
        self.assertAlmostEqual(decoded.lat or 0.0, 50.0647, places=4)
        self.assertAlmostEqual(decoded.lon or 0.0, 19.9450, places=4)
        self.assertEqual(int(decoded.alt or 0), 200)

    def test_roundtrip_mesh_tak_object_position(self) -> None:
        event = PositionEvent(
            id="OBJ1",
            entity_kind="object",
            type="object",
            lat=50.1,
            lon=19.1,
            tactical_name="pin-1",
            message="marker",
            object_name="OBJ1",
            owner_id="N0CALL-10",
            source=Source.SARTRACK,
        )

        payload, summary = encode_mesh_tak_packet(event, detail_enabled=True)
        packet = {
            "id": 102,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertEqual(summary["variant"], "pli+detail")
        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.entity_kind, "object")
        self.assertEqual(decoded.object_name, "OBJ1")
        self.assertEqual(decoded.owner_id, "N0CALL-10")
        self.assertEqual(decoded.tactical_name, "pin-1")

    def test_roundtrip_mesh_tak_private_message(self) -> None:
        event = MessageEvent(
            id="N0CALL-10",
            target="SP9PET-10",
            message="test",
            source=Source.SARTRACK,
        )

        payload, summary = encode_mesh_tak_packet(event)
        packet = {
            "id": 103,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertEqual(summary["variant"], "chat")
        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.id, "N0CALL-10")
        self.assertEqual(decoded.target, "SP9PET-10")
        self.assertEqual(decoded.message, "test")

    def test_roundtrip_mesh_tak_group_message(self) -> None:
        event = MessageEvent(
            id="N0CALL-10",
            target="TEAM1",
            message="group hello",
            source=Source.SARTRACK,
            raw={"canonical": {"meta": {"source_subtype": "group_message"}}},
        )

        payload, _ = encode_mesh_tak_packet(event)
        packet = {
            "id": 104,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.target, "TEAM1")
        self.assertEqual(decoded.message, "group hello")
        self.assertEqual(decoded.raw["canonical"]["meta"]["source_subtype"], "group_message")

    def test_roundtrip_mesh_tak_bulletin_message(self) -> None:
        event = MessageEvent(
            id="N0CALL-10",
            target="BLN13",
            message="bulletin",
            source=Source.SARTRACK,
            raw={"canonical": {"meta": {"source_subtype": "bulletin"}}},
        )

        payload, _ = encode_mesh_tak_packet(event)
        packet = {
            "id": 105,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.target, "BLN13")
        self.assertEqual(decoded.raw["canonical"]["meta"]["source_subtype"], "bulletin")

    def test_mesh_tak_preserves_group_and_status_metadata(self) -> None:
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.0,
            lon=19.0,
            source=Source.SARTRACK,
            raw={
                "canonical": {
                    "tak": {
                        "tak_group_name": "Cyan",
                        "tak_group_role": "Team Member",
                    },
                    "telemetry": {
                        "battery_pct": 78,
                    },
                }
            },
        )

        payload, _ = encode_mesh_tak_packet(event)
        packet = {
            "id": 106,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        canonical = decoded.raw["canonical"]
        self.assertEqual(canonical["tak"]["tak_group_name"], "Cyan")
        self.assertEqual(canonical["telemetry"]["battery_pct"], 78)

    def test_mesh_tak_compressed_detail_rx_succeeds(self) -> None:
        event = PositionEvent(
            id="OBJ2",
            entity_kind="object",
            type="object",
            lat=50.1,
            lon=19.1,
            tactical_name="pin-2",
            message="marker",
            object_name="OBJ2",
            owner_id="N0CALL-10",
            source=Source.SARTRACK,
        )

        payload, summary = encode_mesh_tak_packet(
            event,
            detail_enabled=True,
            detail_compress=True,
            detail_compress_threshold=1,
        )
        packet = {
            "id": 107,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": payload,
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertTrue(summary["compressed"])
        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.object_name, "OBJ2")

    def test_mesh_tak_malformed_compressed_detail_fails_safely(self) -> None:
        from meshtastic.protobuf import atak_pb2

        tak = atak_pb2.TAKPacket()
        tak.is_compressed = True
        tak.detail = b"not-valid-zlib"
        packet = {
            "id": 108,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": tak.SerializeToString(),
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsNone(decoded)

    def test_mesh_tak_malformed_protobuf_fails_safely(self) -> None:
        packet = {
            "id": 109,
            "fromId": "!abcd1234",
            "toId": "^all",
            "decoded": {
                "portnum": "ATAK_PLUGIN",
                "payload": b"not-a-real-protobuf",
            },
        }

        decoded = decode_mesh_packet(packet, source_id="N0CALL-10")

        self.assertIsNone(decoded)


class MeshFilterTests(unittest.TestCase):
    def test_station_position_is_throttled_when_unchanged(self) -> None:
        filt = MeshFilter(min_position_interval_seconds=180, min_position_distance_meters=75.0)
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.0,
            lon=19.0,
            timestamp=1000,
            source=Source.SARTRACK,
        )

        first = filt.allow_position(event)
        second = filt.allow_position(event)

        self.assertTrue(first.allowed)
        self.assertEqual(first.reason, "new-station")
        self.assertFalse(second.allowed)
        self.assertEqual(second.reason, "position-throttled")

    def test_object_refresh_is_filtered(self) -> None:
        filt = MeshFilter()
        event = PositionEvent(
            id="OBJ1",
            entity_kind="object",
            type="object",
            lat=50.1,
            lon=19.1,
            tactical_name="pin-1",
            object_name="OBJ1",
            owner_id="N0CALL-10",
            source=Source.SARTRACK,
        )

        first = filt.allow_position(event)
        second = filt.allow_position(event)

        self.assertTrue(first.allowed)
        self.assertEqual(first.reason, "new-object")
        self.assertFalse(second.allowed)
        self.assertEqual(second.reason, "object-refresh")


class CoTParserTests(unittest.TestCase):
    def test_symbol_mapper_uses_exact_aprs_match(self) -> None:
        mapping = map_aprs_symbol_to_cot("/", ">", entity_kind="station")

        self.assertEqual(mapping.category, "vehicle")
        self.assertEqual(mapping.cot_type, "a-f-G-E-V-C")

    def test_symbol_mapper_uses_safe_reverse_fallback(self) -> None:
        mapping = map_cot_type_to_aprs_symbol("a-f-S")

        self.assertEqual(mapping.category, "marine")
        self.assertEqual(mapping.symbol_table, "/")
        self.assertEqual(mapping.symbol_code, "s")
        self.assertEqual(categorize_cot_type("a-f-S"), "marine")

    def test_station_cot_contains_contact_and_group(self) -> None:
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.0,
            lon=19.0,
            tactical_name="ALPHA",
            message="ready",
            symbol_table="/",
            symbol_code=">",
            source=Source.SARTRACK,
        )

        xml = encode_event_to_cot_xml(event)

        self.assertIn('<contact callsign="ALPHA"', xml)
        self.assertIn('<__group name="Ham Router" role="Team Member"', xml)
        self.assertIn('type="a-f-G-E-V-C"', xml)
        self.assertIn('<ham_router_aprs category="vehicle" symbol_table="/" symbol_code="&gt;" cot_type="a-f-G-E-V-C"', xml)
        self.assertIn("<remarks>ready</remarks>", xml)

    def test_cot_canonical_roundtrip_object(self) -> None:
        xml = (
            '<event version="2.0" uid="OBJ1" type="b-m-p-w" time="2026-04-15T19:00:00Z" '
            'start="2026-04-15T19:00:00Z" stale="2026-04-15T19:05:00Z" how="m-g">'
            '<point lat="50.1" lon="19.1" hae="123.0" ce="10.0" le="20.0" />'
            '<detail>'
            '<contact callsign="pin-1" />'
            '<__group name="Ham Router" role="Waypoint" />'
            '<ham_router_object name="OBJ1" owner="N0CALL-10" tactical_name="pin-1" symbol_table="\\" symbol_code="z" />'
            '<remarks>marker</remarks>'
            '</detail>'
            "</event>"
        )

        canonical = parse_cot_canonical(xml)
        decoded = canonical_to_cot_event(canonical)

        self.assertEqual(canonical["meta"]["source_format"], "cot_xml")
        self.assertEqual(canonical["meta"]["source_subtype"], "object")
        self.assertEqual(decoded.entity_kind, "object")
        self.assertEqual(decoded.object_name, "OBJ1")
        self.assertEqual(decoded.owner_id, "N0CALL-10")
        self.assertEqual(decoded.message, "marker")
        self.assertEqual(decoded.tactical_name, "pin-1")
        self.assertEqual(decoded.symbol_table, "\\")
        self.assertEqual(decoded.symbol_code, "z")
        self.assertEqual(decoded.alt, 123.0)

    def test_roundtrip_object_cot(self) -> None:
        event = PositionEvent(
            id="OBJ1",
            entity_kind="object",
            type="object",
            lat=50.1,
            lon=19.1,
            tactical_name="pin-1",
            message="marker",
            object_name="OBJ1",
            owner_id="N0CALL-10",
            source=Source.SARTRACK,
        )

        xml = encode_event_to_cot_xml(event)
        decoded = parse_cot_xml(xml)

        self.assertIn('<contact callsign="pin-1"', xml)
        self.assertIn('<__group name="Ham Router" role="Waypoint"', xml)
        self.assertIn('type="b-m-p-w"', xml)
        self.assertIn('<ham_router_object name="OBJ1" owner="N0CALL-10" tactical_name="pin-1"', xml)
        self.assertEqual(decoded.entity_kind, "object")
        self.assertEqual(decoded.type, "object")
        self.assertEqual(decoded.id, "OBJ1")
        self.assertEqual(decoded.object_name, "OBJ1")
        self.assertEqual(decoded.owner_id, "N0CALL-10")
        self.assertEqual(decoded.message, "marker")
        self.assertEqual(decoded.tactical_name, "pin-1")

    def test_reverse_maps_station_symbol_from_external_cot_type(self) -> None:
        xml = (
            '<event version="2.0" uid="CAR-1" type="a-f-G-E-V-C" time="2026-04-15T19:00:00Z" '
            'start="2026-04-15T19:00:00Z" stale="2026-04-15T19:05:00Z" how="m-g">'
            '<point lat="50.1" lon="19.1" hae="0" ce="10.0" le="20.0" />'
            '<detail><remarks>vehicle</remarks></detail>'
            "</event>"
        )

        decoded = parse_cot_xml(xml)

        self.assertEqual(decoded.entity_kind, "station")
        self.assertEqual(decoded.symbol_table, "/")
        self.assertEqual(decoded.symbol_code, ">")

    def test_external_cot_station_can_be_encoded_back_to_aprs(self) -> None:
        xml = (
            '<event version="2.0" uid="CAR-1" type="a-f-G-E-V-C" time="2026-04-15T19:00:00Z" '
            'start="2026-04-15T19:00:00Z" stale="2026-04-15T19:05:00Z" how="m-g">'
            '<point lat="50.1" lon="19.1" hae="0" ce="10.0" le="20.0" />'
            '<detail><remarks>vehicle</remarks></detail>'
            "</event>"
        )

        event = parse_cot_xml(xml)
        frame = build_position_packet(event, destination="APSAR", path="WIDE2-2")

        self.assertEqual(frame, "CAR-1>APSAR,WIDE2-2:!5006.00N/01906.00E>vehicle")

    def test_external_cot_object_can_be_encoded_back_to_aprs(self) -> None:
        xml = (
            '<event version="2.0" uid="OBJ1" type="b-m-p-w" time="2026-04-15T19:00:00Z" '
            'start="2026-04-15T19:00:00Z" stale="2026-04-15T19:05:00Z" how="m-g">'
            '<point lat="50.1" lon="19.1" hae="0" ce="10.0" le="20.0" />'
            '<detail>'
            '<ham_router_object name="OBJ1" owner="N0CALL-10" tactical_name="pin-1" symbol_table="\\" symbol_code="z" />'
            '<remarks>marker</remarks>'
            '</detail>'
            "</event>"
        )

        event = parse_cot_xml(xml)
        frame = build_object_packet(event, source=event.owner_id or "N0CALL-10", destination="APSAR", path="WIDE2-2")

        self.assertIn("N0CALL-10>APSAR,WIDE2-2:;OBJ1", frame)
        self.assertIn("5006.00N\\01906.00Ezmarker[:pin-1", frame)

    def test_chat_cot_is_decoded_to_message_event(self) -> None:
        xml = (
            '<event version="2.0" uid="GeoChat.N0CALL-10.N2CALL-10.01" type="b-t-f" '
            'time="2026-04-15T19:00:00Z" start="2026-04-15T19:00:00Z" '
            'stale="2026-04-15T19:05:00Z" how="h-g-i-g-o">'
            '<point lat="0" lon="0" hae="9999999" ce="9999999" le="9999999" />'
            '<detail>'
            '<__chat chatroom="N2CALL-10" groupOwner="false" id="01" senderCallsign="N0CALL-10">'
            '<chatgrp id="N2CALL-10" uid0="N0CALL-10" uid1="N2CALL-10" />'
            '</__chat>'
            '<marti><dest callsign="N2CALL-10" /></marti>'
            '<remarks source="N0CALL-10" to="N2CALL-10" time="2026-04-15T19:00:00Z">test</remarks>'
            '</detail>'
            "</event>"
        )

        decoded = parse_cot_xml(xml)

        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.id, "N0CALL-10")
        self.assertEqual(decoded.target, "N2CALL-10")
        self.assertEqual(decoded.message, "test")
        self.assertEqual(decoded.message_id, "01")

    def test_wintak_chat_prefers_sender_callsign_and_message_id(self) -> None:
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<event version="2.0" '
            'uid="GeoChat.S-1-5-21-781132035-3650624289-200225773-1001.All Chat Rooms.fa914ef0-0829-44d2-b2b5-3ae18eb4ae60" '
            'type="b-t-f" time="2026-04-16T02:35:32.74Z" start="2026-04-16T02:35:32.74Z" '
            'stale="2026-04-17T02:35:32.74Z" how="h-g-i-g-o" access="Undefined">'
            '<point lat="0" lon="0" hae="9999999" ce="9999999" le="9999999"/>'
            '<detail>'
            '<__chat id="All Chat Rooms" chatroom="All Chat Rooms" senderCallsign="SP9PET" groupOwner="false" '
            'messageId="fa914ef0-0829-44d2-b2b5-3ae18eb4ae60">'
            '<chatgrp id="All Chat Rooms" uid0="S-1-5-21-781132035-3650624289-200225773-1001" uid1="All Chat Rooms"/>'
            '</__chat>'
            '<link uid="S-1-5-21-781132035-3650624289-200225773-1001" type="a-f-G-U-C-I" relation="p-p"/>'
            '<remarks source="BAO.F.WinTAK.S-1-5-21-781132035-3650624289-200225773-1001" '
            'sourceID="S-1-5-21-781132035-3650624289-200225773-1001" '
            'to="All Chat Rooms" time="2026-04-16T02:35:32.74Z">at breach</remarks>'
            '</detail>'
            '</event>'
        )

        decoded = parse_cot_xml(xml)

        self.assertIsInstance(decoded, MessageEvent)
        assert isinstance(decoded, MessageEvent)
        self.assertEqual(decoded.id, "SP9PET")
        self.assertEqual(decoded.target, "All Chat Rooms")
        self.assertEqual(decoded.message, "at breach")
        self.assertEqual(decoded.message_id, "fa914ef0-0829-44d2-b2b5-3ae18eb4ae60")

    def test_wintak_position_prefers_contact_callsign_for_station_id(self) -> None:
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<event version="2.0" uid="S-1-5-21-781132035-3650624289-200225773-1001" '
            'type="a-f-G-U-C-I" time="2026-04-16T02:34:26.61Z" start="2026-04-16T02:34:26.61Z" '
            'stale="2026-04-16T02:35:41.61Z" how="h-e" access="Undefined">'
            '<point lat="50.0874399597616" lon="19.9442945817778" hae="271.039740849193" ce="9999999" le="9999999"/>'
            '<detail>'
            '<takv version="5.6.0.151" platform="WinTAK-CIV" os="Microsoft Windows 11 Pro" device="LENOVO 21AH0082PB"/>'
            '<contact callsign="SP9PET" endpoint="tcpsrcreply:4242:srctcp"/>'
            '<uid Droid="SP9PET"/>'
            '<__group name="Cyan" role="Team Member"/>'
            '<status battery="78"/>'
            '<track course="0.00000000" speed="0.00000000"/>'
            '</detail>'
            '</event>'
        )

        decoded = parse_cot_xml(xml)

        self.assertIsInstance(decoded, PositionEvent)
        assert isinstance(decoded, PositionEvent)
        self.assertEqual(decoded.id, "SP9PET")
        self.assertEqual(decoded.entity_kind, "station")

    def test_bulletin_message_uses_target_chatroom_for_cot(self) -> None:
        from cot.encoder import encode_message_to_cot_xml

        event = MessageEvent(
            id="N0CALL-10",
            target="BLN13",
            message="bulletin",
            source=Source.SARTRACK,
            raw={
                "canonical": {
                    "meta": {
                        "source_subtype": "bulletin",
                    }
                }
            },
        )

        xml = encode_message_to_cot_xml(event)

        self.assertIn('chatroom="BLN13"', xml)
        self.assertIn('__chat chatroom="BLN13" groupOwner="false" id="BLN13" messageId=', xml)
        self.assertIn('<marti><dest callsign="BLN13"', xml)


if __name__ == "__main__":
    unittest.main()
