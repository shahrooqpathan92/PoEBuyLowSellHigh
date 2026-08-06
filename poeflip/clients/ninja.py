"""poe.ninja client: the broad, cheap market sweep.

poe.ninja aggregates every trade listing into per-item prices roughly every five
minutes. That is fast enough to decide *what* to look at, but too coarse to bet
on, which is why the pipeline only uses it to nominate candidates.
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

BASE_URL = "https://poe.ninja/api/data"
BACKOFF_SECONDS = (30.0, 120.0, 480.0)

# Below this many price samples we treat a line as anecdote rather than data.
LOW_CONFIDENCE_SAMPLES = 20
LOW_CONFIDENCE_DATA_POINTS = 5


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
        log.info("orientation swapped: poe.ninja's dearer side was 'receive' (first seen on %s)", name)


def _side_count(side: dict[str, Any] | None) -> int:
    if not side:
        return 0
    return int(side.get("listing_count") or side.get("count") or 0)


def _data_points(side: dict[str, Any] | None) -> int:
    if not side:
        return 0
    return int(side.get("data_point_count") or 0)


def _spark_change(line: dict[str, Any], *keys: str) -> float:
    for key in keys:
        spark = line.get(key)
        if isinstance(spark, dict) and spark.get("totalChange") is not None:
            return float(spark["totalChange"])
    return 0.0


def parse_currency_overview(payload: dict[str, Any], item_class: ItemClass) -> list[NinjaLine]:
    """Parse a ``currencyoverview`` response into two-sided lines."""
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

        # Orientation guard: whichever side is dearer is what it costs to acquire
        # the item. The reverse would be free money, which never survives in a
        # live market, so a crossed book means we read the sides backwards.
        sides = [
            (pay_price, _side_count(pay)),
            (receive_price, _side_count(receive)),
        ]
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
                icon=str(detail.get("icon") or ""),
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


def parse_item_overview(payload: dict[str, Any], item_class: ItemClass) -> list[NinjaLine]:
    """Parse an ``itemoverview`` response into single-price lines.

    These endpoints report one mid price and no spread, so the resulting lines
    stay "paper only" until the trade API fills in a real book.
    """
    out: list[NinjaLine] = []
    for raw in payload.get("lines", []) or []:
        name = str(raw.get("name") or "").strip()
        chaos_value = float(raw.get("chaosValue") or 0.0)
        if not name or chaos_value <= 0:
            continue
        listing_count = int(raw.get("listingCount") or 0)
        out.append(
            NinjaLine(
                name=name,
                item_class=item_class,
                chaos_value=chaos_value,
                details_id=str(raw.get("detailsId") or ""),
                icon=str(raw.get("icon") or ""),
                listing_count=listing_count,
                spark_change=_spark_change(raw, "sparkline", "lowConfidenceSparkline"),
                low_confidence=listing_count < LOW_CONFIDENCE_SAMPLES,
            )
        )
    return out


def parse_leagues(payload: dict[str, Any]) -> list[League]:
    leagues: list[League] = []
    seen: set[str] = set()
    for entry in payload.get("economyLeagues", []) or []:
        name = str(entry.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        leagues.append(
            League(
                name=name,
                display_name=str(entry.get("displayName") or name),
                is_permanent=str(entry.get("url") or "").lower()
                in {"standard", "hardcore", "ruthless"},
            )
        )
    return leagues


def _maybe_float(side: dict[str, Any] | None, key: str) -> float | None:
    if not side:
        return None
    value = side.get(key)
    return float(value) if value is not None else None


class NinjaClient:
    """Live poe.ninja client with retry/backoff and a last-good-data policy."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(20.0),
            headers={"User-Agent": settings.ninja_user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

    async def _get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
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
        return parse_leagues(await self._get_json("/getindexstate", {}))

    async def get_overview(self, league: str, item_class: ItemClass) -> list[NinjaLine]:
        params = {"league": league, "type": item_class.value}
        if item_class.endpoint is NinjaEndpoint.CURRENCY:
            payload = await self._get_json("/currencyoverview", params)
            return parse_currency_overview(payload, item_class)
        payload = await self._get_json("/itemoverview", params)
        return parse_item_overview(payload, item_class)

    async def aclose(self) -> None:
        await self._client.aclose()
