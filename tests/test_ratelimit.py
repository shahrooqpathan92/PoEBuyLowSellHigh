from __future__ import annotations

import pytest

from poeflip.ratelimit import AdaptiveRateLimiter, parse_rule_header

from .conftest import FakeClock


def make_limiter(clock: FakeClock, **kwargs) -> AdaptiveRateLimiter:
    return AdaptiveRateLimiter(time_fn=clock.now, sleep_fn=clock.sleep, **kwargs)


class TestParseRuleHeader:
    def test_parses_multiple_rules(self):
        assert parse_rule_header("7:15:60,15:90:120,45:300:1800") == [
            (7, 15, 60),
            (15, 90, 120),
            (45, 300, 1800),
        ]

    def test_ignores_malformed_chunks(self):
        assert parse_rule_header("7:15:60,garbage,3:4") == [(7, 15, 60)]

    def test_handles_an_empty_header(self):
        assert parse_rule_header("") == []


class TestColdStart:
    async def test_first_request_is_immediate(self, clock):
        limiter = make_limiter(clock, cold_start_interval=10.0)
        await limiter.acquire()
        assert clock.slept == []

    async def test_second_request_creeps_until_limits_are_known(self, clock):
        limiter = make_limiter(clock, cold_start_interval=10.0)
        await limiter.acquire()
        await limiter.acquire()
        assert clock.slept == [10.0]


class TestPolicyThrottling:
    async def test_stays_under_the_safety_factor(self, clock):
        limiter = make_limiter(clock, safety_factor=0.8)
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "0:15:0"})

        # 80% of 10 is 8 requests before the window has to roll over.
        for _ in range(8):
            await limiter.acquire()
        assert clock.slept == []

        await limiter.acquire()
        assert clock.slept == [15.0]

    async def test_always_allows_at_least_one_request(self, clock):
        limiter = make_limiter(clock, safety_factor=0.1)
        limiter.observe({"X-Rate-Limit-Ip": "2:30:60", "X-Rate-Limit-Ip-State": "0:30:0"})
        await limiter.acquire()
        assert clock.slept == []

    async def test_the_tightest_rule_wins(self, clock):
        limiter = make_limiter(clock, safety_factor=1.0)
        limiter.observe(
            {
                "X-Rate-Limit-Ip": "5:10:60,6:600:120",
                "X-Rate-Limit-Ip-State": "0:10:0,0:600:0",
            }
        )
        for _ in range(5):
            await limiter.acquire()
        await limiter.acquire()  # sixth trips the 10s rule first
        assert clock.slept == [10.0]
        await limiter.acquire()  # seventh now trips the 600s rule
        assert clock.slept[-1] == pytest.approx(600.0 - 10.0)


class TestReconciliation:
    async def test_trusts_a_higher_server_count(self, clock):
        """Another client sharing our IP has already spent most of the budget."""
        limiter = make_limiter(clock, safety_factor=0.8)
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "8:15:0"})
        await limiter.acquire()
        assert clock.slept == [15.0]

    async def test_does_not_discard_our_own_hits(self, clock):
        limiter = make_limiter(clock, safety_factor=0.8)
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "0:15:0"})
        for _ in range(8):
            await limiter.acquire()
        # The server confirms a lower count than we tracked; we keep ours.
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "2:15:0"})
        await limiter.acquire()
        assert clock.slept == [15.0]


class TestPenalties:
    async def test_an_active_penalty_pauses_everything(self, clock):
        limiter = make_limiter(clock)
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "10:15:45"})
        await limiter.acquire()
        assert clock.slept[0] == pytest.approx(45.0)

    async def test_restrict_blocks_for_the_requested_time(self, clock):
        limiter = make_limiter(clock)
        limiter.restrict(30.0)
        await limiter.acquire()
        assert clock.slept == [30.0]

    async def test_restrict_never_shortens_an_existing_pause(self, clock):
        limiter = make_limiter(clock)
        limiter.restrict(60.0)
        limiter.restrict(5.0)
        await limiter.acquire()
        assert clock.slept == [60.0]


class TestSnapshot:
    async def test_reports_current_usage(self, clock):
        limiter = make_limiter(clock)
        limiter.observe({"X-Rate-Limit-Ip": "10:15:60", "X-Rate-Limit-Ip-State": "0:15:0"})
        await limiter.acquire()
        (state,) = limiter.snapshot()
        assert (state.name, state.hits, state.max_hits, state.window_s) == ("ip-15", 1, 10, 15)
        assert state.utilization == pytest.approx(0.1)

    def test_is_empty_before_any_response(self, clock):
        assert make_limiter(clock).snapshot() == []
