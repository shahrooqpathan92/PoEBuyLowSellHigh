from __future__ import annotations

from poeflip.static_data import TradeIdMapper, normalize_name, parse_static_payload


class TestNormalizeName:
    def test_folds_case_and_whitespace(self):
        assert normalize_name("  Gilded  Divination Scarab ") == "gilded divination scarab"

    def test_strips_apostrophes_of_either_kind(self):
        assert normalize_name("Rogue's Marker") == normalize_name("Rogue’s Marker")
        assert normalize_name("Rogue's Marker") == "rogues marker"

    def test_strips_other_punctuation(self):
        assert normalize_name("Sacrifice at Midnight!") == "sacrifice at midnight"


class TestParseStaticPayload:
    def test_flattens_all_groups(self, load_fixture):
        mapping = parse_static_payload(load_fixture("trade_data_static.json"))
        assert mapping["divine orb"] == "divine"
        assert mapping["mirror scarab"] == "mirror-scarab"
        assert mapping["golden oil"] == "golden-oil"

    def test_first_entry_wins_on_collision(self):
        payload = {
            "result": [
                {"entries": [{"id": "first", "text": "Thing"}]},
                {"entries": [{"id": "second", "text": "Thing"}]},
            ]
        }
        assert parse_static_payload(payload) == {"thing": "first"}

    def test_ignores_incomplete_entries(self):
        payload = {"result": [{"entries": [{"id": "x"}, {"text": "y"}, {}]}]}
        assert parse_static_payload(payload) == {}


class TestTradeIdMapper:
    def test_prefers_the_id_ninja_already_gave_us(self):
        mapper = TradeIdMapper({"divine orb": "from-static"})
        assert mapper.resolve("Divine Orb", "from-ninja") == "from-ninja"

    def test_falls_back_to_name_matching(self, load_fixture):
        mapper = TradeIdMapper(parse_static_payload(load_fixture("trade_data_static.json")))
        assert mapper.resolve("Winged Divination Scarab", None) == "winged-divination-scarab"

    def test_records_misses_without_raising(self):
        mapper = TradeIdMapper({})
        assert mapper.resolve("Unheard Of Item", None) is None
        assert "Unheard Of Item" in mapper.misses
