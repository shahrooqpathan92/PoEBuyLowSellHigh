"""Runtime configuration.

Values resolve in this order: environment (``POEFLIP_*``) beats ``config.toml``
beats the defaults below.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import DEFAULT_ITEM_CLASSES, ItemClass

# Leagues we never auto-select: the point of the tool is the temp-league economy.
PERMANENT_LEAGUE_MARKERS = ("standard", "hardcore", "ruthless", "ssf", "solo self-found")

# Fixtures live beside the package rather than inside it, so --mock works from
# any working directory in a source checkout or an editable install.
DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


class ScoringParams(BaseModel):
    """Weights and thresholds for the confidence score.

    These are a starting calibration, not laws of nature. Tuning them is a
    config edit rather than a code change on purpose -- market conditions
    differ enormously between league start and league end.
    """

    # Component weights; these sum to 100.
    w_sell_liquidity: float = 25.0
    w_buy_liquidity: float = 15.0
    w_depth: float = 15.0
    w_spread_sanity: float = 10.0
    w_agreement: float = 10.0
    w_trend: float = 10.0
    w_data_quality: float = 15.0

    # Saturation points: this many listings counts as "plenty".
    sell_listings_target: int = 15
    buy_listings_target: int = 20

    # Spread sanity only bites when the book is thin -- a wide spread on a deep
    # book is a genuine opportunity, not a warning sign.
    thin_book_listings: int = 5
    spread_ok_pct: float = 0.15
    spread_bad_pct: float = 0.50

    # Ninja vs live disagreement: some drift is just ninja's 5-minute cache.
    agreement_ok_pct: float = 0.10
    agreement_bad_pct: float = 0.40

    # Sparkline trend bands (percent change over the window).
    trend_ok_low: float = -5.0
    trend_ok_high: float = 20.0
    trend_dump: float = -25.0
    trend_spike: float = 40.0

    # Hard caps applied after the weighted sum.
    cap_one_sided_listings: int = 3
    cap_one_sided_score: float = 40.0
    cap_unverified_score: float = 60.0
    cap_stale_score: float = 70.0

    grade_a: float = 80.0
    grade_b: float = 65.0
    grade_c: float = 50.0
    grade_d: float = 35.0


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POEFLIP_", extra="ignore")

    league: str | None = None
    poesessid: str | None = None
    contact_email: str = "anonymous@example.com"

    # Scan and verification cadence.
    top_n: int = 20
    ninja_interval: float = 300.0
    verify_stale: float = 600.0
    verify_idle_sleep: float = 2.0

    # Trade-API politeness. We stay well under every advertised window.
    safety_factor: float = 0.8
    cold_start_interval: float = 10.0

    # Flip economics.
    budget_chaos: float = 200.0
    skip_top_offers: int = 2
    bait_deviation_pct: float = 0.25
    undercut_pct: float = 0.01
    min_unit_value: float = 0.5
    max_unit_value: float | None = None

    item_classes: list[ItemClass] = Field(default_factory=lambda: list(DEFAULT_ITEM_CLASSES))

    host: str = "127.0.0.1"
    port: int = 8080

    # Set both to require a login. Only meaningful when the dashboard is
    # reachable from outside this machine; see is_publicly_bound.
    auth_user: str = "poeflip"
    auth_password: str | None = None

    mock: bool = False
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR
    cache_dir: Path = Path(".cache")

    scoring: ScoringParams = Field(default_factory=ScoringParams)

    @property
    def ninja_user_agent(self) -> str:
        # Browser-like prefix gets us past Cloudflare; the suffix keeps us honest
        # about who is calling.
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 "
            f"poeflip/0.1 (contact: {self.contact_email})"
        )

    @property
    def trade_user_agent(self) -> str:
        # GGG explicitly requires a descriptive agent with contact details.
        return f"OAuth poeflip/0.1 (contact: {self.contact_email})"

    @property
    def contact_is_placeholder(self) -> bool:
        return self.contact_email == "anonymous@example.com"

    @property
    def is_publicly_bound(self) -> bool:
        """True when the dashboard listens on more than the loopback interface."""
        return self.host not in ("127.0.0.1", "localhost", "::1")


def load_settings(config_path: str | Path | None = None, **overrides: Any) -> Settings:
    """Build settings from an optional TOML file plus explicit overrides."""
    data: dict[str, Any] = {}
    path = Path(config_path) if config_path else Path("config.toml")
    if path.is_file():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    scoring = data.pop("scoring", None)
    if scoring:
        data["scoring"] = ScoringParams(**scoring)
    data.update({k: v for k, v in overrides.items() if v is not None})
    return Settings(**data)


def pick_default_league(names: list[str]) -> str | None:
    """Choose the current temp league from a league list.

    poe.ninja lists the active challenge league first, so the first entry that
    isn't a permanent or SSF variant is the one a hideout warrior cares about.
    """
    for name in names:
        lowered = name.lower()
        if not any(marker in lowered for marker in PERMANENT_LEAGUE_MARKERS):
            return name
    return names[0] if names else None
