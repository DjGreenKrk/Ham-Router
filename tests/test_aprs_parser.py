from __future__ import annotations

import unittest

from aprs.parser import parse_aprs_frame


class APRSObjectParserTests(unittest.TestCase):
    def test_parses_object_with_backslash_z_symbol(self) -> None:
        event = parse_aprs_frame(
            "N0CALL-10>APSAR,WIDE2-2:;M21590410*151733z5004.59N\\01956.31Ez12345[:testpin"
        )

        self.assertEqual(event.id, "M21590410")
        self.assertEqual(event.entity_kind, "object")
        self.assertEqual(event.type, "object")
        self.assertEqual(event.owner_id, "N0CALL-10")
        self.assertEqual(event.object_name, "M21590410")
        self.assertEqual(event.symbol_table, "\\")
        self.assertEqual(event.symbol_code, "z")
        self.assertEqual(event.message, "12345")
        self.assertEqual(event.tactical_name, "testpin")

        custom = event.raw["canonical"]["sartrack"]["custom"]
        self.assertEqual(custom["object_timestamp_raw"], "151733z")
        self.assertEqual(custom["object_timestamp_utc"], "2026-04-15T17:33:00Z")

    def test_parses_object_with_overlay_symbols(self) -> None:
        event = parse_aprs_frame(
            "N0CALL-10>APSAR,WIDE2-2:;P39067517*151719z5004.76Na01957.36Enpin 0 coment[:PIN-0"
        )

        self.assertEqual(event.id, "P39067517")
        self.assertEqual(event.entity_kind, "object")
        self.assertEqual(event.type, "object")
        self.assertEqual(event.owner_id, "N0CALL-10")
        self.assertEqual(event.object_name, "P39067517")
        self.assertEqual(event.symbol_table, "a")
        self.assertEqual(event.symbol_code, "n")
        self.assertEqual(event.message, "pin 0 coment")
        self.assertEqual(event.tactical_name, "PIN-0")

        custom = event.raw["canonical"]["sartrack"]["custom"]
        self.assertEqual(custom["object_timestamp_raw"], "151719z")
        self.assertEqual(custom["object_timestamp_utc"], "2026-04-15T17:19:00Z")

    def test_parses_object_with_caret_symbol(self) -> None:
        event = parse_aprs_frame(
            "N0CALL-10>APSAR,WIDE2-2:;M21590410*151739z5004.59N\\01956.31E^12345[:testpin"
        )

        self.assertEqual(event.id, "M21590410")
        self.assertEqual(event.entity_kind, "object")
        self.assertEqual(event.symbol_table, "\\")
        self.assertEqual(event.symbol_code, "^")
        self.assertEqual(event.message, "12345")
        self.assertEqual(event.tactical_name, "testpin")


class APRSMessageParserTests(unittest.TestCase):
    def test_parses_private_message(self) -> None:
        event = parse_aprs_frame("N0CALL-10>APSAR,WIDE2-2::SP9PET-10:Wiadomosc 1{01")
        canonical = event.raw["canonical"]

        self.assertEqual(event.kind, "message")
        self.assertEqual(event.id, "N0CALL-10")
        self.assertEqual(event.target, "SP9PET-10")
        self.assertEqual(event.message, "Wiadomosc 1")
        self.assertEqual(event.message_id, "01")
        self.assertEqual(canonical["meta"]["source_subtype"], "private_message")

    def test_parses_ack_message(self) -> None:
        event = parse_aprs_frame("SP9PET-10>APSAR,WIDE2-2::N0CALL-10:ack01")
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "ack")
        self.assertEqual(canonical["sartrack"]["custom"]["ack_id"], "01")

    def test_parses_encrypted_message(self) -> None:
        event = parse_aprs_frame(
            "N0CALL-10>APSAR,WIDE2-2::SP9PET-10:[N1,meMiYgolnTVIwnADRDKxS42AJ84ETfMcSkd6076iVQ=={02"
        )
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "encrypted_message")
        self.assertEqual(canonical["sartrack"]["custom"]["encryption_method"], "N1")
        self.assertEqual(
            canonical["sartrack"]["custom"]["encrypted_payload"],
            "meMiYgolnTVIwnADRDKxS42AJ84ETfMcSkd6076iVQ==",
        )

    def test_parses_group_message(self) -> None:
        event = parse_aprs_frame("N0CALL-10>APSAR,WIDE2-2::TEAM1    :Wiadomosc grupowa 1")
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "group_message")
        self.assertEqual(canonical["sartrack"]["custom"]["group_id"], "TEAM1")

    def test_parses_bulletin(self) -> None:
        event = parse_aprs_frame("N0CALL-10>APSAR,WIDE2-2::BLN1     :testowe ogloszenie")
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "bulletin")
        self.assertEqual(canonical["sartrack"]["custom"]["bulletin_id"], "BLN1")

    def test_parses_ping(self) -> None:
        event = parse_aprs_frame("N0CALL-10>APSAR,WIDE2-2::SP9PET-10:PING{03")
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "ping")

    def test_parses_query(self) -> None:
        event = parse_aprs_frame("N0CALL-10>APSAR,WIDE2-2::SP9PET-10:?APRSS")
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "query")
        self.assertEqual(canonical["sartrack"]["custom"]["query"], "?APRSS")

    def test_parses_status_response(self) -> None:
        event = parse_aprs_frame(
            "SP9PET-10>APSAR,WIDE2-2::N0CALL-10:!SARTrack v1.40C Type=HAM Win=10.0 GroupID=0 Ops=NONE Up=0hrs"
        )
        canonical = event.raw["canonical"]

        self.assertEqual(canonical["meta"]["source_subtype"], "status_response")
        self.assertTrue(canonical["sartrack"]["custom"]["status_payload"].startswith("!SARTrack v1.40C"))


if __name__ == "__main__":
    unittest.main()
