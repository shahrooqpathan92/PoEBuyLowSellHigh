"""Self-throttling against the trade API's advertised limits.

GGG publishes the active limits on every response and expects clients to obey
them; exceeding one earns a timed ban for the whole IP, which would take the
user's browser down with it. So rather than guessing a safe interval we read the
rules off each response and stay a configurable fraction under every window.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from .models import PolicyState

log = logging.getLogger(__name__)

# Rule groups the trade API applies. Each has a matching "-State" header.
RULE_GROUPS = ("Ip", "Account", "Client")


@dataclass(slots=True)
class Policy:
    """One advertised rule, e.g. "at most 15 hits per 90 seconds"."""

    name: str
    max_hits: int
    window_s: int
    penalty_s: int = 0
    hits: deque[float] = field(default_factory=deque)

    def prune(self, now: float) -> None:
        cutoff = now - self.window_s
        while self.hits and self.hits[0] <= cutoff:
            self.hits.popleft()

    def effective_max(self, safety_factor: float) -> int:
        # Always allow at least one request, or a tight rule would deadlock us.
        return max(1, int(self.max_hits * safety_factor))


def parse_rule_header(value: str) -> list[tuple[int, int, int]]:
    """Parse ``"7:15:60,15:90:120"`` into ``[(hits, window, penalty), ...]``."""
    rules: list[tuple[int, int, int]] = []
    for chunk in value.split(","):
        parts = chunk.strip().split(":")
        if len(parts) != 3:
            continue
        try:
            rules.append((int(parts[0]), int(parts[1]), int(parts[2])))
        except ValueError:
            continue
    return rules


class AdaptiveRateLimiter:
    """Token-bucket-ish limiter driven by response headers.

    The clock and sleep function are injectable so tests can exercise multi-hour
    windows instantly.
    """

    def __init__(
        self,
        safety_factor: float = 0.8,
        cold_start_interval: float = 10.0,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._safety = safety_factor
        self._cold_start = cold_start_interval
        self._now = time_fn
        self._sleep = sleep_fn or asyncio.sleep
        self._policies: dict[str, Policy] = {}
        self._restricted_until = 0.0
        self._last_request = 0.0
        self._lock = asyncio.Lock()

    @property
    def has_policies(self) -> bool:
        return bool(self._policies)

    def observe(self, headers: Mapping[str, str]) -> None:
        """Update the known rules and usage from a response's headers."""
        for group in RULE_GROUPS:
            rules_header = headers.get(f"X-Rate-Limit-{group}")
            if not rules_header:
                continue
            rules = parse_rule_header(rules_header)
            states = parse_rule_header(headers.get(f"X-Rate-Limit-{group}-State", "") or "")
            now = self._now()
            for index, (max_hits, window_s, penalty_s) in enumerate(rules):
                key = f"{group.lower()}-{window_s}"
                policy = self._policies.get(key)
                if policy is None:
                    policy = Policy(name=key, max_hits=max_hits, window_s=window_s)
                    self._policies[key] = policy
                policy.max_hits = max_hits
                policy.window_s = window_s
                policy.penalty_s = penalty_s
                if index < len(states):
                    current, _, active_penalty = states[index]
                    self._reconcile(policy, current, now)
                    if active_penalty > 0:
                        self.restrict(float(active_penalty))

    def _reconcile(self, policy: Policy, server_hits: int, now: float) -> None:
        """Trust the server's count when it exceeds ours.

        The IP budget is shared with anything else the user is running --
        their browser on the trade site, another tool -- so our own tally can
        undercount. Padding with timestamps of *now* is the conservative
        reading, since those phantom hits then occupy the window longest.
        """
        policy.prune(now)
        missing = server_hits - len(policy.hits)
        for _ in range(max(0, missing)):
            policy.hits.append(now)

    def restrict(self, seconds: float) -> None:
        """Block all requests for ``seconds`` (a 429, or an active penalty)."""
        until = self._now() + seconds
        if until > self._restricted_until:
            self._restricted_until = until
            log.warning("rate limited: pausing trade requests for %.0fs", seconds)

    def _delay_for(self, now: float) -> float:
        delay = max(0.0, self._restricted_until - now)
        if not self._policies:
            # Nothing advertised yet: creep along until the first response
            # teaches us the real budget.
            return max(delay, self._last_request + self._cold_start - now if self._last_request else delay)
        for policy in self._policies.values():
            policy.prune(now)
            limit = policy.effective_max(self._safety)
            if len(policy.hits) < limit:
                continue
            # Wait for the oldest hit that still blocks us to age out.
            oldest_blocking = policy.hits[len(policy.hits) - limit]
            delay = max(delay, oldest_blocking + policy.window_s - now)
        return max(0.0, delay)

    async def acquire(self) -> None:
        """Block until issuing one request keeps every window under budget."""
        async with self._lock:
            while True:
                now = self._now()
                delay = self._delay_for(now)
                if delay <= 0:
                    break
                await self._sleep(delay)
            now = self._now()
            self._last_request = now
            for policy in self._policies.values():
                policy.hits.append(now)

    def snapshot(self) -> list[PolicyState]:
        now = self._now()
        states: list[PolicyState] = []
        for policy in sorted(self._policies.values(), key=lambda p: p.window_s):
            policy.prune(now)
            states.append(
                PolicyState(
                    name=policy.name,
                    hits=len(policy.hits),
                    max_hits=policy.max_hits,
                    window_s=policy.window_s,
                    restricted_until=max(0.0, self._restricted_until - now),
                )
            )
        return states
