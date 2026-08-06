"""In-memory market state shared between the background loops and the API."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, replace

from .models import AppStatus, Opportunity


class MarketStore:
    """Holds the current opportunity set and app status.

    Small enough to keep entirely in memory: a league has a few hundred
    bulk-tradeable items, and only the ranked subset is ever verified.
    """

    def __init__(self) -> None:
        self._opportunities: dict[str, Opportunity] = {}
        self._status = AppStatus()
        self._lock = asyncio.Lock()

    async def put_many(self, opportunities: list[Opportunity]) -> None:
        async with self._lock:
            for opportunity in opportunities:
                self._opportunities[opportunity.key] = opportunity

    async def retain(self, keys: set[str]) -> None:
        """Drop rows that fell out of the latest scan (e.g. renamed items)."""
        async with self._lock:
            for key in list(self._opportunities):
                if key not in keys:
                    del self._opportunities[key]

    async def snapshot(self) -> list[Opportunity]:
        async with self._lock:
            return [replace(o) for o in self._opportunities.values()]

    async def update_status(self, **fields: object) -> None:
        async with self._lock:
            for key, value in fields.items():
                setattr(self._status, key, value)

    async def status(self) -> AppStatus:
        async with self._lock:
            return replace(self._status)

    async def as_json(self) -> dict[str, object]:
        async with self._lock:
            items = [asdict(o) for o in self._opportunities.values()]
            status = asdict(self._status)
        return {
            "league": status.get("league", ""),
            "updated_at": status.get("last_ninja_scan"),
            "divine_rate": status.get("divine_chaos_rate"),
            "count": len(items),
            "items": items,
        }
