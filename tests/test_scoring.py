from __future__ import annotations

import pytest

from poeflip.clients.trade import ASK, BID, parse_exchange_side
from poeflip.config import Settings
from poeflip.models import ExchangeOffer, ItemClass, LiveMarket, LiveSide, NinjaLine, Opportunity
from poeflip.scoring import (
    candidate_priority,
    drop_bait,
    effective_side,
    grade_for,
    score_opportunity,
)

NOW = 1_700_000_000.0


def side(pairs: list[tuple[float, float]], total: int | None = None) -> LiveSide:
    """Build a book side from (price, stock) pairs, already in best-first order."""
    offers = [ExchangeOffer(price_chaos=p, stock_units=s) for p, s in pairs]
    return LiveSide(offers=offers, listing_total=total if total is not None else len(offers))


def line(**kwargs) -> NinjaLine:
    defaults = dict(
        name="Test Item",
        item_class=ItemClass.SCARAB,
        chaos_value=100.0,
        listing_count=200,
        spark_change=0.0,
        low_confidence=False,
    )
    defaults.update(kwargs)
    return NinjaLine(**defaults)


def score(market: LiveMarket | None, ninja_line: NinjaLine, **overrides) -> Opportunity:
    settings = Settings(mock=True, **overrides)
    opportunity = Opportunity(
        name=ninja_line.name,
        item_class=ninja_line.item_class,
        chaos_value=ninja_line.chaos_value,
        trade_id="test-item",
    )
    score_opportunity(opportunity, ninja_line, market, settings, NOW)
    return opportunity


class TestDropBait:
    def test_removes_an_impossibly_cheap_ask(self):
        offers = side([(5, 1), (95, 4), (98, 6), (100, 10), (101, 8), (103, 12), (105, 20)]).offers
        kept = drop_bait(offers, ASK, 0.25)
        assert [o.price_chaos for o in kept] == [95, 98, 100, 101, 103, 105]

    def test_removes_an_impossibly_rich_bid(self):
        offers = side([(500, 1), (105, 4), (103, 6), (101, 10), (100, 8), (98, 12), (95, 20)]).offers
        kept = drop_bait(offers, BID, 0.25)
        assert 500 not in [o.price_chaos for o in kept]

    def test_keeps_merely_good_offers(self):
        offers = side([(90, 1), (95, 4), (98, 6), (100, 10), (101, 8)]).offers
        assert len(drop_bait(offers, ASK, 0.25)) == 5

    def test_leaves_small_books_alone(self):
        """Under five listings there is no stable middle of the book to compare to."""
        offers = side([(5, 1), (100, 4), (101, 4), (102, 4)]).offers
        assert len(drop_bait(offers, ASK, 0.25)) == 4

    def test_an_outlier_never_becomes_its_own_reference(self):
        """The naive version discarded the genuine offers and kept the outlier."""
        offers = side([(100, 5), (105, 5), (109, 5), (200, 99)]).offers
        assert [o.price_chaos for o in drop_bait(offers, ASK, 0.25)] == [100, 105, 109, 200]

    def test_works_on_the_bait_fixture(self, load_fixture):
        parsed = parse_exchange_side(load_fixture("exchange_bait.json"), ASK)
        kept = drop_bait(parsed.offers, ASK, 0.25)
        assert parsed.offers[0].price_chaos == 5.0
        assert kept[0].price_chaos == 95.0


class TestEffectiveSide:
    def test_skips_two_top_offers_on_a_deep_book(self):
        book = side([(10, 100), (11, 100), (12, 100), (13, 100), (14, 100), (15, 100)])
        estimate = effective_side(book, ASK, budget_chaos=12.0, skip_top=2)
        assert estimate.skipped == 2
        assert estimate.price == pytest.approx(12.0)

    def test_skips_one_on_a_shallow_book(self):
        book = side([(10, 100), (11, 100), (12, 100)])
        assert effective_side(book, ASK, 11.0, skip_top=2).skipped == 1

    def test_skips_none_on_a_two_listing_book(self):
        book = side([(10, 100), (11, 100)])
        estimate = effective_side(book, ASK, 10.0, skip_top=2)
        assert estimate.skipped == 0
        assert estimate.price == pytest.approx(10.0)

    def test_averages_across_offers_when_the_budget_is_large(self):
        book = side([(10, 1), (20, 1), (30, 1)])
        estimate = effective_side(book, ASK, budget_chaos=60.0, skip_top=0)
        assert estimate.fill_units == pytest.approx(3.0)
        assert estimate.price == pytest.approx(20.0)

    def test_stops_at_the_budget(self):
        book = side([(10, 100), (20, 100)])
        estimate = effective_side(book, ASK, budget_chaos=50.0, skip_top=0)
        assert estimate.fill_units == pytest.approx(5.0)
        assert estimate.price == pytest.approx(10.0)

    def test_best_price_ignores_bait_but_not_the_skipped_top(self):
        """Undercutting means beating the best real listing, skipped or not."""
        book = side([(1, 1), (95, 4), (98, 6), (100, 10), (101, 8), (103, 12), (105, 20)])
        estimate = effective_side(book, ASK, 200.0, skip_top=2, bait_deviation=0.25)
        assert estimate.best_price == pytest.approx(95.0)

    def test_depth_counts_units_near_the_best_price(self):
        book = side([(100, 5), (105, 5), (109, 5), (200, 99)])
        estimate = effective_side(book, ASK, 200.0, skip_top=0)
        assert estimate.depth_units == pytest.approx(15.0)

    def test_depth_on_the_bid_side_looks_downward(self):
        book = side([(100, 5), (95, 5), (91, 5), (40, 99)])
        estimate = effective_side(book, BID, 200.0, skip_top=0)
        assert estimate.depth_units == pytest.approx(15.0)

    def test_bait_removal_reduces_the_reported_total(self):
        book = side([(5, 1), (95, 4), (98, 6), (100, 10), (101, 8), (103, 2)], total=300)
        assert effective_side(book, ASK, 200.0).listing_total == 299

    def test_an_empty_book_yields_no_price(self):
        estimate = effective_side(LiveSide(), ASK, 200.0)
        assert estimate.price is None
        assert estimate.fill_units == 0.0
        assert estimate.best_price is None


class TestCandidatePriority:
    def test_wider_spread_ranks_higher(self):
        narrow = line(ask_chaos=102, bid_chaos=100, listing_count=100)
        wide = line(ask_chaos=130, bid_chaos=100, listing_count=100)
        assert candidate_priority(wide) > candidate_priority(narrow)

    def test_more_volume_ranks_higher_at_equal_spread(self):
        quiet = line(ask_chaos=110, bid_chaos=100, listing_count=10)
        busy = line(ask_chaos=110, bid_chaos=100, listing_count=1000)
        assert candidate_priority(busy) > candidate_priority(quiet)

    def test_single_priced_items_get_a_pessimistic_spread_proxy(self):
        thin = line(listing_count=4)
        thick = line(listing_count=900)
        # Both are ranked, but the proxy assumes thin markets trade wider.
        assert candidate_priority(thin) > 0
        assert candidate_priority(thick) > 0

    def test_never_returns_a_negative_priority(self):
        assert candidate_priority(line(listing_count=0)) >= 0


class TestGradeBoundaries:
    @pytest.mark.parametrize(
        "value,expected",
        [(100, "A"), (80, "A"), (79, "B"), (65, "B"), (64, "C"), (50, "C"), (49, "D"), (35, "D"), (34, "F"), (0, "F")],
    )
    def test_thresholds(self, value, expected):
        assert grade_for(value, Settings().scoring) == expected


class TestConfidence:
    def deep_market(self) -> LiveMarket:
        return LiveMarket(
            ask=side([(100, 50)] * 1 + [(101, 50), (102, 50)], total=40),
            bid=side([(97, 50), (96, 50), (95, 50)], total=40),
            fetched_at=NOW,
        )

    def test_a_deep_two_sided_market_scores_well(self):
        result = score(self.deep_market(), line())
        assert result.grade == "A"
        assert result.verified is True
        assert result.breakdown.caps == []

    def test_a_one_sided_market_is_capped_regardless_of_margin(self):
        """The whole point: a huge spread nobody will trade is not an opportunity."""
        market = LiveMarket(
            ask=side([(100, 5), (105, 5)], total=12),
            bid=side([(60, 2)], total=1),
            fetched_at=NOW,
        )
        result = score(market, line())
        assert result.patient_margin_pct > 50  # looks spectacular
        assert result.confidence <= 40  # and is graded accordingly
        assert "one-sided market: almost nobody is buying" in result.breakdown.caps

    def test_thin_demand_scores_below_deep_demand_at_a_better_margin(self):
        thin = LiveMarket(
            ask=side([(100, 2), (104, 2), (108, 2)], total=6),
            bid=side([(80, 1), (79, 1), (78, 1)], total=3),
            fetched_at=NOW,
        )
        deep = LiveMarket(
            ask=side([(100, 40), (101, 40), (102, 40)], total=60),
            bid=side([(96, 40), (95, 40), (94, 40)], total=60),
            fetched_at=NOW,
        )
        thin_result = score(thin, line())
        deep_result = score(deep, line())
        assert thin_result.patient_margin_pct > deep_result.patient_margin_pct
        assert thin_result.confidence < deep_result.confidence

    def test_an_empty_book_on_one_side_zeroes_the_score(self):
        market = LiveMarket(ask=side([(100, 10), (101, 10)], total=5), bid=LiveSide(), fetched_at=NOW)
        result = score(market, line())
        assert result.confidence == 0
        assert result.grade == "F"

    def test_stale_verification_is_capped(self):
        market = self.deep_market()
        market.fetched_at = NOW - 5000.0
        result = score(market, line(), verify_stale=600.0)
        assert "live data is stale" in result.breakdown.caps
        assert result.confidence <= 70

    def test_disagreement_with_ninja_lowers_the_score(self):
        agreeing = score(self.deep_market(), line(chaos_value=98.5))
        drifted = score(self.deep_market(), line(chaos_value=250.0))
        assert drifted.confidence < agreeing.confidence
        assert drifted.breakdown.components["agreement"] < 0.2

    def test_a_crashing_price_lowers_the_score(self):
        steady = score(self.deep_market(), line(spark_change=0.0))
        crashing = score(self.deep_market(), line(spark_change=-40.0))
        assert crashing.breakdown.components["trend"] == pytest.approx(0.2)
        assert crashing.confidence < steady.confidence

    def test_a_spiking_price_is_damped_but_not_condemned(self):
        spiking = score(self.deep_market(), line(spark_change=60.0))
        assert spiking.breakdown.components["trend"] == pytest.approx(0.7)

    def test_low_confidence_ninja_data_lowers_the_score(self):
        trusted = score(self.deep_market(), line(low_confidence=False, listing_count=200))
        sparse = score(self.deep_market(), line(low_confidence=True, listing_count=3))
        assert sparse.breakdown.components["data_quality"] == pytest.approx(0.3)
        assert sparse.confidence < trusted.confidence

    def test_a_wide_spread_is_not_penalised_when_the_book_is_deep(self):
        market = LiveMarket(
            ask=side([(140, 40), (142, 40), (145, 40)], total=40),
            bid=side([(100, 40), (99, 40), (98, 40)], total=40),
            fetched_at=NOW,
        )
        result = score(market, line(chaos_value=120))
        assert result.breakdown.components["spread_sanity"] == pytest.approx(1.0)


class TestMargins:
    def test_patient_margin_undercuts_both_sides(self):
        market = LiveMarket(
            ask=side([(110, 10), (111, 10), (112, 10)], total=20),
            bid=side([(100, 10), (99, 10), (98, 10)], total=20),
            fetched_at=NOW,
        )
        result = score(market, line(), undercut_pct=0.01)
        # Buy at 100 * 1.01 = 101, sell at 110 * 0.99 = 108.9.
        assert result.patient_margin_chaos == pytest.approx(7.9)
        assert result.patient_margin_pct == pytest.approx(7.82, rel=1e-2)

    def test_instant_margin_is_negative_on_a_tight_book(self):
        market = LiveMarket(
            ask=side([(101, 10), (102, 10), (103, 10)], total=20),
            bid=side([(100, 10), (99, 10), (98, 10)], total=20),
            fetched_at=NOW,
        )
        result = score(market, line())
        assert result.instant_margin_chaos < 0

    def test_bait_does_not_inflate_the_patient_margin(self):
        """A single absurd listing must not create a headline profit."""
        honest = LiveMarket(
            ask=side([(100, 10), (101, 10), (102, 10), (103, 10)], total=20),
            bid=side([(96, 10), (95, 10), (94, 10), (93, 10)], total=20),
            fetched_at=NOW,
        )
        with_bait = LiveMarket(
            ask=side([(100, 10), (101, 10), (102, 10), (103, 10)], total=20),
            bid=side([(400, 1), (96, 10), (95, 10), (94, 10), (93, 10)], total=21),
            fetched_at=NOW,
        )
        assert score(with_bait, line()).patient_margin_chaos == pytest.approx(
            score(honest, line()).patient_margin_chaos
        )


class TestUnverified:
    def test_paper_rows_are_capped_and_flagged(self):
        result = score(None, line(ask_chaos=110, bid_chaos=100, ask_count=200, bid_count=200))
        assert result.verified is False
        assert result.confidence <= 60
        assert "not yet verified against live listings" in result.breakdown.caps

    def test_paper_margin_comes_from_ninja(self):
        result = score(None, line(ask_chaos=110, bid_chaos=100), undercut_pct=0.01)
        assert result.buy_price == pytest.approx(110)
        assert result.sell_price == pytest.approx(100)
        assert result.patient_margin_chaos == pytest.approx(108.9 - 101.0)

    def test_single_priced_items_have_no_paper_margin(self):
        result = score(None, line())
        assert result.buy_price is None
        assert result.patient_margin_pct is None

    def test_items_without_a_trade_id_say_so(self):
        settings = Settings(mock=True)
        opportunity = Opportunity(name="X", item_class=ItemClass.SCARAB, chaos_value=10.0)
        score_opportunity(opportunity, line(), None, settings, NOW)
        assert "no trade id: cannot be verified live" in opportunity.notes
