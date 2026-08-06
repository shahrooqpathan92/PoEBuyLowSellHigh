from __future__ import annotations

import httpx
import pytest

from poeflip.clients.trade import ASK, BID, TradeClient, TradeError, parse_exchange_side
from poeflip.ratelimit import AdaptiveRateLimiter

from .conftest import FakeClock


def make_client(settings, handler, clock: FakeClock | None = None) -> TradeClient:
    """A trade client whose rate limiter runs on a fake clock."""
    clock = clock or FakeClock()
    return TradeClient(
        settings,
        httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="https://www.pathofexile.com"
        ),
        limiter=AdaptiveRateLimiter(
            cold_start_interval=10.0, time_fn=clock.now, sleep_fn=clock.sleep
        ),
    )


def make_payload(offers: list[tuple[dict, dict]], total: int | None = None) -> dict:
    return {
        "total": total if total is not None else len(offers),
        "result": {
            f"x{i}": {
                "listing": {
                    "account": {"name": f"Acct{i}"},
                    "offers": [{"exchange": exchange, "item": item}],
                }
            }
            for i, (exchange, item) in enumerate(offers)
        },
    }


class TestAskSide:
    """have=chaos, want=item: these listers hold the item and want chaos."""

    def test_price_is_chaos_per_unit(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        assert side.best_price == pytest.approx(179.0)

    def test_divides_out_stacked_offers(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        # One listing quotes 362 chaos for 2 divine.
        assert any(o.price_chaos == pytest.approx(181.0) for o in side.offers)

    def test_stock_is_already_in_units(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        cheapest = side.offers[0]
        assert cheapest.stock_units == pytest.approx(8.0)

    def test_sorts_cheapest_first(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        prices = [o.price_chaos for o in side.offers]
        assert prices == sorted(prices)

    def test_reports_the_servers_total_not_the_page_size(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        assert side.listing_count == 5
        assert side.listing_total == 465


class TestBidSide:
    """have=item, want=chaos: these listers hold chaos and want the item."""

    def test_price_is_chaos_per_unit(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_sell_divine.json"), BID)
        assert side.best_price == pytest.approx(177.0)

    def test_converts_chaos_stock_into_units_they_will_absorb(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_sell_divine.json"), BID)
        best = side.offers[0]
        # 3540 chaos of budget at 177 chaos each buys 20 divine.
        assert best.stock_units == pytest.approx(20.0)

    def test_handles_stacked_ratios(self):
        # "350 chaos for 2 divine" is 175 per divine, and 5250 chaos absorbs 30.
        payload = make_payload(
            [({"currency": "divine", "amount": 2}, {"currency": "chaos", "amount": 350, "stock": 5250})]
        )
        (offer,) = parse_exchange_side(payload, BID).offers
        assert offer.price_chaos == pytest.approx(175.0)
        assert offer.stock_units == pytest.approx(30.0)

    def test_sorts_richest_first(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_sell_divine.json"), BID)
        prices = [o.price_chaos for o in side.offers]
        assert prices == sorted(prices, reverse=True)


class TestParsingEdgeCases:
    def test_empty_book(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_empty.json"), ASK)
        assert side.offers == []
        assert side.best_price is None
        assert side.listing_total == 0

    def test_skips_zero_and_missing_amounts(self):
        payload = make_payload(
            [
                ({"currency": "chaos", "amount": 0}, {"currency": "x", "amount": 1, "stock": 5}),
                ({"currency": "chaos", "amount": 10}, {"currency": "x", "amount": 0, "stock": 5}),
                ({"currency": "chaos", "amount": 10}, {"currency": "x", "amount": 1, "stock": 0}),
                ({"currency": "chaos", "amount": 10}, {"currency": "x", "amount": 1, "stock": 3}),
            ]
        )
        offers = parse_exchange_side(payload, ASK).offers
        assert len(offers) == 1
        assert offers[0].price_chaos == pytest.approx(10.0)

    def test_tolerates_a_list_shaped_result(self):
        payload = {
            "total": 1,
            "result": [
                {
                    "listing": {
                        "account": {"name": "A"},
                        "offers": [
                            {
                                "exchange": {"currency": "chaos", "amount": 4},
                                "item": {"currency": "x", "amount": 1, "stock": 2},
                            }
                        ],
                    }
                }
            ],
        }
        assert parse_exchange_side(payload, ASK).best_price == pytest.approx(4.0)

    def test_keeps_the_account_name_for_context(self, load_fixture):
        side = parse_exchange_side(load_fixture("exchange_buy_divine.json"), ASK)
        assert side.offers[0].account == "TradeBot_A"


class TestTradeClientHttp:
    async def test_fetches_both_directions(self, settings):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            seen.append(json.loads(request.content)["query"])
            payload = make_payload(
                [({"currency": "chaos", "amount": 5}, {"currency": "x", "amount": 1, "stock": 9})]
            )
            return httpx.Response(200, json=payload)

        client = make_client(settings, handler)
        market = await client.fetch_book("Settlers", "widget")
        assert seen[0]["have"] == ["chaos"] and seen[0]["want"] == ["widget"]
        assert seen[1]["have"] == ["widget"] and seen[1]["want"] == ["chaos"]
        assert market.ask.best_price == pytest.approx(5.0)
        await client.aclose()

    async def test_url_encodes_league_names_with_spaces(self, settings):
        paths: list[bytes] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.raw_path)
            return httpx.Response(200, json={"result": {}, "total": 0})

        client = make_client(settings, handler)
        await client.fetch_book("Settlers of Kalguur", "widget")
        assert paths[0] == b"/api/trade/exchange/Settlers%20of%20Kalguur"
        await client.aclose()

    async def test_paces_requests_using_the_advertised_limits(self, settings):
        clock = FakeClock()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"result": {}, "total": 0},
                headers={"X-Rate-Limit-Ip": "2:60:120", "X-Rate-Limit-Ip-State": "1:60:0"},
            )

        client = make_client(settings, handler, clock)
        await client.fetch_book("Settlers", "widget")
        # 80% of 2 allows one request per window, so the second waits it out.
        assert clock.slept and clock.slept[-1] == pytest.approx(60.0)
        await client.aclose()

    async def test_backs_off_and_retries_on_429(self, settings):
        clock = FakeClock()
        responses = [
            httpx.Response(429, headers={"Retry-After": "12"}),
            httpx.Response(200, json={"result": {}, "total": 0}),
            httpx.Response(200, json={"result": {}, "total": 0}),
        ]

        client = make_client(settings, lambda r: responses.pop(0), clock)
        market = await client.fetch_book("Settlers", "widget")
        assert pytest.approx(12.0) in clock.slept
        assert market.ask.offers == []
        assert not responses  # all three responses were consumed
        await client.aclose()

    async def test_gives_up_if_rate_limited_repeatedly(self, settings):
        clock = FakeClock()
        client = make_client(
            settings,
            lambda r: httpx.Response(429, headers={"Retry-After": "5"}),
            clock,
        )
        with pytest.raises(TradeError, match="rate limited"):
            await client.fetch_book("Settlers", "widget")
        await client.aclose()

    async def test_raises_on_a_hard_error(self, settings):
        client = make_client(settings, lambda r: httpx.Response(400, text="bad id"))
        with pytest.raises(TradeError):
            await client.fetch_book("Settlers", "nonsense")
        await client.aclose()

    async def test_caches_static_data_on_disk(self, settings, load_fixture):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(200, json=load_fixture("trade_data_static.json"))

        first = make_client(settings, handler)
        mapping = await first.get_static_ids()
        assert mapping["mirror scarab"] == "mirror-scarab"
        await first.aclose()

        second = make_client(settings, handler)  # a fresh process still hits the disk cache
        assert await second.get_static_ids() == mapping
        assert len(calls) == 1
        await second.aclose()
