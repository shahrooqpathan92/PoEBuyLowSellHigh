"""Flip economics and the confidence rating.

Everything here is a pure function of a snapshot, which keeps the interesting
judgement calls testable and lets the weights be retuned from config.

The guiding idea: a spread is only worth anything if someone is standing on the
other side of it. A 40% margin on an item with two buyers is a worse trade than
a 6% margin on an item with sixty, because you can actually complete the second
one before the price moves. The confidence score exists to say that out loud.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median

from .config import ScoringParams, Settings
from .models import (
    ConfidenceBreakdown,
    ExchangeOffer,
    LiveMarket,
    LiveSide,
    NinjaLine,
    Opportunity,
)

ASK = "ask"
BID = "bid"

# Depth is measured within this band of the best price: further out is a
# different market, not the same one deeper.
DEPTH_BAND = 0.10

# Fewest listings for which the middle of the book is a meaningful reference.
MIN_OFFERS_FOR_BAIT_CHECK = 5

# Chaos of traded volume above which an item is unambiguously liquid. Roughly a
# few hundred divine changing hands over poe.ninja's window.
HEALTHY_VOLUME_CHAOS = 50_000.0

# Past this, a reported spread says more about the data than the market.
MAX_CREDIBLE_SPREAD = 0.5


@dataclass(slots=True)
class SideEstimate:
    """What you could realistically transact on one side of the book."""

    price: float | None
    fill_units: float
    used_offers: int
    skipped: int
    # Best price once bait is removed. This is the number to beat when posting
    # your own order, so it -- not the raw top of book -- drives patient margin.
    best_price: float | None = None
    depth_units: float = 0.0
    listing_total: int = 0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _lerp(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
    """Linear interpolation of y over [x0, x1], clamped at both ends."""
    if x1 == x0:
        return y1
    t = _clamp((x - x0) / (x1 - x0))
    return y0 + t * (y1 - y0)


def drop_bait(offers: list[ExchangeOffer], direction: str, deviation: float) -> list[ExchangeOffer]:
    """Remove offers that are too good to be true.

    Bulk exchange is full of listings priced impossibly well that are never
    answered -- stale tabs, price-fixing probes, plain trolling. They sit at the
    top of the book and would otherwise dominate any average. We compare against
    the middle of the book (ranks 3-7) rather than the mean, so an outlier can't
    drag its own reference point.

    Below ``MIN_OFFERS_FOR_BAIT_CHECK`` listings that window is one or two
    samples, which is not a reference at all -- an outlier would land inside it
    and get the genuine offers discarded instead. Small books are left intact
    and handled by skipping the top offer and by the thin-book confidence caps.
    """
    if len(offers) < MIN_OFFERS_FOR_BAIT_CHECK:
        return list(offers)
    reference = median(o.price_chaos for o in offers[2:7])
    if reference <= 0:
        return list(offers)
    if direction == ASK:
        floor = reference * (1.0 - deviation)
        return [o for o in offers if o.price_chaos >= floor]
    ceiling = reference * (1.0 + deviation)
    return [o for o in offers if o.price_chaos <= ceiling]


def _skip_count(count: int, configured: int) -> int:
    """How many top offers to ignore as unreliable.

    The best listing is disproportionately likely to be gone, AFK or unwilling.
    On a deep book we can afford to ignore a couple; on a two-listing book
    ignoring any would leave us with nothing to price against.
    """
    if count > 5:
        return configured
    if count >= 3:
        return min(1, configured)
    return 0


def effective_side(
    side: LiveSide,
    direction: str,
    budget_chaos: float,
    skip_top: int = 2,
    bait_deviation: float = 0.25,
) -> SideEstimate:
    """Depth-weighted price you'd actually get for ``budget_chaos`` of volume."""
    cleaned = drop_bait(side.offers, direction, bait_deviation)
    dropped = len(side.offers) - len(cleaned)
    skipped = _skip_count(len(cleaned), skip_top)
    usable = cleaned[skipped:]

    best_price = cleaned[0].price_chaos if cleaned else None
    depth_units = 0.0
    if best_price:
        if direction == ASK:
            limit = best_price * (1.0 + DEPTH_BAND)
            depth_units = sum(o.stock_units for o in cleaned if o.price_chaos <= limit)
        else:
            limit = best_price * (1.0 - DEPTH_BAND)
            depth_units = sum(o.stock_units for o in cleaned if o.price_chaos >= limit)

    # The exchange reports how many listings matched in total, not just the page
    # we were handed; that total is the honest measure of how crowded the side is.
    listing_total = max(0, side.listing_total - dropped)

    base = SideEstimate(
        price=None,
        fill_units=0.0,
        used_offers=0,
        skipped=skipped + dropped,
        best_price=best_price,
        depth_units=depth_units,
        listing_total=listing_total,
    )
    if not usable:
        return base

    spent = 0.0
    units = 0.0
    used = 0
    for offer in usable:
        if spent >= budget_chaos:
            break
        remaining = budget_chaos - spent
        take = min(offer.stock_units, remaining / offer.price_chaos)
        if take <= 0:
            continue
        spent += take * offer.price_chaos
        units += take
        used += 1
    if units <= 0:
        return base
    base.price = spent / units
    base.fill_units = units
    base.used_offers = used
    return base


def grade_for(score: float, params: ScoringParams) -> str:
    if score >= params.grade_a:
        return "A"
    if score >= params.grade_b:
        return "B"
    if score >= params.grade_c:
        return "C"
    if score >= params.grade_d:
        return "D"
    return "F"


def candidate_priority(line: NinjaLine) -> float:
    """Rank items for live verification: wide spread plus real volume wins.

    Volume is chaos that actually changed hands, so it is evidence the item
    trades rather than merely that someone listed it. Single-priced classes have
    no known spread and get a pessimistic proxy that shrinks as volume grows --
    quiet markets are assumed to be wide, which is usually true and self-corrects
    the moment we verify them.
    """
    spread = line.paper_spread_pct
    if spread is None:
        traded = max(line.volume_units, 1.0)
        spread = min(0.15, 20.0 / math.sqrt(traded))
    # Clamped, not because wide spreads are uninteresting, but because past this
    # point they stop discriminating: a cheap item quoted 1c against 2c reads as
    # a 100% spread purely from chaos being an integer, and uncapped it would
    # crowd genuine opportunities out of the verification queue.
    spread = max(0.0, min(spread, MAX_CREDIBLE_SPREAD))
    evidence = max(line.volume_chaos, 0.0) or float(max(line.sample_count, 0))
    return spread * math.log1p(evidence)


def _trend_component(change: float, p: ScoringParams) -> float:
    """Score price momentum: crashes are dangerous, spikes mean-revert."""
    if p.trend_ok_low <= change <= p.trend_ok_high:
        return 1.0
    if change < p.trend_ok_low:
        return _lerp(change, p.trend_ok_low, p.trend_dump, 1.0, 0.2)
    return _lerp(change, p.trend_ok_high, p.trend_spike, 1.0, 0.7)


def _data_quality_component(line: NinjaLine) -> float:
    """How much evidence sits behind poe.ninja's reference price.

    Traded volume is checked first because it is revealed demand; listing counts
    only say how many people showed up wanting to trade, not that any of them
    did.
    """
    if line.volume_chaos >= HEALTHY_VOLUME_CHAOS:
        return 1.0
    if line.low_confidence:
        return 0.3
    if line.volume_chaos >= HEALTHY_VOLUME_CHAOS / 5.0:
        return 0.8
    if line.sample_count >= 30:
        return 1.0
    if line.sample_count >= 10:
        return 0.6
    return 0.3


def _spread_component(
    spread_pct: float | None, bid_listings: int, p: ScoringParams
) -> float:
    """A wide spread is only a red flag when nobody is there to trade it."""
    if spread_pct is None:
        return 0.5
    if bid_listings >= p.thin_book_listings:
        return 1.0
    if spread_pct <= p.spread_ok_pct:
        return 1.0
    return _lerp(spread_pct, p.spread_ok_pct, p.spread_bad_pct, 1.0, 0.2)


def _agreement_component(
    ninja_value: float, live_mid: float | None, p: ScoringParams
) -> float:
    """Penalize live prices that have drifted away from poe.ninja's average.

    Some drift is just ninja's five-minute cache. A lot of drift means the item
    is repricing right now, and any margin we computed is already history.
    """
    if live_mid is None or ninja_value <= 0:
        return 0.5
    deviation = abs(live_mid - ninja_value) / ninja_value
    return _lerp(deviation, p.agreement_ok_pct, p.agreement_bad_pct, 1.0, 0.0)


def score_opportunity(
    opportunity: Opportunity,
    line: NinjaLine,
    market: LiveMarket | None,
    settings: Settings,
    now: float,
) -> None:
    """Fill in prices, margins, confidence and notes on ``opportunity``.

    Mutates in place because the pipeline keeps one long-lived row per item and
    refreshes it as new data arrives.
    """
    p = settings.scoring
    notes: list[str] = []
    components: dict[str, float] = {}
    caps: list[str] = []

    if market is not None and (market.ask.offers or market.bid.offers):
        ask = effective_side(
            market.ask, ASK, settings.budget_chaos, settings.skip_top_offers, settings.bait_deviation_pct
        )
        bid = effective_side(
            market.bid, BID, settings.budget_chaos, settings.skip_top_offers, settings.bait_deviation_pct
        )
        if ask.skipped or bid.skipped:
            notes.append(f"ignored {ask.skipped + bid.skipped} unreliable listing(s)")

        opportunity.buy_price = ask.price
        opportunity.sell_price = bid.price
        opportunity.ask_listings = ask.listing_total
        opportunity.bid_listings = bid.listing_total
        opportunity.stock_buyable = ask.fill_units
        opportunity.demand_units = bid.depth_units
        opportunity.verified = True
        opportunity.verified_at = market.fetched_at or now

        if ask.price and bid.price:
            opportunity.instant_margin_chaos = bid.price - ask.price
            opportunity.instant_margin_pct = (bid.price - ask.price) / ask.price * 100.0

        best_ask, best_bid = ask.best_price, bid.best_price
        spread_pct: float | None = None
        live_mid: float | None = None
        if best_ask and best_bid and best_bid > 0:
            # Post a buy just above the best bid and a sell just under the best
            # ask: you are first in both queues, and the gap is your profit.
            patient_buy = best_bid * (1.0 + settings.undercut_pct)
            patient_sell = best_ask * (1.0 - settings.undercut_pct)
            opportunity.patient_margin_chaos = patient_sell - patient_buy
            opportunity.patient_margin_pct = (patient_sell - patient_buy) / patient_buy * 100.0
            spread_pct = (best_ask - best_bid) / best_bid
            live_mid = (best_ask + best_bid) / 2.0
        elif best_ask or best_bid:
            live_mid = best_ask or best_bid

        price_for_depth = ask.price or line.chaos_value
        target_units = max(1.0, settings.budget_chaos / price_for_depth) if price_for_depth else 1.0

        components["sell_liquidity"] = _clamp(
            min(bid.listing_total, p.sell_listings_target) / p.sell_listings_target
        )
        components["buy_liquidity"] = _clamp(
            min(ask.listing_total, p.buy_listings_target) / p.buy_listings_target
        )
        components["depth"] = _clamp(bid.depth_units / target_units)
        components["spread_sanity"] = _spread_component(spread_pct, bid.listing_total, p)
        components["agreement"] = _agreement_component(line.chaos_value, live_mid, p)
        components["trend"] = _trend_component(line.spark_change, p)
        components["data_quality"] = _data_quality_component(line)

        if ask.fill_units <= 0 or bid.fill_units <= 0:
            caps.append("no fillable listings on one side")
        if bid.listing_total < p.cap_one_sided_listings:
            caps.append("one-sided market: almost nobody is buying")
        age = now - (opportunity.verified_at or now)
        if age > settings.verify_stale:
            caps.append("live data is stale")
    else:
        # Paper only: ninja's aggregate is all we have. Report it, but the
        # unverified cap below keeps it out of the top grades.
        opportunity.buy_price = line.ask_chaos
        opportunity.sell_price = line.bid_chaos
        opportunity.ask_listings = line.ask_count
        opportunity.bid_listings = line.bid_count
        spread_pct = line.paper_spread_pct
        if line.ask_chaos and line.bid_chaos:
            opportunity.instant_margin_chaos = line.bid_chaos - line.ask_chaos
            opportunity.instant_margin_pct = (
                (line.bid_chaos - line.ask_chaos) / line.ask_chaos * 100.0
            )
            patient_buy = line.bid_chaos * (1.0 + settings.undercut_pct)
            patient_sell = line.ask_chaos * (1.0 - settings.undercut_pct)
            opportunity.patient_margin_chaos = patient_sell - patient_buy
            opportunity.patient_margin_pct = (patient_sell - patient_buy) / patient_buy * 100.0

        components["sell_liquidity"] = _clamp(
            min(line.bid_count, p.sell_listings_target) / p.sell_listings_target
        )
        components["buy_liquidity"] = _clamp(
            min(line.ask_count, p.buy_listings_target) / p.buy_listings_target
        )
        # Unknowable without a live book; a neutral 0.5 avoids pretending
        # either way, and the unverified cap dominates the result anyway.
        components["depth"] = 0.5
        components["spread_sanity"] = _spread_component(spread_pct, line.bid_count, p)
        components["agreement"] = 0.5
        components["trend"] = _trend_component(line.spark_change, p)
        components["data_quality"] = _data_quality_component(line)
        caps.append("not yet verified against live listings")
        if market is not None:
            notes.append("live lookup returned an empty book")
        if opportunity.trade_id is None:
            notes.append("no trade id: cannot be verified live")

    weights = {
        "sell_liquidity": p.w_sell_liquidity,
        "buy_liquidity": p.w_buy_liquidity,
        "depth": p.w_depth,
        "spread_sanity": p.w_spread_sanity,
        "agreement": p.w_agreement,
        "trend": p.w_trend,
        "data_quality": p.w_data_quality,
    }
    weighted = {k: components.get(k, 0.0) * w for k, w in weights.items()}
    raw = sum(weighted.values())

    score = raw
    for cap in caps:
        if cap.startswith("no fillable"):
            score = 0.0
        elif cap.startswith("one-sided"):
            score = min(score, p.cap_one_sided_score)
        elif cap.startswith("not yet verified"):
            score = min(score, p.cap_unverified_score)
        elif cap.startswith("live data is stale"):
            score = min(score, p.cap_stale_score)

    opportunity.confidence = int(round(_clamp(score, 0.0, 100.0)))
    opportunity.grade = grade_for(opportunity.confidence, p)
    opportunity.breakdown = ConfidenceBreakdown(
        components=components, weighted=weighted, caps=caps, raw_score=raw
    )
    opportunity.notes = notes
