from __future__ import annotations

import json
from pathlib import Path

import pytest

from poeflip.config import Settings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

# Everything below is derived from the captured fixtures rather than hard-coded,
# so recapturing them for a new league doesn't break every test that names a
# league, a price, or an item.
FIXTURE_LEAGUE = json.loads((FIXTURES / "ninja_leagues.json").read_text())[0]["name"]

_CURRENCY = json.loads((FIXTURES / "ninja_Currency_exchange.json").read_text())
DIVINE_CHAOS = next(
    line["primaryValue"] for line in _CURRENCY["lines"] if line["id"] == "divine"
)

_SCARABS = sorted(
    json.loads((FIXTURES / "ninja_Scarab_exchange.json").read_text())["lines"],
    key=lambda line: line["volumePrimaryValue"],
)
QUIET_ID = _SCARABS[0]["id"]
BUSY_ID = _SCARABS[-1]["id"]


class FakeClock:
    """A clock that only moves when something sleeps.

    Lets tests exercise multi-hour rate-limit windows instantly, and keeps the
    limiter's view of time consistent with the sleeps it performs.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def load_fixture():
    def _load(name: str) -> dict:
        with (FIXTURES / name).open() as fh:
            return json.load(fh)

    return _load


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        mock=True,
        fixtures_dir=FIXTURES,
        cache_dir=tmp_path / "cache",
        league=FIXTURE_LEAGUE,
        contact_email="tests@example.com",
    )
