"""Offline stand-ins for both APIs.

``--mock`` runs the whole pipeline against these so the dashboard can be
developed and demonstrated without a network connection or a rate-limit budget.
Books that aren't captured as fixtures are synthesized deterministically from
the item's own price and listing count, which gives a market with the same
*shape* as a real one: thickly-listed items come out tight and liquid, thinly
listed ones come out wide and risky.
"""

from __future__ import annotations

import json
import random
import time
import zlib
from pathlib import Path
from typing import Any

from ..models import ExchangeOffer, ItemClass, League, LiveMarket, LiveSide, NinjaLine, PolicyState
from ..static_data import normalize_name, parse_static_payload
from .ninja import parse_currency_overview, parse_item_overview, parse_leagues
from .trade import ASK, BID, parse_exchange_side


def _load(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    with path.open() as fh:
        return json.load(fh)


class FixtureNinjaClient:
    """Serves poe.ninja responses from ``fixtures/``."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._dir = Path(fixtures_dir)

    async def get_leagues(self) -> list[League]:
        payload = _load(self._dir / "getindexstate.json")
        return parse_leagues(payload or {})

    async def get_overview(self, league: str, item_class: ItemClass) -> list[NinjaLine]:
        stem = f"{item_class.endpoint.value}_{item_class.value}.json"
        payload = _load(self._dir / stem)
        if payload is None:
            return []
        if item_class.two_sided:
            return parse_currency_overview(payload, item_class)
        return parse_item_overview(payload, item_class)

    async def aclose(self) -> None:
        return None


class FixtureTradeClient:
    """Serves exchange books from fixtures, synthesizing the rest."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._dir = Path(fixtures_dir)
        self._tick = 0
        self._prices: dict[str, tuple[float, int]] = {}
        self._load_price_hints()

    def _load_price_hints(self) -> None:
        """Learn each trade id's price and listing count from the ninja fixtures.

        Synthesized books need to agree with the prices the scan already
        reported, otherwise the agreement component of the score would flag
        every mock row as drifting.
        """
        static = _load(self._dir / "trade_data_static.json") or {}
        name_to_id = parse_static_payload(static)
        for item_class in ItemClass:
            stem = f"{item_class.endpoint.value}_{item_class.value}.json"
            payload = _load(self._dir / stem)
            if payload is None:
                continue
            lines = (
                parse_currency_overview(payload, item_class)
                if item_class.two_sided
                else parse_item_overview(payload, item_class)
            )
            for line in lines:
                trade_id = line.trade_id or name_to_id.get(normalize_name(line.name))
                if trade_id:
                    self._prices[trade_id] = (line.chaos_value, line.sample_count)

    async def get_static_ids(self) -> dict[str, str]:
        return parse_static_payload(_load(self._dir / "trade_data_static.json") or {})

    async def fetch_book(self, league: str, trade_id: str) -> LiveMarket:
        self._tick += 1
        ask_payload = _load(self._dir / f"exchange_buy_{trade_id}.json")
        bid_payload = _load(self._dir / f"exchange_sell_{trade_id}.json")
        if ask_payload is not None and bid_payload is not None:
            return LiveMarket(
                ask=parse_exchange_side(ask_payload, ASK),
                bid=parse_exchange_side(bid_payload, BID),
                fetched_at=time.time(),
            )
        return self._synthesize(trade_id)

    def _synthesize(self, trade_id: str) -> LiveMarket:
        mid, samples = self._prices.get(trade_id, (10.0, 40))
        # Seed from the item so a given item keeps its character between
        # refreshes, and from the tick so prices still visibly move.
        seed = zlib.crc32(trade_id.encode()) ^ (self._tick // 3)
        rng = random.Random(seed)

        # Thinly-listed items trade wide; heavily-listed ones trade tight.
        spread = min(0.45, max(0.02, 1.2 / max(samples, 1) ** 0.5))
        spread *= rng.uniform(0.85, 1.15)
        drift = rng.uniform(-0.02, 0.02)
        centre = mid * (1.0 + drift)

        ask_count = max(1, min(30, int(samples**0.5 * rng.uniform(0.8, 1.4))))
        bid_count = max(0, min(25, int(ask_count * rng.uniform(0.35, 1.1))))

        def build(count: int, best: float, step_sign: float) -> LiveSide:
            offers: list[ExchangeOffer] = []
            price = best
            for i in range(count):
                price *= 1.0 + step_sign * rng.uniform(0.004, 0.03)
                stock = max(1.0, round(rng.expovariate(1 / 8.0) + 1, 2)) * max(
                    1.0, 40.0 / max(centre, 1.0)
                )
                offers.append(
                    ExchangeOffer(
                        price_chaos=round(price, 4),
                        stock_units=round(stock, 2),
                        account=f"MockTrader{i:02d}",
                        whisper=f"@MockTrader{i:02d} mock listing",
                    )
                )
            offers.sort(key=lambda o: o.price_chaos, reverse=step_sign < 0)
            return LiveSide(offers=offers, listing_total=count)

        ask = build(ask_count, centre * (1.0 + spread / 2.0), +1.0)
        bid = build(bid_count, centre * (1.0 - spread / 2.0), -1.0)
        return LiveMarket(ask=ask, bid=bid, fetched_at=time.time())

    def rate_limit_snapshot(self) -> list[PolicyState]:
        return [PolicyState(name="mock", hits=0, max_hits=1, window_s=1)]

    async def aclose(self) -> None:
        return None
