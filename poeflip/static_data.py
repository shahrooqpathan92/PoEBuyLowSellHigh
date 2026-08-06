"""Mapping item names to bulk-exchange trade ids.

poe.ninja hands us display names; the trade API wants its own slugs. For
currency and fragments ninja supplies the slug directly, but every other item
class has to be matched by name against GGG's static data, and the two sources
spell things slightly differently often enough to need normalization.
"""

from __future__ import annotations

import re
from typing import Any

_PUNCTUATION = re.compile(r"[^a-z0-9 ]+")
_WHITESPACE = re.compile(r"\s+")


def normalize_name(name: str) -> str:
    """Fold a display name into a form that survives punctuation drift."""
    lowered = name.casefold().replace("'", "").replace("’", "")
    lowered = _PUNCTUATION.sub(" ", lowered)
    return _WHITESPACE.sub(" ", lowered).strip()


def parse_static_payload(payload: dict[str, Any]) -> dict[str, str]:
    """Flatten ``/api/trade/data/static`` into normalized-name -> trade id.

    First entry wins: the payload is ordered with the common exchange
    categories first, so an obscure later item cannot shadow a currency.
    """
    mapping: dict[str, str] = {}
    for group in payload.get("result", []) or []:
        for entry in group.get("entries", []) or []:
            trade_id = entry.get("id")
            text = entry.get("text")
            if not trade_id or not text:
                continue
            key = normalize_name(str(text))
            mapping.setdefault(key, str(trade_id))
    return mapping


class TradeIdMapper:
    """Resolves display names to trade ids, preferring poe.ninja's own answer."""

    def __init__(self, mapping: dict[str, str] | None = None) -> None:
        self._mapping = mapping or {}
        self.misses: set[str] = set()

    def update(self, mapping: dict[str, str]) -> None:
        self._mapping.update(mapping)

    def __len__(self) -> int:
        return len(self._mapping)

    def resolve(self, name: str, ninja_trade_id: str | None = None) -> str | None:
        """Return a trade id, or None if this item cannot be looked up live.

        An unresolved name is not an error: the item still shows on the
        dashboard, just flagged as paper-only and capped in confidence.
        """
        if ninja_trade_id:
            return ninja_trade_id
        key = normalize_name(name)
        found = self._mapping.get(key)
        if found is None:
            self.misses.add(name)
        return found
