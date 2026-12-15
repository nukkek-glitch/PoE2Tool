"""Client-side rate limiting driven by GGG's X-Rate-Limit-* response headers.

GGG publishes its limits on every response:

    X-Rate-Limit-Policy: trade-search-request-limit
    X-Rate-Limit-Rules: Ip,Account
    X-Rate-Limit-Ip: 8:10:60,15:60:120,60:300:1800      (max hits : period s : penalty s)
    X-Rate-Limit-Ip-State: 1:10:0,1:60:0,1:300:0        (current hits : period s : active penalty s)

Breaking a rule earns a timeout that grows with repeat offences, so the limiter
stays one request under every known rule instead of probing the edge. Requests
are grouped by "kind" (search / fetch / exchange / data); each kind maps to the
policy the server reports for it.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Mapping


@dataclass
class Rule:
    max_hits: int
    period: float
    penalty: float


@dataclass
class _KindState:
    rules: list[Rule] = field(default_factory=list)
    history: deque = field(default_factory=deque)  # timestamps of our requests
    blocked_until: float = 0.0


# Until the first response tells us the real rules, be very conservative.
DEFAULT_RULES = [Rule(max_hits=1, period=4.0, penalty=0.0)]


def parse_rules(value: str) -> list[Rule]:
    rules = []
    for part in value.split(","):
        bits = part.strip().split(":")
        if len(bits) != 3:
            continue
        try:
            rules.append(Rule(int(bits[0]), float(bits[1]), float(bits[2])))
        except ValueError:
            continue
    return rules


def parse_state(value: str) -> list[tuple[int, float, float]]:
    out = []
    for part in value.split(","):
        bits = part.strip().split(":")
        if len(bits) != 3:
            continue
        try:
            out.append((int(bits[0]), float(bits[1]), float(bits[2])))
        except ValueError:
            continue
    return out


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._kinds: dict[str, _KindState] = {}
        # Human-readable status for the UI ("waiting 12s (trade search limit)").
        self.status: str = ""
        # Latest server-reported (hits, max, period) per kind, for showing the budget.
        self.server_state: dict[str, list[tuple[int, int, float]]] = {}

    def _state(self, kind: str) -> _KindState:
        st = self._kinds.get(kind)
        if st is None:
            st = self._kinds[kind] = _KindState(rules=list(DEFAULT_RULES))
        return st

    def wait_time(self, kind: str) -> float:
        """Seconds until a request of this kind may be sent without breaking a rule."""
        now = self._clock()
        st = self._state(kind)
        wait = max(0.0, st.blocked_until - now)
        # Keep history as long as the longest rule (GGG has a 6-hour search rule).
        window = max((r.period for r in st.rules), default=0.0)
        while st.history and st.history[0] < now - window:
            st.history.popleft()
        for rule in st.rules:
            allowed = max(1, rule.max_hits - 1)  # keep one hit of headroom
            recent = [t for t in st.history if t > now - rule.period]
            if len(recent) >= allowed:
                # The oldest hit that must expire before we are under the limit again.
                oldest_needed = recent[len(recent) - allowed]
                wait = max(wait, oldest_needed + rule.period - now + 0.05)
        return wait

    def acquire(self, kind: str) -> None:
        """Block until a request may be sent, then record it."""
        while True:
            with self._lock:
                wait = self.wait_time(kind)
                if wait <= 0:
                    self._state(kind).history.append(self._clock())
                    self.status = ""
                    return
                self.status = f"waiting {wait:.0f}s for the trade site's {kind} rate limit"
            self._sleep(min(wait, 5.0))

    def update(self, kind: str, headers: Mapping[str, str], status_code: int | None = None) -> None:
        """Learn rules and current server-side counts from a response."""
        h = {k.lower(): v for k, v in headers.items()}
        now = self._clock()
        with self._lock:
            st = self._state(kind)
            rule_names = [r.strip() for r in h.get("x-rate-limit-rules", "").split(",") if r.strip()]
            new_rules: list[Rule] = []
            budget: list[tuple[int, int, float]] = []
            for name in rule_names:
                rules = parse_rules(h.get(f"x-rate-limit-{name.lower()}", ""))
                states = parse_state(h.get(f"x-rate-limit-{name.lower()}-state", ""))
                new_rules.extend(rules)
                for rule, (hits, _, _) in zip(rules, states):
                    budget.append((hits, rule.max_hits, rule.period))
                for hits, period, restricted in states:
                    if restricted > 0:
                        st.blocked_until = max(st.blocked_until, now + restricted)
                    # Another program (or your browser on the trade site) shares this
                    # limit. If the server counted more hits than we did, pad our history.
                    ours = sum(1 for t in st.history if t > now - period)
                    for _ in range(max(0, hits - ours)):
                        st.history.append(now)
            if new_rules:
                st.rules = new_rules
            if budget:
                self.server_state[kind] = budget
            retry_after = h.get("retry-after")
            if retry_after:
                try:
                    st.blocked_until = max(st.blocked_until, now + float(retry_after))
                except ValueError:
                    pass
            elif status_code == 429:
                st.blocked_until = max(st.blocked_until, now + 60.0)
            # Keep history sorted after padding.
            st.history = deque(sorted(st.history))


    def budget_text(self, kind: str = "search") -> str:
        """e.g. "searches: 29/600 per 6h" for the longest window GGG reported."""
        state = self.server_state.get(kind)
        if not state:
            return ""
        hits, max_hits, period = max(state, key=lambda t: t[2])
        span = f"{period / 3600:g}h" if period >= 3600 else f"{period / 60:g}min" if period >= 60 else f"{period:g}s"
        return f"{kind}es: {hits}/{max_hits} per {span}" if kind == "search" else f"{kind}: {hits}/{max_hits} per {span}"
