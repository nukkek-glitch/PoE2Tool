from poe2pricer.ratelimit import RateLimiter, parse_rules


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def headers(rules="5:10:60", state="1:10:0"):
    return {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": rules, "X-Rate-Limit-Ip-State": state}


def test_parse_rules():
    rules = parse_rules("8:10:60,15:60:120")
    assert [(r.max_hits, r.period) for r in rules] == [(8, 10.0), (15, 60.0)]


def test_conservative_until_headers_seen():
    clock = FakeClock()
    rl = RateLimiter(clock, clock.sleep)
    rl.acquire("search")
    start = clock.t
    rl.acquire("search")
    assert clock.t - start >= 4.0  # default: one request per 4 s


def test_stays_one_under_the_limit():
    clock = FakeClock()
    rl = RateLimiter(clock, clock.sleep)
    rl.acquire("search")
    rl.update("search", headers("5:10:60", "1:10:0"))
    start = clock.t
    for _ in range(3):  # 4 total within the window is allowed (limit 5, headroom 1)
        rl.acquire("search")
    assert clock.t == start
    rl.acquire("search")  # 5th must wait for the window to roll
    assert clock.t - start >= 10.0


def test_server_count_from_other_clients_is_respected():
    clock = FakeClock()
    rl = RateLimiter(clock, clock.sleep)
    rl.acquire("search")
    # Server says 4 hits already (e.g. you were using the trade site in a browser).
    rl.update("search", headers("5:10:60", "4:10:0"))
    start = clock.t
    rl.acquire("search")
    assert clock.t - start >= 9.0


def test_retry_after_and_restriction_block():
    clock = FakeClock()
    rl = RateLimiter(clock, clock.sleep)
    rl.update("fetch", {"Retry-After": "30"}, 429)
    assert rl.wait_time("fetch") >= 29
    rl2 = RateLimiter(clock, clock.sleep)
    rl2.update("fetch", headers("5:10:60", "6:10:60"))
    assert rl2.wait_time("fetch") >= 59


def test_kinds_are_independent():
    clock = FakeClock()
    rl = RateLimiter(clock, clock.sleep)
    rl.acquire("search")
    start = clock.t
    rl.acquire("fetch")
    assert clock.t == start
