"""Client interfaces.

Both the live and fixture implementations satisfy these, which is what lets
``--mock`` exercise the entire pipeline without touching the network.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import ItemClass, League, LiveMarket, NinjaLine, PolicyState


@runtime_checkable
class NinjaClientProto(Protocol):
    async def get_leagues(self) -> list[League]: ...

    async def get_overview(self, league: str, item_class: ItemClass) -> list[NinjaLine]: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class TradeClientProto(Protocol):
    async def get_static_ids(self) -> dict[str, str]:
        """Return a mapping of normalized item name -> bulk exchange trade id."""
        ...

    async def fetch_book(self, league: str, trade_id: str) -> LiveMarket: ...

    def rate_limit_snapshot(self) -> list[PolicyState]: ...

    async def aclose(self) -> None: ...
