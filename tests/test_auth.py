from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from poeflip.app import create_app
from poeflip.config import Settings


def header_for(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def secured(settings: Settings):
    guarded = settings.model_copy(
        update={"auth_user": "exile", "auth_password": "chaosorb", "host": "0.0.0.0"}
    )
    with TestClient(create_app(guarded)) as client:
        yield client


class TestPublicBindingDetection:
    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
    def test_loopback_is_not_public(self, host):
        assert Settings(host=host).is_publicly_bound is False

    @pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10"])
    def test_anything_else_is_public(self, host):
        assert Settings(host=host).is_publicly_bound is True


class TestWithoutAPassword:
    def test_everything_stays_open(self, settings):
        with TestClient(create_app(settings)) as client:
            assert client.get("/").status_code == 200
            assert client.get("/api/opportunities").status_code == 200

    def test_a_public_bind_without_a_password_is_logged(self, settings, caplog):
        exposed = settings.model_copy(update={"host": "0.0.0.0"})
        with caplog.at_level("WARNING"):
            create_app(exposed)
        assert any("no password set" in record.message for record in caplog.records)


class TestWithAPassword:
    def test_the_dashboard_requires_credentials(self, secured):
        response = secured.get("/")
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"].startswith("Basic")

    def test_the_api_requires_credentials(self, secured):
        assert secured.get("/api/opportunities").status_code == 401
        assert secured.get("/api/status").status_code == 401

    def test_static_assets_require_credentials(self, secured):
        """Middleware, not a route dependency, so the mount is covered too."""
        assert secured.get("/static/app.js").status_code == 401

    def test_correct_credentials_are_accepted(self, secured):
        response = secured.get("/", headers=header_for("exile", "chaosorb"))
        assert response.status_code == 200
        assert "Buy Low" in response.text

    def test_a_wrong_password_is_rejected(self, secured):
        assert secured.get("/", headers=header_for("exile", "wrong")).status_code == 401

    def test_a_wrong_username_is_rejected(self, secured):
        assert secured.get("/", headers=header_for("someone", "chaosorb")).status_code == 401

    @pytest.mark.parametrize(
        "header",
        ["", "Bearer abc", "Basic", "Basic !!!not-base64!!!", "Basic " + base64.b64encode(b"nocolon").decode()],
    )
    def test_malformed_headers_are_rejected_without_raising(self, secured, header):
        assert secured.get("/", headers={"Authorization": header}).status_code == 401

    def test_health_stays_reachable_for_platform_probes(self, secured):
        response = secured.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"ok": True}
