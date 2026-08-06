from __future__ import annotations

import json
from pathlib import Path

import pytest

from poeflip.config import Settings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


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
        league="Settlers",
        contact_email="tests@example.com",
    )
