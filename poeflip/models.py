"""Data models shared across the scan, verification and presentation layers.

Prices are always chaos-per-single-unit unless a field name says otherwise.
Two directions show up constantly and are easy to mix up, so the naming is fixed:

* ``ask`` -- what other players charge you to *acquire* the item. You buy here.
* ``bid`` -- what other players pay you to *take* the item off your hands. You sell here.

A profitable flip buys at the ask and sells at the bid on a later tick, or (the
patient variant) posts its own orders just inside both.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class NinjaEndpoint(str, Enum):
    """The two views poe.ninja publishes of the economy.

    ``exchange`` is the bulk-trade market: one price per item, plus how much of
    it actually changed hands. ``stash`` is the stash-tab listing market, which
    for currency and fragments reports both sides of the pair and is therefore
    the only published source of a spread.
    """

    EXCHANGE = "exchange/current/overview"
    STASH_CURRENCY = "stash/current/currency/overview"


class ItemClass(str, Enum):
    """Bulk-tradeable item classes we scan.

    Every class appears on the exchange endpoint. Currency and fragments are
    additionally listed on the stash endpoint, which is where their bid and ask
    come from; the rest have no published spread until the trade API supplies a
    live book.
    """

    CURRENCY = "Currency"
    FRAGMENT = "Fragment"
    SCARAB = "Scarab"
    ESSENCE = "Essence"
    OIL = "Oil"
    FOSSIL = "Fossil"
    RESONATOR = "Resonator"
    DELIRIUM_ORB = "DeliriumOrb"
    OMEN = "Omen"
    TATTOO = "Tattoo"
    DIVINATION_CARD = "DivinationCard"

    @property
    def two_sided(self) -> bool:
        """True when poe.ninja publishes both a buy and a sell price."""
        return self in (ItemClass.CURRENCY, ItemClass.FRAGMENT)


DEFAULT_ITEM_CLASSES: tuple[ItemClass, ...] = tuple(ItemClass)


@dataclass(slots=True)
class League:
    name: str
    display_name: str = ""
    is_permanent: bool = False

    def __post_init__(self) -> None:
        if not self.display_name:
            self.display_name = self.name


@dataclass(slots=True)
class NinjaLine:
    """One item as poe.ninja sees it, normalized across both endpoint shapes."""

    name: str
    item_class: ItemClass
    chaos_value: float
    details_id: str = ""
    icon: str = ""
    trade_id: str | None = None
    # Only populated for two-sided classes, from the stash overview.
    ask_chaos: float | None = None
    bid_chaos: float | None = None
    ask_count: int = 0
    bid_count: int = 0
    listing_count: int = 0
    # Chaos value of everything that actually traded over the sample window.
    # Revealed demand, which answers "does it sell" far better than counting
    # how many people are currently asking for it.
    volume_chaos: float = 0.0
    spark_change: float = 0.0
    low_confidence: bool = False

    @property
    def sample_count(self) -> int:
        """Best available proxy for how much evidence backs this price."""
        return max(self.listing_count, self.ask_count + self.bid_count)

    @property
    def volume_units(self) -> float:
        """Roughly how many of this item changed hands over the window."""
        if self.chaos_value <= 0:
            return 0.0
        return self.volume_chaos / self.chaos_value

    @property
    def paper_spread_pct(self) -> float | None:
        """Ninja-reported spread as a fraction of the sell price, if two-sided."""
        if self.ask_chaos is None or self.bid_chaos is None or self.bid_chaos <= 0:
            return None
        return (self.ask_chaos - self.bid_chaos) / self.bid_chaos


@dataclass(slots=True)
class ExchangeOffer:
    """A single bulk-exchange listing, normalized to chaos per one unit."""

    price_chaos: float
    stock_units: float
    account: str = ""
    whisper: str = ""


@dataclass(slots=True)
class LiveSide:
    """One direction of the live order book."""

    offers: list[ExchangeOffer] = field(default_factory=list)
    listing_total: int = 0

    @property
    def best_price(self) -> float | None:
        return self.offers[0].price_chaos if self.offers else None

    @property
    def listing_count(self) -> int:
        """How many listings this page actually contains.

        Distinct from ``listing_total``, which is how many the exchange says
        exist. Depth maths uses this; liquidity judgements use the total.
        """
        return len(self.offers)


@dataclass(slots=True)
class LiveMarket:
    """Both directions of the book for one item, as of ``fetched_at``."""

    ask: LiveSide = field(default_factory=LiveSide)
    bid: LiveSide = field(default_factory=LiveSide)
    fetched_at: float = 0.0

    @property
    def mid_price(self) -> float | None:
        a, b = self.ask.best_price, self.bid.best_price
        if a is None or b is None:
            return a if b is None else b
        return (a + b) / 2.0


@dataclass(slots=True)
class ConfidenceBreakdown:
    """Per-component scores so the UI can explain a grade instead of asserting it."""

    components: dict[str, float] = field(default_factory=dict)
    weighted: dict[str, float] = field(default_factory=dict)
    caps: list[str] = field(default_factory=list)
    raw_score: float = 0.0


@dataclass(slots=True)
class Opportunity:
    """One dashboard row: an item, its flip economics, and how much to trust them."""

    name: str
    item_class: ItemClass
    chaos_value: float
    icon: str = ""
    trade_id: str | None = None
    details_id: str = ""

    buy_price: float | None = None
    sell_price: float | None = None
    instant_margin_chaos: float | None = None
    instant_margin_pct: float | None = None
    patient_margin_chaos: float | None = None
    patient_margin_pct: float | None = None

    confidence: int = 0
    grade: str = "F"
    breakdown: ConfidenceBreakdown = field(default_factory=ConfidenceBreakdown)

    verified: bool = False
    verified_at: float | None = None
    priority: float = 0.0

    ask_listings: int = 0
    bid_listings: int = 0
    stock_buyable: float = 0.0
    demand_units: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.item_class.value}:{self.name}"


@dataclass(slots=True)
class PolicyState:
    """A single rate-limit rule as last reported by the trade API."""

    name: str
    hits: int
    max_hits: int
    window_s: int
    restricted_until: float = 0.0

    @property
    def utilization(self) -> float:
        return self.hits / self.max_hits if self.max_hits else 0.0


@dataclass(slots=True)
class AppStatus:
    """Everything the dashboard header needs to tell you if the data is trustworthy."""

    league: str = ""
    mock: bool = False
    ninja_ok: bool = False
    last_ninja_scan: float | None = None
    scanned_items: int = 0
    verified_count: int = 0
    verify_queue_depth: int = 0
    divine_chaos_rate: float | None = None
    rate_limit: list[PolicyState] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
