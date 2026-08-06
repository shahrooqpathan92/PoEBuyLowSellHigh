from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from poeflip.app import create_app, resolve_league
from poeflip.clients.fixtures import FixtureNinjaClient
from poeflip.config import Settings, pick_default_league

from .conftest import DIVINE_CHAOS, FIXTURE_LEAGUE


@pytest.fixture
def client(settings: Settings):
    # The lifespan starts the scan loop in the background rather than blocking
    # startup on it, so wait for the first sweep to land before asserting.
    with TestClient(create_app(settings)) as test_client:
        for _ in range(50):
            if test_client.get("/api/status").json()["scanned_items"] > 0:
                break
        else:
            pytest.fail("the first poe.ninja scan never completed")
        yield test_client


class TestPickDefaultLeague:
    def test_prefers_the_current_challenge_league(self):
        assert pick_default_league([FIXTURE_LEAGUE, "Hardcore Settlers", "Standard"]) == FIXTURE_LEAGUE

    def test_skips_every_permanent_and_ssf_variant(self):
        names = ["Standard", "Hardcore", "SSF Standard", "Ruthless", FIXTURE_LEAGUE]
        assert pick_default_league(names) == FIXTURE_LEAGUE

    def test_falls_back_to_the_first_entry(self):
        assert pick_default_league(["Standard", "Hardcore"]) == "Standard"

    def test_handles_an_empty_list(self):
        assert pick_default_league([]) is None


class TestResolveLeague:
    async def test_uses_the_configured_league(self, settings):
        resolved = await resolve_league(settings, FixtureNinjaClient(settings.fixtures_dir))
        assert resolved == FIXTURE_LEAGUE

    async def test_auto_detects_when_unset(self, settings):
        auto = settings.model_copy(update={"league": None})
        assert await resolve_league(auto, FixtureNinjaClient(auto.fixtures_dir)) == FIXTURE_LEAGUE

    async def test_falls_back_to_standard_when_ninja_is_down(self, settings):
        class BrokenNinja:
            async def get_leagues(self):
                raise RuntimeError("down")

            async def get_overview(self, league, item_class):
                return []

            async def aclose(self):
                return None

        auto = settings.model_copy(update={"league": None})
        assert await resolve_league(auto, BrokenNinja()) == "Standard"


class TestEndpoints:
    def test_serves_the_dashboard(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "Buy Low" in response.text

    def test_serves_static_assets(self, client):
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/style.css").status_code == 200

    def test_opportunities_are_populated(self, client):
        payload = client.get("/api/opportunities").json()
        assert payload["league"] == FIXTURE_LEAGUE
        assert payload["count"] > 0
        assert payload["divine_rate"] == pytest.approx(DIVINE_CHAOS)

    def test_opportunity_rows_carry_what_the_ui_needs(self, client):
        items = client.get("/api/opportunities").json()["items"]
        row = next(i for i in items if i["name"] == "Divine Orb")
        for field in (
            "name",
            "item_class",
            "chaos_value",
            "confidence",
            "grade",
            "verified",
            "breakdown",
            "bid_listings",
            "patient_margin_pct",
        ):
            assert field in row
        assert row["grade"] in {"A", "B", "C", "D", "F"}
        assert "components" in row["breakdown"]

    def test_status_reports_health(self, client):
        status = client.get("/api/status").json()
        assert status["league"] == FIXTURE_LEAGUE
        assert status["mock"] is True
        assert status["ninja_ok"] is True
        assert status["scanned_items"] > 0
        assert status["errors"] == []

    def test_leagues_are_listed(self, client):
        leagues = client.get("/api/leagues").json()["leagues"]
        assert [league["name"] for league in leagues][0] == FIXTURE_LEAGUE


class TestMockModeIsSelfContained:
    def test_no_live_clients_are_constructed(self, settings):
        from poeflip.app import build_clients
        from poeflip.clients.fixtures import FixtureNinjaClient, FixtureTradeClient

        ninja, trade = build_clients(settings)
        assert isinstance(ninja, FixtureNinjaClient)
        assert isinstance(trade, FixtureTradeClient)

    def test_live_mode_builds_real_clients(self, settings):
        from poeflip.app import build_clients
        from poeflip.clients.ninja import NinjaClient
        from poeflip.clients.trade import TradeClient

        ninja, trade = build_clients(settings.model_copy(update={"mock": False}))
        assert isinstance(ninja, NinjaClient)
        assert isinstance(trade, TradeClient)
