"""poe.ninja client: the broad, cheap market sweep.

poe.ninja aggregates trade activity into per-item prices every few minutes. That
is fast enough to decide *what* to look at, but too coarse to bet on, which is
why the pipeline only uses it to nominate candidates.

Two endpoints matter. The exchange overview covers every bulk-tradeable class
and reports how much of each item actually traded, which is the best liquidity
signal available without touching the rate-limited trade API. The stash currency
overview covers only currency and fragments but reports both sides of the pair,
so it is the only place a spread can come from before live verification.
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

import httpx

from ..config import Settings
from ..models import ItemClass, League, NinjaEndpoint, NinjaLine

log = logging.getLogger(__name__)

BASE_URL = "https://poe.ninja/poe1/api/economy"
IMAGE_HOST = "https://poe.ninja"
BACKOFF_SECONDS = (30.0, 120.0, 480.0)

# Below this many price samples we treat a line as anecdote rather than data.
LOW_CONFIDENCE_SAMPLES = 20
LOW_CONFIDENCE_DATA_POINTS = 5
# Chaos traded over the window below which an item is effectively untraded.
LOW_CONFIDENCE_VOLUME = 2_000.0

# Fewest listings for one side of a pair to count as a price rather than an
# anecdote. Live data routinely carries sides backed by a single listing --
# Simulacrum has been seen with one 40c ask against 465 listings bidding 4.4c --
# and treating that as a 790% spread would put pure noise at the top of the
# dashboard.
MIN_SIDE_LISTINGS = 3

# How far the exchange and stash endpoints may disagree about an item's price
# before we stop believing they describe the same market.
MAX_SOURCE_DISAGREEMENT = 0.35


class NinjaError(RuntimeError):
    pass


def normalize_side(value: float | None, chaos_equivalent: float) -> float | None:
    """Return ``value`` as chaos-per-unit, inverting it if it was a ratio.

    poe.ninja quotes one side of a currency pair as "how many of this item per
    chaos" and the other as "how many chaos per item", and which is which is not
    documented stably. Rather than hard-code a convention that a league update
    could silently flip, we pick whichever orientation sits closer to the item's
    own chaos equivalent. Distance is measured in log space so that, say, 0.5x
    and 2x count as equally wrong.
    """
    if value is None or value <= 0:
        return None
    if chaos_equivalent <= 0:
        return value
    inverted = 1.0 / value
    direct_err = abs(math.log(value / chaos_equivalent))
    inverted_err = abs(math.log(inverted / chaos_equivalent))
    return value if direct_err <= inverted_err else inverted


_orientation_warned = False


def _log_orientation_swap(name: str) -> None:
    """Announce, once, that poe.ninja's pay/receive sides read reversed.

    Harmless in itself -- the parser corrects for it -- but if margins ever look
    inverted this is the line that says which convention the API was using.
    """
    global _orientation_warned
    if not _orientation_warned:
        _orientation_warned = True
        log.info(
            "orientation swapped: poe.ninja's dearer side was 'receive' (first seen on %s)",
            name,
        )


def _side_count(side: dict[str, Any] | None) -> int:
    if not side:
        return 0
    return int(side.get("listing_count") or side.get("count") or 0)


def _data_points(side: dict[str, Any] | None) -> int:
    if not side:
        return 0
    return int(side.get("data_point_count") or 0)


def _spark_change(payload: dict[str, Any], *keys: str) -> float:
    for key in keys:
        spark = payload.get(key)
        if isinstance(spark, dict) and spark.get("totalChange") is not None:
            return float(spark["totalChange"])
    return 0.0


def _maybe_float(side: dict[str, Any] | None, key: str) -> float | None:
    if not side:
        return None
    value = side.get(key)
    return float(value) if value is not None else None


def _absolute_icon(image: str) -> str:
    if not image:
        return ""
    return image if image.startswith("http") else f"{IMAGE_HOST}{image}"


def parse_exchange_overview(payload: dict[str, Any], item_class: ItemClass) -> list[NinjaLine]:
    """Parse an exchange overview into single-priced lines carrying volume.

    The ``id`` on each line doubles as the item's bulk-exchange trade id, which
    is what the trade API wants, so this endpoint removes the need to match
    display names against GGG's static data.
    """
    details: dict[str, dict[str, Any]] = {
        str(item.get("id", "")): item for item in payload.get("items", []) or []
    }
    out: list[NinjaLine] = []
    for raw in payload.get("lines", []) or []:
        item_id = str(raw.get("id") or "")
        price = float(raw.get("primaryValue") or 0.0)
        if not item_id or price <= 0:
            continue
        detail = details.get(item_id, {})
        name = str(detail.get("name") or item_id)
        volume = float(raw.get("volumePrimaryValue") or 0.0)
        out.append(
            NinjaLine(
                name=name,
                item_class=item_class,
                chaos_value=price,
                details_id=str(detail.get("detailsId") or item_id),
                icon=_absolute_icon(str(detail.get("image") or "")),
                trade_id=item_id,
                volume_chaos=volume,
                spark_change=_spark_change(raw, "sparkline"),
                low_confidence=volume < LOW_CONFIDENCE_VOLUME,
            )
        )
    return out


def parse_stash_currency_overview(
    payload: dict[str, Any], item_class: ItemClass
) -> list[NinjaLine]:
    """Parse a stash currency overview into two-sided lines."""
    details: dict[str, dict[str, Any]] = {
        str(d.get("name", "")): d for d in payload.get("currencyDetails", []) or []
    }
    out: list[NinjaLine] = []
    for raw in payload.get("lines", []) or []:
        name = str(raw.get("currencyTypeName") or "").strip()
        if not name:
            continue
        chaos_equivalent = float(raw.get("chaosEquivalent") or 0.0)
        if chaos_equivalent <= 0:
            continue

        pay, receive = raw.get("pay"), raw.get("receive")
        pay_price = normalize_side(_maybe_float(pay, "value"), chaos_equivalent)
        receive_price = normalize_side(_maybe_float(receive, "value"), chaos_equivalent)

        # Drop a side that nobody is really on. Keeping it would manufacture a
        # spread out of a single stale listing.
        if _side_count(pay) < MIN_SIDE_LISTINGS:
            pay_price = None
        if _side_count(receive) < MIN_SIDE_LISTINGS:
            receive_price = None

        # Orientation guard: whichever side is dearer is what it costs to acquire
        # the item. The reverse would be free money, which never survives in a
        # live market, so a crossed book means we read the sides backwards.
        sides = [(pay_price, _side_count(pay)), (receive_price, _side_count(receive))]
        priced = [s for s in sides if s[0] is not None]
        ask_price = bid_price = None
        ask_count = bid_count = 0
        if len(priced) == 2:
            if priced[0][0] < priced[1][0]:
                priced.reverse()
                _log_orientation_swap(name)
            (ask_price, ask_count), (bid_price, bid_count) = priced
        elif priced:
            ask_price, ask_count = priced[0]

        detail = details.get(name, {})
        samples = _side_count(pay) + _side_count(receive)
        low_conf = samples < LOW_CONFIDENCE_SAMPLES or (
            min(_data_points(pay), _data_points(receive)) < LOW_CONFIDENCE_DATA_POINTS
        )
        out.append(
            NinjaLine(
                name=name,
                item_class=item_class,
                chaos_value=chaos_equivalent,
                details_id=str(raw.get("detailsId") or ""),
                icon=_absolute_icon(str(detail.get("icon") or "")),
                trade_id=detail.get("tradeId") or None,
                ask_chaos=ask_price,
                bid_chaos=bid_price,
                ask_count=ask_count,
                bid_count=bid_count,
                listing_count=samples,
                spark_change=_spark_change(raw, "receiveSparkLine", "paySparkLine"),
                low_confidence=low_conf,
            )
        )
    return out


def merge_spread(
    exchange: list[NinjaLine], stash: list[NinjaLine]
) -> list[NinjaLine]:
    """Graft the stash endpoint's bid/ask onto the exchange endpoint's lines.

    The exchange overview knows volume and the trade id; the stash overview
    knows the spread. Only the exchange side is authoritative about which items
    are bulk-tradeable, so it drives the result and stash data is optional.
    """
    by_name = {line.name: line for line in stash}
    for line in exchange:
        counterpart = by_name.get(line.name)
        if counterpart is None:
            continue
        # The two endpoints occasionally price the same name very differently,
        # which means they are not describing the same thing -- Simulacrum has
        # been seen at 47c on exchange and 4.4c on stash. Grafting a spread
        # across that gap invents a margin, so skip it and let the trade API
        # settle the question later.
        if line.chaos_value > 0 and counterpart.chaos_value > 0:
            drift = abs(counterpart.chaos_value - line.chaos_value) / line.chaos_value
            if drift > MAX_SOURCE_DISAGREEMENT:
                log.debug(
                    "skipping spread for %s: exchange %.2fc vs stash %.2fc",
                    line.name, line.chaos_value, counterpart.chaos_value,
                )
                continue
        line.ask_chaos = counterpart.ask_chaos
        line.bid_chaos = counterpart.bid_chaos
        line.ask_count = counterpart.ask_count
        line.bid_count = counterpart.bid_count
        line.listing_count = counterpart.listing_count
        # Volume is a stronger signal than sample counts, so a line only stays
        # flagged if both sources are thin.
        line.low_confidence = line.low_confidence and counterpart.low_confidence
    return exchange


def parse_leagues(payload: Any) -> list[League]:
    """Parse the league list, which is a bare array of {id, name}."""
    entries = payload if isinstance(payload, list) else payload.get("economyLeagues", []) or []
    leagues: list[League] = []
    seen: set[str] = set()
    for entry in entries:
        name = str(entry.get("name") or entry.get("id") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        leagues.append(
            League(
                name=name,
                display_name=str(entry.get("displayName") or name),
                is_permanent=name.lower() in {"standard", "hardcore", "ruthless"},
            )
        )
    return leagues


class NinjaClient:
    """Live poe.ninja client with retry/backoff and a last-good-data policy."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(30.0),
            headers={"User-Agent": settings.ninja_user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

    async def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        last_error: Exception | None = None
        for attempt, delay in enumerate((0.0, *BACKOFF_SECONDS)):
            if delay:
                await asyncio.sleep(delay)
            try:
                response = await self._client.get(path, params=params)
            except httpx.HTTPError as exc:
                last_error = exc
                log.warning("poe.ninja request failed (%s), attempt %d", exc, attempt + 1)
                continue
            if response.status_code == 200:
                return response.json()
            # 403 here is usually Cloudflare rather than a real authorization
            # problem; backing off and retrying is the correct response.
            last_error = NinjaError(f"HTTP {response.status_code} for {path}")
            log.warning("poe.ninja returned %s for %s", response.status_code, path)
        raise NinjaError(f"poe.ninja unreachable for {path}") from last_error

    async def get_leagues(self) -> list[League]:
        return parse_leagues(await self._get_json("/leagues", {}))

    async def get_overview(self, league: str, item_class: ItemClass) -> list[NinjaLine]:
        params = {"league": league, "type": item_class.value}
        lines = parse_exchange_overview(
            await self._get_json(f"/{NinjaEndpoint.EXCHANGE.value}", params), item_class
        )
        if not item_class.two_sided:
            return lines
        try:
            stash = parse_stash_currency_overview(
                await self._get_json(f"/{NinjaEndpoint.STASH_CURRENCY.value}", params),
                item_class,
            )
        except NinjaError as exc:
            # A missing spread costs us precision, not correctness: those lines
            # simply stay paper-only until the trade API verifies them.
            log.warning("no stash data for %s (%s); continuing without spreads", item_class, exc)
            return lines
        return merge_spread(lines, stash)

    async def aclose(self) -> None:
        await self._client.aclose()
