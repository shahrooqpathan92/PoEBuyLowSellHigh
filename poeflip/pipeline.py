"""The two-tier scan/verify orchestration.

Tier one sweeps poe.ninja for everything and nominates candidates. Tier two
spends the scarce trade-API budget on the handful of candidates that look worth
the request, and keeps re-checking them so the numbers on screen stay live.
"""

from __future__ import annotations

import asyncio
import logging
import time

from .clients.base import NinjaClientProto, TradeClientProto
from .config import Settings
from .models import ItemClass, LiveMarket, NinjaLine, Opportunity
from .scoring import candidate_priority, score_opportunity
from .static_data import TradeIdMapper
from .store import MarketStore

log = logging.getLogger(__name__)

# How long to leave a failing item alone before trying it again.
FAILURE_BACKOFF = 300.0
MAX_CONCURRENT_SCANS = 4


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        ninja: NinjaClientProto,
        trade: TradeClientProto,
        store: MarketStore,
        league: str,
    ) -> None:
        self._settings = settings
        self._ninja = ninja
        self._trade = trade
        self._store = store
        self._league = league
        self._mapper = TradeIdMapper()
        self._mapper_loaded = False
        self._lines: dict[str, NinjaLine] = {}
        self._markets: dict[str, LiveMarket] = {}
        self._opportunities: dict[str, Opportunity] = {}
        self._queue: list[str] = []
        self._failures: dict[str, float] = {}

    @property
    def league(self) -> str:
        return self._league

    async def _ensure_mapper(self) -> None:
        if self._mapper_loaded:
            return
        try:
            self._mapper.update(await self._trade.get_static_ids())
        except Exception as exc:  # static data is a nicety, not a prerequisite
            log.warning("could not load trade static data: %s", exc)
        else:
            self._mapper_loaded = True

    def _within_price_band(self, line: NinjaLine) -> bool:
        if line.chaos_value < self._settings.min_unit_value:
            return False
        cap = self._settings.max_unit_value
        return cap is None or line.chaos_value <= cap

    async def _fetch_class(self, item_class: ItemClass, sem: asyncio.Semaphore) -> list[NinjaLine]:
        async with sem:
            try:
                return await self._ninja.get_overview(self._league, item_class)
            except Exception as exc:
                log.warning("scan failed for %s: %s", item_class.value, exc)
                return []

    async def run_scan_once(self) -> int:
        """One full poe.ninja sweep. Returns the number of items kept."""
        await self._ensure_mapper()
        sem = asyncio.Semaphore(MAX_CONCURRENT_SCANS)
        results = await asyncio.gather(
            *(self._fetch_class(c, sem) for c in self._settings.item_classes)
        )

        now = time.time()
        errors: list[str] = []
        divine_rate: float | None = None
        kept: dict[str, NinjaLine] = {}

        for lines in results:
            for line in lines:
                if line.name == "Divine Orb":
                    divine_rate = line.chaos_value
                if not self._within_price_band(line):
                    continue
                kept[f"{line.item_class.value}:{line.name}"] = line

        if not kept:
            errors.append("poe.ninja scan returned no usable data")

        self._lines = kept
        opportunities: list[Opportunity] = []
        for key, line in kept.items():
            opportunity = self._opportunities.get(key)
            trade_id = self._mapper.resolve(line.name, line.trade_id)
            if opportunity is None:
                opportunity = Opportunity(
                    name=line.name,
                    item_class=line.item_class,
                    chaos_value=line.chaos_value,
                    icon=line.icon,
                    details_id=line.details_id,
                )
                self._opportunities[key] = opportunity
            opportunity.chaos_value = line.chaos_value
            opportunity.icon = line.icon or opportunity.icon
            opportunity.trade_id = trade_id
            opportunity.priority = candidate_priority(line)
            score_opportunity(opportunity, line, self._markets.get(key), self._settings, now)
            opportunities.append(opportunity)

        for stale_key in set(self._opportunities) - set(kept):
            self._opportunities.pop(stale_key, None)
            self._markets.pop(stale_key, None)

        await self._store.put_many(opportunities)
        await self._store.retain(set(kept))
        self._rebuild_queue()
        await self._store.update_status(
            league=self._league,
            ninja_ok=bool(kept),
            last_ninja_scan=now,
            scanned_items=len(kept),
            divine_chaos_rate=divine_rate,
            verify_queue_depth=len(self._queue),
            verified_count=sum(1 for o in self._opportunities.values() if o.verified),
            errors=errors,
            mock=self._settings.mock,
        )
        return len(kept)

    def _rebuild_queue(self) -> None:
        """Pick the items worth spending trade-API requests on."""
        verifiable = [
            (key, o) for key, o in self._opportunities.items() if o.trade_id
        ]
        verifiable.sort(key=lambda kv: kv[1].priority, reverse=True)
        self._queue = [key for key, _ in verifiable[: self._settings.top_n]]

    def _next_verify_key(self, now: float) -> str | None:
        """Highest-priority queued item that is missing or stale, if any."""
        for key in self._queue:
            if self._failures.get(key, 0.0) > now:
                continue
            market = self._markets.get(key)
            if market is None or (now - market.fetched_at) >= self._settings.verify_stale:
                return key
        return None

    async def verify_once(self) -> bool:
        """Verify one item against the live book. Returns False when idle."""
        now = time.time()
        key = self._next_verify_key(now)
        if key is None:
            return False
        opportunity = self._opportunities.get(key)
        line = self._lines.get(key)
        if opportunity is None or line is None or not opportunity.trade_id:
            if key in self._queue:
                self._queue.remove(key)
            return False

        try:
            market = await self._trade.fetch_book(self._league, opportunity.trade_id)
        except Exception as exc:
            log.warning("verification failed for %s: %s", opportunity.name, exc)
            self._failures[key] = now + FAILURE_BACKOFF
            opportunity.notes = [*opportunity.notes, f"live lookup failed: {exc}"]
            await self._store.put_many([opportunity])
            return True

        self._failures.pop(key, None)
        self._markets[key] = market
        score_opportunity(opportunity, line, market, self._settings, time.time())
        await self._store.put_many([opportunity])
        await self._store.update_status(
            verified_count=sum(1 for o in self._opportunities.values() if o.verified),
            verify_queue_depth=len(self._queue),
            rate_limit=self._trade.rate_limit_snapshot(),
        )
        return True

    async def scan_loop(self) -> None:
        while True:
            try:
                await self.run_scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scan loop iteration failed")
            await asyncio.sleep(self._settings.ninja_interval)

    async def verify_loop(self) -> None:
        while True:
            try:
                did_work = await self.verify_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("verify loop iteration failed")
                did_work = False
            if not did_work:
                await asyncio.sleep(self._settings.verify_idle_sleep)
