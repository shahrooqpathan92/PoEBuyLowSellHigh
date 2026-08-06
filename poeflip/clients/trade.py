"""Official bulk-exchange client: the part that checks whether a flip is real.

poe.ninja tells you what an item is worth on average. This tells you who is
actually standing there right now with orbs in hand, which is the only thing
that answers "does it really sell?".
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings
from ..models import ExchangeOffer, LiveMarket, LiveSide, PolicyState
from ..ratelimit import AdaptiveRateLimiter
from ..static_data import parse_static_payload

log = logging.getLogger(__name__)

TRADE_BASE = "https://www.pathofexile.com"
STATIC_PATH = "/api/trade/data/static"
EXCHANGE_PATH = "/api/trade/exchange/{league}"
STATIC_CACHE_TTL = 24 * 3600
MAX_ATTEMPTS = 3

# The exchange endpoint returns listings in server order; we re-sort locally so
# "best" always means best for us regardless of what the API decided.
ASK = "ask"
BID = "bid"


class TradeError(RuntimeError):
    pass


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_exchange_side(payload: dict[str, Any], direction: str) -> LiveSide:
    """Turn one exchange response into a price-sorted book side.

    Both directions quote a ratio of two stacks rather than a unit price, so
    everything is divided out to chaos-per-single-unit here. Getting this
    backwards would invert every margin in the app, hence the explicit
    ``direction``.
    """
    offers: list[ExchangeOffer] = []
    results = payload.get("result") or {}
    if isinstance(results, list):  # some responses use a list envelope
        entries = [r for r in results if isinstance(r, dict)]
    else:
        entries = [v for v in results.values() if isinstance(v, dict)]

    for entry in entries:
        listing = entry.get("listing") or {}
        account = ((listing.get("account") or {}).get("name")) or ""
        for offer in listing.get("offers") or []:
            item = offer.get("item") or {}
            exchange = offer.get("exchange") or {}
            item_amount = _num(item.get("amount"))
            exchange_amount = _num(exchange.get("amount"))
            stock = _num(item.get("stock"))
            if item_amount <= 0 or exchange_amount <= 0:
                continue

            if direction == ASK:
                # They hold the item and want chaos: we pay chaos to acquire it.
                price = exchange_amount / item_amount
                units = stock
            else:
                # They hold chaos and want the item: we hand over items for chaos.
                price = item_amount / exchange_amount
                units = stock * exchange_amount / item_amount
            if price <= 0 or units <= 0:
                continue
            offers.append(
                ExchangeOffer(
                    price_chaos=price,
                    stock_units=units,
                    account=str(account),
                    whisper=str(offer.get("whisper") or listing.get("whisper") or ""),
                )
            )

    # Cheapest first when buying, richest first when selling.
    offers.sort(key=lambda o: o.price_chaos, reverse=(direction == BID))
    total = int(_num(payload.get("total")) or len(offers))
    return LiveSide(offers=offers, listing_total=max(total, len(offers)))


class TradeClient:
    """Rate-limited client for the official bulk exchange."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
        limiter: AdaptiveRateLimiter | None = None,
    ) -> None:
        self._settings = settings
        headers = {
            "User-Agent": settings.trade_user_agent,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if settings.poesessid:
            headers["Cookie"] = f"POESESSID={settings.poesessid}"
        self._client = client or httpx.AsyncClient(
            base_url=TRADE_BASE,
            timeout=httpx.Timeout(25.0),
            headers=headers,
            follow_redirects=True,
        )
        self._limiter = limiter or AdaptiveRateLimiter(
            safety_factor=settings.safety_factor,
            cold_start_interval=settings.cold_start_interval,
        )
        self._static_cache: dict[str, str] | None = None

    @property
    def limiter(self) -> AdaptiveRateLimiter:
        return self._limiter

    def rate_limit_snapshot(self) -> list[PolicyState]:
        return self._limiter.snapshot()

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        for attempt in range(MAX_ATTEMPTS):
            await self._limiter.acquire()
            response = await self._client.request(method, path, **kwargs)
            self._limiter.observe(response.headers)
            if response.status_code == 429:
                retry_after = _num(response.headers.get("Retry-After")) or 60.0
                self._limiter.restrict(retry_after)
                continue
            if response.status_code >= 400:
                raise TradeError(f"HTTP {response.status_code} for {path}: {response.text[:200]}")
            return response.json()
        raise TradeError(f"rate limited repeatedly on {path}")

    async def get_static_ids(self) -> dict[str, str]:
        """Fetch (and cache for a day) the name -> trade id table."""
        if self._static_cache is not None:
            return self._static_cache

        cache_file = self._settings.cache_dir / "trade_static.json"
        if cache_file.is_file() and (time.time() - cache_file.stat().st_mtime) < STATIC_CACHE_TTL:
            try:
                self._static_cache = json.loads(cache_file.read_text())
                return self._static_cache
            except (OSError, json.JSONDecodeError):
                log.warning("ignoring unreadable static-data cache at %s", cache_file)

        payload = await self._request("GET", STATIC_PATH)
        mapping = parse_static_payload(payload)
        self._static_cache = mapping
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(mapping))
        except OSError as exc:
            log.warning("could not write static-data cache: %s", exc)
        return mapping

    async def fetch_book(self, league: str, trade_id: str) -> LiveMarket:
        """Fetch both sides of the book for one item (two requests)."""
        path = EXCHANGE_PATH.format(league=quote(league, safe=""))
        ask_payload = await self._request(
            "POST", path, json=self._query(have="chaos", want=trade_id)
        )
        bid_payload = await self._request(
            "POST", path, json=self._query(have=trade_id, want="chaos")
        )
        return LiveMarket(
            ask=parse_exchange_side(ask_payload, ASK),
            bid=parse_exchange_side(bid_payload, BID),
            fetched_at=time.time(),
        )

    @staticmethod
    def _query(have: str, want: str) -> dict[str, Any]:
        return {
            "query": {
                "status": {"option": "online"},
                "have": [have],
                "want": [want],
            },
            "sort": {"have": "asc"},
            "engine": "new",
        }

    async def aclose(self) -> None:
        await self._client.aclose()
