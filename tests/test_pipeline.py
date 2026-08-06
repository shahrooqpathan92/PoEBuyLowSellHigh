from __future__ import annotations

import time

import pytest

from poeflip.clients.fixtures import FixtureNinjaClient, FixtureTradeClient
from poeflip.config import Settings
from poeflip.models import ItemClass, LiveMarket, LiveSide, PolicyState
from poeflip.pipeline import Pipeline
from poeflip.store import MarketStore
from poeflip.clients.trade import TradeError

from .conftest import BUSY_ID, DIVINE_CHAOS, FIXTURE_LEAGUE, QUIET_ID
from .test_scoring import side


def build(settings: Settings, trade=None) -> tuple[Pipeline, MarketStore]:
    store = MarketStore()
    pipeline = Pipeline(
        settings,
        FixtureNinjaClient(settings.fixtures_dir),
        trade or FixtureTradeClient(settings.fixtures_dir),
        store,
        FIXTURE_LEAGUE,
    )
    return pipeline, store


class RecordingTradeClient:
    """A trade client that records lookups and can be told to fail."""

    def __init__(self, fixtures_dir, fail: bool = False) -> None:
        self._inner = FixtureTradeClient(fixtures_dir)
        self.calls: list[str] = []
        self.fail = fail

    async def get_static_ids(self) -> dict[str, str]:
        return await self._inner.get_static_ids()

    async def fetch_book(self, league: str, trade_id: str) -> LiveMarket:
        self.calls.append(trade_id)
        if self.fail:
            raise TradeError("simulated outage")
        return await self._inner.fetch_book(league, trade_id)

    def rate_limit_snapshot(self) -> list[PolicyState]:
        return []

    async def aclose(self) -> None:
        return None


class TestScan:
    async def test_populates_the_store(self, settings):
        pipeline, store = build(settings)
        count = await pipeline.run_scan_once()
        assert count > 0
        assert len(await store.snapshot()) == count

    async def test_covers_every_configured_item_class(self, settings):
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        classes = {o.item_class for o in await store.snapshot()}
        assert {ItemClass.CURRENCY, ItemClass.SCARAB, ItemClass.ESSENCE, ItemClass.OIL} <= classes

    async def test_filters_out_dust(self, settings):
        pipeline, store = build(settings.model_copy(update={"min_unit_value": 0.5}))
        await pipeline.run_scan_once()
        names = {o.name for o in await store.snapshot()}
        # Alterations are 0.12c each: not worth a hideout warrior's attention.
        assert "Orb of Alteration" not in names
        assert "Divine Orb" in names

    async def test_respects_a_bankroll_ceiling(self, settings):
        pipeline, store = build(settings.model_copy(update={"max_unit_value": 50.0}))
        await pipeline.run_scan_once()
        assert all(o.chaos_value <= 50.0 for o in await store.snapshot())

    async def test_records_the_divine_rate(self, settings):
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        status = await store.status()
        assert status.divine_chaos_rate == pytest.approx(DIVINE_CHAOS)
        assert status.ninja_ok is True

    async def test_every_row_carries_a_trade_id(self, settings):
        """The exchange endpoint's line id is the trade id, so nothing is unmapped."""
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        rows = await store.snapshot()
        assert rows
        assert all(o.trade_id for o in rows)
        assert {o.name: o.trade_id for o in rows}["Divine Orb"] == "divine"

    async def test_rescanning_keeps_existing_verification(self, settings):
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        await pipeline.verify_once()
        verified_before = {o.name for o in await store.snapshot() if o.verified}
        await pipeline.run_scan_once()
        verified_after = {o.name for o in await store.snapshot() if o.verified}
        assert verified_before and verified_before <= verified_after


class TestVerifyQueue:
    async def test_queue_is_limited_to_top_n(self, settings):
        pipeline, _ = build(settings.model_copy(update={"top_n": 5}))
        await pipeline.run_scan_once()
        assert len(pipeline._queue) == 5

    async def test_queue_is_ordered_by_priority(self, settings):
        pipeline, _ = build(settings)
        await pipeline.run_scan_once()
        priorities = [pipeline._opportunities[k].priority for k in pipeline._queue]
        assert priorities == sorted(priorities, reverse=True)

    async def test_queue_excludes_items_without_a_trade_id(self, settings):
        pipeline, _ = build(settings)
        await pipeline.run_scan_once()
        assert all(pipeline._opportunities[k].trade_id for k in pipeline._queue)


class TestVerification:
    async def test_verifies_the_highest_priority_item_first(self, settings):
        trade = RecordingTradeClient(settings.fixtures_dir)
        pipeline, _ = build(settings, trade)
        await pipeline.run_scan_once()
        expected = pipeline._opportunities[pipeline._queue[0]].trade_id
        await pipeline.verify_once()
        assert trade.calls == [expected]

    async def test_marks_rows_verified(self, settings):
        pipeline, store = build(settings.model_copy(update={"top_n": 3}))
        await pipeline.run_scan_once()
        while await pipeline.verify_once():
            pass
        verified = [o for o in await store.snapshot() if o.verified]
        assert len(verified) == 3
        assert all(o.verified_at for o in verified)

    async def test_reports_idle_once_everything_is_fresh(self, settings):
        pipeline, _ = build(settings.model_copy(update={"top_n": 2}))
        await pipeline.run_scan_once()
        assert await pipeline.verify_once() is True
        assert await pipeline.verify_once() is True
        assert await pipeline.verify_once() is False

    async def test_reverifies_once_data_goes_stale(self, settings):
        pipeline, _ = build(settings.model_copy(update={"top_n": 1, "verify_stale": 600.0}))
        await pipeline.run_scan_once()
        await pipeline.verify_once()
        assert await pipeline.verify_once() is False

        key = pipeline._queue[0]
        pipeline._markets[key].fetched_at = time.time() - 601.0
        assert await pipeline.verify_once() is True

    async def test_a_failure_is_recorded_and_backed_off(self, settings):
        trade = RecordingTradeClient(settings.fixtures_dir, fail=True)
        pipeline, store = build(settings.model_copy(update={"top_n": 1}), trade)
        await pipeline.run_scan_once()

        assert await pipeline.verify_once() is True
        row = next(o for o in await store.snapshot() if o.key == pipeline._queue[0])
        assert any("live lookup failed" in note for note in row.notes)

        # The failing item is not retried immediately.
        assert await pipeline.verify_once() is False
        assert len(trade.calls) == 1

    async def test_a_scan_failure_does_not_crash_the_loop(self, settings):
        class BrokenNinja:
            async def get_leagues(self):
                return []

            async def get_overview(self, league, item_class):
                raise RuntimeError("poe.ninja is down")

            async def aclose(self):
                return None

        store = MarketStore()
        pipeline = Pipeline(
            settings, BrokenNinja(), FixtureTradeClient(settings.fixtures_dir), store, FIXTURE_LEAGUE
        )
        assert await pipeline.run_scan_once() == 0
        status = await store.status()
        assert status.ninja_ok is False
        assert status.errors


class TestStore:
    async def test_retain_drops_items_that_left_the_market(self, settings):
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        await store.retain({"Currency:Divine Orb"})
        assert [o.name for o in await store.snapshot()] == ["Divine Orb"]

    async def test_snapshot_is_a_copy(self, settings):
        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        snapshot = await store.snapshot()
        snapshot[0].name = "mutated"
        assert (await store.snapshot())[0].name != "mutated"

    async def test_as_json_is_serialisable(self, settings):
        import json

        pipeline, store = build(settings)
        await pipeline.run_scan_once()
        payload = await store.as_json()
        assert json.dumps(payload)
        assert payload["league"] == FIXTURE_LEAGUE
        assert payload["count"] == len(payload["items"])


class TestFixtureTradeClient:
    async def test_uses_a_captured_book_when_one_exists(self, settings):
        client = FixtureTradeClient(settings.fixtures_dir)
        market = await client.fetch_book(FIXTURE_LEAGUE, "divine")
        assert market.ask.best_price == pytest.approx(179.0)
        assert market.bid.best_price == pytest.approx(177.0)

    async def test_synthesises_a_book_around_the_known_price(self, settings):
        client = FixtureTradeClient(settings.fixtures_dir)
        market = await client.fetch_book(FIXTURE_LEAGUE, "divine")
        assert market.ask.best_price > market.bid.best_price
        # The synthetic book must straddle the price the scan reported, or the
        # agreement component would flag every mock row as drifting.
        assert 0.75 * DIVINE_CHAOS < market.ask.best_price < 1.25 * DIVINE_CHAOS

    async def test_thin_items_get_wider_books_than_busy_ones(self, settings):
        client = FixtureTradeClient(settings.fixtures_dir)
        thin = await client.fetch_book(FIXTURE_LEAGUE, QUIET_ID)
        busy = await client.fetch_book(FIXTURE_LEAGUE, BUSY_ID)

        def spread(market: LiveMarket) -> float:
            return (market.ask.best_price - market.bid.best_price) / market.bid.best_price

        assert spread(thin) > spread(busy)


def test_side_helper_builds_a_usable_book():
    """Guard the shared test helper imported by the pipeline tests."""
    book = side([(1.0, 2.0)])
    assert isinstance(book, LiveSide)
    assert book.best_price == 1.0
