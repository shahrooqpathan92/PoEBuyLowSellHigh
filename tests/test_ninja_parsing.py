from __future__ import annotations

import httpx
import pytest

from poeflip.clients.ninja import (
    NinjaClient,
    NinjaError,
    merge_spread,
    normalize_side,
    parse_exchange_overview,
    parse_leagues,
    parse_stash_currency_overview,
)
from poeflip.models import ItemClass


class TestNormalizeSide:
    def test_keeps_chaos_per_unit_values(self):
        assert normalize_side(175.0, 183.6) == pytest.approx(175.0)

    def test_inverts_units_per_chaos_values(self):
        # 0.005341 divines per chaos is 187.2 chaos per divine.
        assert normalize_side(0.005341, 183.6) == pytest.approx(187.2, rel=1e-3)

    def test_inverts_for_cheap_items_too(self):
        # 8.5 alterations per chaos, where an alteration is worth 0.12c.
        assert normalize_side(8.5, 0.12) == pytest.approx(0.1176, rel=1e-3)

    def test_handles_missing_and_zero(self):
        assert normalize_side(None, 5.0) is None
        assert normalize_side(0.0, 5.0) is None
        assert normalize_side(-1.0, 5.0) is None

    def test_passes_value_through_without_a_reference(self):
        assert normalize_side(3.0, 0.0) == 3.0


class TestExchangeOverview:
    """The exchange endpoint: one price per item, plus what actually traded."""

    def test_parses_live_currency_fixture(self, load_fixture):
        lines = parse_exchange_overview(
            load_fixture("ninja_Currency_exchange.json"), ItemClass.CURRENCY
        )
        assert lines
        divine = next(line for line in lines if line.name == "Divine Orb")
        assert divine.chaos_value > 0
        assert divine.volume_chaos > 0
        assert divine.trade_id == "divine"

    def test_the_line_id_doubles_as_the_trade_id(self, load_fixture):
        """This is what removes the need to match names against static data."""
        lines = parse_exchange_overview(
            load_fixture("ninja_Scarab_exchange.json"), ItemClass.SCARAB
        )
        assert all(line.trade_id for line in lines)
        assert all(" " not in line.trade_id for line in lines)

    def test_joins_display_names_and_icons_from_items(self, load_fixture):
        lines = parse_exchange_overview(
            load_fixture("ninja_Scarab_exchange.json"), ItemClass.SCARAB
        )
        named = [line for line in lines if line.name != line.trade_id]
        assert named, "expected display names to differ from slugs"
        assert all(line.icon.startswith("https://") for line in lines if line.icon)

    def test_volume_converts_to_units(self, load_fixture):
        lines = parse_exchange_overview(
            load_fixture("ninja_Currency_exchange.json"), ItemClass.CURRENCY
        )
        divine = next(line for line in lines if line.name == "Divine Orb")
        assert divine.volume_units == pytest.approx(
            divine.volume_chaos / divine.chaos_value
        )

    def test_untraded_items_are_flagged_low_confidence(self):
        payload = {
            "lines": [{"id": "ghost", "primaryValue": 10.0, "volumePrimaryValue": 5.0}],
            "items": [{"id": "ghost", "name": "Ghost Orb"}],
        }
        (line,) = parse_exchange_overview(payload, ItemClass.CURRENCY)
        assert line.low_confidence is True

    def test_skips_lines_without_a_price(self):
        payload = {"lines": [{"id": "x", "primaryValue": 0}], "items": []}
        assert parse_exchange_overview(payload, ItemClass.CURRENCY) == []

    def test_falls_back_to_the_slug_when_no_display_name_exists(self):
        payload = {"lines": [{"id": "mystery", "primaryValue": 3.0}], "items": []}
        (line,) = parse_exchange_overview(payload, ItemClass.CURRENCY)
        assert line.name == "mystery"


class TestStashCurrencyOverview:
    """The stash endpoint: the only published source of a spread."""

    def test_orients_ask_above_bid(self, load_fixture):
        lines = parse_stash_currency_overview(
            load_fixture("ninja_Currency_stash.json"), ItemClass.CURRENCY
        )
        two_sided = [line for line in lines if line.ask_chaos and line.bid_chaos]
        assert two_sided, "expected some two-sided lines in the live fixture"
        for line in two_sided:
            assert line.ask_chaos >= line.bid_chaos

    def test_orientation_survives_a_flipped_convention(self, load_fixture):
        """Swapping which side ninja calls "pay" must not change our output."""
        payload = load_fixture("ninja_Currency_stash.json")
        original = {
            line.name: (line.ask_chaos, line.bid_chaos)
            for line in parse_stash_currency_overview(payload, ItemClass.CURRENCY)
        }
        for line in payload["lines"]:
            line["pay"], line["receive"] = line.get("receive"), line.get("pay")
        flipped = {
            line.name: (line.ask_chaos, line.bid_chaos)
            for line in parse_stash_currency_overview(payload, ItemClass.CURRENCY)
        }
        assert flipped == original

    def test_paper_spread_is_never_negative(self, load_fixture):
        lines = parse_stash_currency_overview(
            load_fixture("ninja_Currency_stash.json"), ItemClass.CURRENCY
        )
        for line in lines:
            if line.paper_spread_pct is not None:
                assert line.paper_spread_pct >= 0

    def test_keeps_the_trade_id_from_currency_details(self, load_fixture):
        lines = parse_stash_currency_overview(
            load_fixture("ninja_Currency_stash.json"), ItemClass.CURRENCY
        )
        assert any(line.trade_id for line in lines)

    def test_a_side_backed_by_one_listing_is_discarded(self):
        """Observed live: Simulacrum quoted one 40c ask against 465 bids at 4.4c.

        Believing that single listing turned pure noise into a 790% margin at
        the top of the dashboard.
        """
        payload = {
            "lines": [
                {
                    "currencyTypeName": "Simulacrum",
                    "chaosEquivalent": 4.4,
                    "pay": {"value": 0.025, "count": 1, "listing_count": 1,
                            "data_point_count": 1},
                    "receive": {"value": 4.4, "count": 195, "listing_count": 465,
                                "data_point_count": 1},
                }
            ]
        }
        (line,) = parse_stash_currency_overview(payload, ItemClass.FRAGMENT)
        assert line.paper_spread_pct is None
        assert line.ask_chaos == pytest.approx(4.4)
        assert line.bid_chaos is None

    def test_both_sides_survive_when_each_is_backed_by_real_listings(self):
        payload = {
            "lines": [
                {
                    "currencyTypeName": "Divine Orb",
                    "chaosEquivalent": 183.6,
                    "pay": {"value": 0.005341, "count": 80, "listing_count": 168,
                            "data_point_count": 8},
                    "receive": {"value": 175.0, "count": 34, "listing_count": 60,
                                "data_point_count": 8},
                }
            ]
        }
        (line,) = parse_stash_currency_overview(payload, ItemClass.CURRENCY)
        assert line.ask_chaos == pytest.approx(187.2, rel=1e-3)
        assert line.bid_chaos == pytest.approx(175.0)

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
        (line,) = parse_stash_currency_overview(payload, ItemClass.CURRENCY)
        assert line.ask_chaos == pytest.approx(10.0)
        assert line.bid_chaos is None
        assert line.paper_spread_pct is None

    def test_skips_lines_without_a_chaos_value(self):
        payload = {"lines": [{"currencyTypeName": "Ghost", "chaosEquivalent": 0}]}
        assert parse_stash_currency_overview(payload, ItemClass.CURRENCY) == []


class TestMergeSpread:
    def test_grafts_bid_and_ask_onto_exchange_lines(self, load_fixture):
        exchange = parse_exchange_overview(
            load_fixture("ninja_Currency_exchange.json"), ItemClass.CURRENCY
        )
        stash = parse_stash_currency_overview(
            load_fixture("ninja_Currency_stash.json"), ItemClass.CURRENCY
        )
        merged = merge_spread(exchange, stash)
        with_spread = [line for line in merged if line.paper_spread_pct is not None]
        assert with_spread, "expected at least one merged spread from live data"
        # Volume and trade id must survive the merge: they come from exchange.
        assert all(line.trade_id for line in merged)
        assert any(line.volume_chaos > 0 for line in with_spread)

    def test_refuses_to_merge_when_the_sources_disagree_on_price(self):
        """Observed live: Simulacrum at 47c on exchange and 4.4c on stash.

        Those are not the same market, and splicing them invents a margin.
        """
        exchange = parse_exchange_overview(
            {"lines": [{"id": "simulacrum", "primaryValue": 47.25,
                        "volumePrimaryValue": 127588}],
             "items": [{"id": "simulacrum", "name": "Simulacrum"}]},
            ItemClass.FRAGMENT,
        )
        stash = parse_stash_currency_overview(
            {"lines": [{"currencyTypeName": "Simulacrum", "chaosEquivalent": 4.4,
                        "pay": {"value": 0.2, "count": 40, "listing_count": 40,
                                "data_point_count": 8},
                        "receive": {"value": 4.4, "count": 195, "listing_count": 465,
                                    "data_point_count": 8}}]},
            ItemClass.FRAGMENT,
        )
        assert stash[0].paper_spread_pct is not None  # the stash line itself is fine
        (merged,) = merge_spread(exchange, stash)
        assert merged.paper_spread_pct is None
        assert merged.chaos_value == pytest.approx(47.25)

    def test_merges_when_the_sources_broadly_agree(self):
        exchange = parse_exchange_overview(
            {"lines": [{"id": "divine", "primaryValue": 202.1,
                        "volumePrimaryValue": 2e7}],
             "items": [{"id": "divine", "name": "Divine Orb"}]},
            ItemClass.CURRENCY,
        )
        stash = parse_stash_currency_overview(
            {"lines": [{"currencyTypeName": "Divine Orb", "chaosEquivalent": 183.6,
                        "pay": {"value": 0.005341, "count": 80, "listing_count": 168,
                                "data_point_count": 8},
                        "receive": {"value": 175.0, "count": 34, "listing_count": 60,
                                    "data_point_count": 8}}]},
            ItemClass.CURRENCY,
        )
        (merged,) = merge_spread(exchange, stash)
        assert merged.paper_spread_pct == pytest.approx((187.2 - 175.0) / 175.0, rel=1e-2)

    def test_exchange_lines_without_a_counterpart_are_kept(self):
        exchange = parse_exchange_overview(
            {"lines": [{"id": "solo", "primaryValue": 5.0, "volumePrimaryValue": 99999}],
             "items": [{"id": "solo", "name": "Solo Orb"}]},
            ItemClass.CURRENCY,
        )
        merged = merge_spread(exchange, [])
        assert len(merged) == 1
        assert merged[0].ask_chaos is None

    def test_volume_rescues_a_line_the_stash_side_thinks_is_thin(self):
        exchange = parse_exchange_overview(
            {"lines": [{"id": "busy", "primaryValue": 5.0, "volumePrimaryValue": 500_000}],
             "items": [{"id": "busy", "name": "Busy Orb"}]},
            ItemClass.CURRENCY,
        )
        stash = parse_stash_currency_overview(
            {"lines": [{"currencyTypeName": "Busy Orb", "chaosEquivalent": 5.0,
                        "pay": {"value": 0.19, "listing_count": 1, "data_point_count": 1},
                        "receive": {"value": 5.0, "listing_count": 1, "data_point_count": 1}}]},
            ItemClass.CURRENCY,
        )
        assert stash[0].low_confidence is True
        merged = merge_spread(exchange, stash)
        assert merged[0].low_confidence is False


class TestLeagues:
    def test_parses_the_live_league_list(self, load_fixture):
        leagues = parse_leagues(load_fixture("ninja_leagues.json"))
        assert leagues
        names = [league.name for league in leagues]
        assert "Standard" in names
        assert next(x for x in leagues if x.name == "Standard").is_permanent

    def test_tolerates_the_older_wrapped_shape(self):
        payload = {"economyLeagues": [{"name": "Settlers", "displayName": "Settlers"}]}
        assert [x.name for x in parse_leagues(payload)] == ["Settlers"]

    def test_deduplicates(self):
        assert len(parse_leagues([{"name": "A"}, {"name": "A"}])) == 1


class TestNinjaClientHttp:
    async def test_requests_the_current_api_paths(self, settings):
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200, json={"lines": [], "items": []})

        client = NinjaClient(
            settings,
            httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                base_url="https://poe.ninja/poe1/api/economy",
            ),
        )
        await client.get_overview("Allflame", ItemClass.SCARAB)
        assert seen == ["/poe1/api/economy/exchange/current/overview"]

        seen.clear()
        await client.get_overview("Allflame", ItemClass.CURRENCY)
        assert seen == [
            "/poe1/api/economy/exchange/current/overview",
            "/poe1/api/economy/stash/current/currency/overview",
        ]
        await client.aclose()

    async def test_a_missing_spread_is_not_fatal(self, settings, monkeypatch):
        """Losing the stash endpoint costs precision, not correctness."""
        import poeflip.clients.ninja as ninja_module

        monkeypatch.setattr(ninja_module, "BACKOFF_SECONDS", (0.0,))

        def handler(request: httpx.Request) -> httpx.Response:
            if "stash" in request.url.path:
                return httpx.Response(500)
            return httpx.Response(
                200,
                json={
                    "lines": [{"id": "divine", "primaryValue": 200.0, "volumePrimaryValue": 1e7}],
                    "items": [{"id": "divine", "name": "Divine Orb"}],
                },
            )

        client = NinjaClient(
            settings,
            httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                base_url="https://poe.ninja/poe1/api/economy",
            ),
        )
        lines = await client.get_overview("Allflame", ItemClass.CURRENCY)
        assert [line.name for line in lines] == ["Divine Orb"]
        assert lines[0].ask_chaos is None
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
                transport=httpx.MockTransport(handler),
                base_url="https://poe.ninja/poe1/api/economy",
            ),
        )
        with pytest.raises(NinjaError):
            await client.get_leagues()
        assert len(calls) == 3
        await client.aclose()
