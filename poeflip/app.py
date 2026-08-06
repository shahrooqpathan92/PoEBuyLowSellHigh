"""FastAPI wiring: background loops in the lifespan, JSON for the dashboard."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .clients.base import NinjaClientProto, TradeClientProto
from .clients.fixtures import FixtureNinjaClient, FixtureTradeClient
from .clients.ninja import NinjaClient
from .clients.trade import TradeClient
from .config import Settings, pick_default_league
from .pipeline import Pipeline
from .store import MarketStore

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


def build_clients(settings: Settings) -> tuple[NinjaClientProto, TradeClientProto]:
    if settings.mock:
        return (
            FixtureNinjaClient(settings.fixtures_dir),
            FixtureTradeClient(settings.fixtures_dir),
        )
    return NinjaClient(settings), TradeClient(settings)


async def resolve_league(settings: Settings, ninja: NinjaClientProto) -> str:
    """Use the configured league, else the current challenge league."""
    if settings.league:
        return settings.league
    try:
        leagues = await ninja.get_leagues()
    except Exception as exc:
        log.warning("could not list leagues (%s); falling back to Standard", exc)
        return "Standard"
    chosen = pick_default_league([league.name for league in leagues])
    return chosen or "Standard"


def create_app(settings: Settings) -> FastAPI:
    store = MarketStore()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ninja, trade = build_clients(settings)
        league = await resolve_league(settings, ninja)
        pipeline = Pipeline(settings, ninja, trade, store, league)
        app.state.pipeline = pipeline
        app.state.ninja = ninja
        app.state.trade = trade
        await store.update_status(league=league, mock=settings.mock)

        tasks = [
            asyncio.create_task(pipeline.scan_loop(), name="ninja-scan"),
            asyncio.create_task(pipeline.verify_loop(), name="trade-verify"),
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await ninja.aclose()
            await trade.aclose()

    app = FastAPI(title="PoE Buy Low / Sell High", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/opportunities")
    async def opportunities() -> dict[str, object]:
        return await store.as_json()

    @app.get("/api/status")
    async def status() -> dict[str, object]:
        current = await store.status()
        trade = getattr(app.state, "trade", None)
        if trade is not None:
            current.rate_limit = trade.rate_limit_snapshot()
        payload = asdict(current)
        payload["contact_placeholder"] = settings.contact_is_placeholder
        return payload

    @app.get("/api/leagues")
    async def leagues() -> dict[str, object]:
        ninja = getattr(app.state, "ninja", None)
        if ninja is None:
            return {"leagues": []}
        try:
            found = await ninja.get_leagues()
        except Exception as exc:
            return {"leagues": [], "error": str(exc)}
        return {"leagues": [asdict(league) for league in found]}

    return app
