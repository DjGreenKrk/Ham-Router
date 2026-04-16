from __future__ import annotations

import unittest

from cot.encoder import encode_event_to_cot_xml
from cot.parser import canonical_to_cot_event, parse_cot_canonical, parse_cot_xml
from core.model import MessageEvent, PositionEvent, Source
from mesh.parser import decode_mesh_packet, decode_mesh_text_payload
from mesh.encoder import encode_position_payload, encode_text_payload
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
    def test_station_cot_contains_contact_and_group(self) -> None:
        event = PositionEvent(
            id="N0CALL-10",
            entity_kind="station",
            type="position",
            lat=50.0,
            lon=19.0,
            tactical_name="ALPHA",
            message="ready",
            source=Source.SARTRACK,
        )

        xml = encode_event_to_cot_xml(event)

        self.assertIn('<contact callsign="ALPHA"', xml)
        self.assertIn('<__group name="Ham Router" role="Team Member"', xml)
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


if __name__ == "__main__":
    unittest.main()
