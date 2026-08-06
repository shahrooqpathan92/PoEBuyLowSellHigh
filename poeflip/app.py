"""FastAPI wiring: background loops in the lifespan, JSON for the dashboard."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import secrets
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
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
HEALTH_PATH = "/api/health"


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


def _credentials_match(header: str | None, user: str, password: str) -> bool:
    """Check an HTTP Basic header without leaking timing information."""
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    supplied_user, _, supplied_password = decoded.partition(":")
    # Compare both halves unconditionally so a wrong username costs the same
    # as a wrong password.
    user_ok = secrets.compare_digest(supplied_user, user)
    password_ok = secrets.compare_digest(supplied_password, password)
    return user_ok and password_ok


def install_auth(app: FastAPI, settings: Settings) -> None:
    """Require HTTP Basic on every route when a password is configured.

    Applied as middleware rather than a per-route dependency so the static
    assets are covered too, not just the API.
    """
    password = settings.auth_password
    if not password:
        if settings.is_publicly_bound:
            log.warning(
                "listening on %s with no password set: anyone who reaches this "
                "address can view the dashboard. Set POEFLIP_AUTH_PASSWORD.",
                settings.host,
            )
        return

    @app.middleware("http")
    async def require_basic_auth(request: Request, call_next):
        # Container and platform health probes cannot carry credentials, and
        # this endpoint reveals nothing beyond "the process is up".
        if request.url.path == HEALTH_PATH:
            return await call_next(request)
        if _credentials_match(
            request.headers.get("Authorization"), settings.auth_user, password
        ):
            return await call_next(request)
        return Response(
            status_code=401,
            content="Authentication required.",
            headers={"WWW-Authenticate": 'Basic realm="poeflip"'},
        )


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
    install_auth(app, settings)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get(HEALTH_PATH, include_in_schema=False)
    async def health() -> dict[str, object]:
        """Liveness only. Deliberately says nothing about the market data,
        so that a poe.ninja outage does not make the platform kill the app."""
        return {"ok": True}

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
