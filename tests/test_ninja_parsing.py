from __future__ import annotations

import httpx
import pytest

from poeflip.clients.ninja import (
    NinjaClient,
    NinjaError,
    normalize_side,
    parse_currency_overview,
    parse_item_overview,
    parse_leagues,
)
from poeflip.models import ItemClass


class TestNormalizeSide:
    def test_keeps_chaos_per_unit_values(self):
        assert normalize_side(178.5, 178.5) == pytest.approx(178.5)

    def test_inverts_units_per_chaos_values(self):
        # 0.00552 divines per chaos is 181.2 chaos per divine.
        assert normalize_side(0.00552, 178.5) == pytest.approx(181.16, rel=1e-3)

    def test_inverts_for_cheap_items_too(self):
        # 8.5 alterations per chaos, where an alteration is worth 0.12c.
        assert normalize_side(8.5, 0.12) == pytest.approx(0.1176, rel=1e-3)

    def test_handles_missing_and_zero(self):
        assert normalize_side(None, 5.0) is None
        assert normalize_side(0.0, 5.0) is None
        assert normalize_side(-1.0, 5.0) is None

    def test_passes_value_through_without_a_reference(self):
        assert normalize_side(3.0, 0.0) == 3.0


class TestCurrencyOverview:
    def test_orients_ask_above_bid(self, load_fixture):
        lines = parse_currency_overview(
            load_fixture("currencyoverview_Currency.json"), ItemClass.CURRENCY
        )
        divine = next(line for line in lines if line.name == "Divine Orb")
        assert divine.ask_chaos > divine.bid_chaos
        assert divine.bid_chaos == pytest.approx(178.5)
        assert divine.ask_chaos == pytest.approx(181.16, rel=1e-3)

    def test_orientation_survives_a_flipped_convention(self, load_fixture):
        """Swapping which side ninja calls "pay" must not change our output."""
        payload = load_fixture("currencyoverview_Currency.json")
        for line in payload["lines"]:
            line["pay"], line["receive"] = line["receive"], line["pay"]
        flipped = parse_currency_overview(payload, ItemClass.CURRENCY)
        divine = next(line for line in flipped if line.name == "Divine Orb")
        assert divine.ask_chaos == pytest.approx(181.16, rel=1e-3)
        assert divine.bid_chaos == pytest.approx(178.5)

    def test_joins_icon_and_trade_id(self, load_fixture):
        lines = parse_currency_overview(
            load_fixture("currencyoverview_Currency.json"), ItemClass.CURRENCY
        )
        divine = next(line for line in lines if line.name == "Divine Orb")
        assert divine.trade_id == "divine"
        assert divine.icon.startswith("https://")

    def test_flags_thin_lines_as_low_confidence(self, load_fixture):
        lines = parse_currency_overview(
            load_fixture("currencyoverview_Currency.json"), ItemClass.CURRENCY
        )
        by_name = {line.name: line for line in lines}
        assert by_name["Awakened Sextant"].low_confidence is True
        assert by_name["Divine Orb"].low_confidence is False

    def test_paper_spread_is_positive_for_two_sided_lines(self, load_fixture):
        lines = parse_currency_overview(
            load_fixture("currencyoverview_Currency.json"), ItemClass.CURRENCY
        )
        for line in lines:
            assert line.paper_spread_pct >= 0

    def test_skips_lines_without_a_chaos_value(self):
        payload = {"lines": [{"currencyTypeName": "Ghost", "chaosEquivalent": 0}]}
        assert parse_currency_overview(payload, ItemClass.CURRENCY) == []

    def test_handles_a_one_sided_line(self):
        payload = {
            "lines": [
                {
                    "currencyTypeName": "Odd Orb",
                    "chaosEquivalent": 10.0,
                    "receive": {"value": 10.0, "listing_count": 5, "data_point_count": 6},
                }
            ]
        }
        line = parse_currency_overview(payload, ItemClass.CURRENCY)[0]
        assert line.ask_chaos == pytest.approx(10.0)
        assert line.bid_chaos is None
        assert line.paper_spread_pct is None


class TestItemOverview:
    def test_parses_single_price_lines(self, load_fixture):
        lines = parse_item_overview(load_fixture("itemoverview_Scarab.json"), ItemClass.SCARAB)
        mirror = next(line for line in lines if line.name == "Mirror Scarab")
        assert mirror.chaos_value == pytest.approx(145.2)
        assert mirror.listing_count == 11
        assert mirror.ask_chaos is None and mirror.bid_chaos is None
        assert mirror.low_confidence is True
        assert mirror.spark_change == pytest.approx(18.9)

    def test_deep_books_are_not_low_confidence(self, load_fixture):
        lines = parse_item_overview(load_fixture("itemoverview_Oil.json"), ItemClass.OIL)
        golden = next(line for line in lines if line.name == "Golden Oil")
        assert golden.low_confidence is False


def test_parse_leagues_prefers_economy_leagues(load_fixture):
    leagues = parse_leagues(load_fixture("getindexstate.json"))
    assert [league.name for league in leagues][:2] == ["Settlers", "Hardcore Settlers"]
    assert next(league for league in leagues if league.name == "Standard").is_permanent


class TestNinjaClientHttp:
    async def test_returns_parsed_lines(self, settings):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["league"] == "Settlers"
            return httpx.Response(200, json={"lines": [], "currencyDetails": []})

        transport = httpx.MockTransport(handler)
        client = NinjaClient(
            settings, httpx.AsyncClient(transport=transport, base_url="https://poe.ninja/api/data")
        )
        assert await client.get_overview("Settlers", ItemClass.CURRENCY) == []
        await client.aclose()

    async def test_raises_after_exhausting_retries(self, settings, monkeypatch):
        import poeflip.clients.ninja as ninja_module

        # Cloudflare 403s are retried with backoff; make the waits instant.
        monkeypatch.setattr(ninja_module, "BACKOFF_SECONDS", (0.0, 0.0))
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(403, text="denied")

        client = NinjaClient(
            settings,
            httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="https://poe.ninja/api/data"
            ),
        )
        with pytest.raises(NinjaError):
            await client.get_leagues()
        assert len(calls) == 3
        await client.aclose()
