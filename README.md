# PoE Buy Low / Sell High

A local dashboard for Path of Exile 1 hideout warriors. It scans the bulk
exchange for items you can buy below market and re-sell above it, and grades
each one by whether the trade will actually complete.

The grade is the point. Any tool can subtract two numbers and show you a 40%
spread. Most of those spreads are unreachable: the item has three buyers, or
the top listing is a stale tab nobody answers, or the price is mid-crash. This
one is built to tell you the difference between a margin and an opportunity.

![dashboard](docs/dashboard.png)

## How it decides

Two tiers, because the two data sources have opposite strengths.

**poe.ninja** is cheap to query and covers everything, but it is an average over
the last few minutes and it cannot tell you who is standing there right now. It
is used to sweep every bulk-tradeable class — currency, fragments, scarabs,
essences, oils, fossils, delirium orbs, omens, tattoos and divination cards —
and nominate candidates, ranked by paper spread weighted by traded volume.
Around 780 items in a live league.

It exposes two views, and the tool reads both. The *exchange* overview covers
every class and reports how much chaos actually changed hands, plus each item's
bulk-exchange trade id. The *stash currency* overview covers only currency and
fragments but reports both sides of the pair, which is the only published source
of a spread. The two are merged, with guards: a side backed by fewer than three
listings is discarded rather than believed, and if the two endpoints disagree
about an item's price by more than a third the spread is dropped entirely. Both
guards exist because live data violated them — one Simulacrum listing at 40c
against 465 listings bidding 4.4c would otherwise have shown up as a 790%
margin at the top of the table.

**The official trade API** shows the real order book, but it is rate limited, so
it cannot sweep anything. It is spent on the top ~20 candidates, two requests
each: one for people selling the item, one for people buying it. Those get
re-checked continuously, so the numbers on screen stay live.

From the real book, two margins are computed:

- **Patient** — you post your own buy order just above the best bid and your own
  sell order just under the best ask, then wait. This is the hideout warrior
  number, and it is the default sort.
- **Instant** — you cross the spread in both directions right now. This is
  usually negative, which is the honest answer: that is the spread working
  against you.

Prices are depth-weighted over a configurable trade size (200c by default)
rather than taken from the top of the book, so they reflect what you would pay
to actually move that volume.

## The confidence rating

Scored 0–100 and graded A–F. Hover any grade in the dashboard for the full
breakdown. Roughly:

| Signal | Weight | Why |
|---|---|---|
| People buying | 25 | The direct answer to "does it really sell" |
| People selling | 15 | Whether you can build a position at all |
| Depth of demand | 15 | One buyer with a cliff behind them is not a market |
| Spread plausibility | 10 | A wide spread on a thin book is usually a mispricing |
| Agreement with poe.ninja | 10 | Large drift means the item is repricing right now |
| Price trend | 10 | Catching a falling knife is not a flip |
| poe.ninja sample quality | 15 | Chaos actually traded, falling back to listing counts |

That last row leans on traded volume rather than listing counts wherever
poe.ninja reports it. Volume is revealed demand: it says the item *did* sell,
where a listing count only says somebody hoped it would.

On top of the weighted score, hard caps apply. Fewer than three buyers caps the
score at 40 no matter how good the margin looks. Anything not yet verified
against the live book caps at 60 and is labelled `paper`. Stale verification
caps at 70. If either side of the book has nothing fillable after unreliable
listings are discarded, the score is zero.

Two filters run before any of that: listings priced impossibly well compared to
the middle of the book are discarded as bait, and the top couple of listings on
a deep book are skipped because the best listing is disproportionately likely to
be gone or unresponsive.

## Running it

Requires Python 3.10+.

```bash
pip install -e .
POEFLIP_CONTACT_EMAIL=you@example.com python -m poeflip
```

Then open <http://127.0.0.1:8080>. The current challenge league is detected
automatically; override with `--league "Allflame"`.

The contact address goes in the `User-Agent` header. GGG asks API clients to
identify themselves and can block anonymous traffic, so set a real one.

Expect the table to fill in over the first few minutes: the poe.ninja sweep
lands within seconds, then live verifications trickle in as fast as the rate
limit allows. Rows still showing `paper` have not been checked against the real
book yet.

### Optional: POESESSID

```bash
export POEFLIP_POESESSID=...   # session cookie from pathofexile.com
```

This raises your trade API rate limit, so more items stay fresh. It is a
credential for your account — treat it like a password, and note that the rate
limit is shared with your browser, so heavy trade-site use while this runs will
slow both down. The tool reads the limits off every response and throttles
itself to 80% of every window, so it will back off rather than get you banned.

### Configuration

Copy `config.example.toml` to `config.toml` and edit, or use `POEFLIP_*`
environment variables, which take precedence. The scoring weights and every
threshold are configurable — a league-start economy and a month-old one do not
behave the same, and retuning should not require a code change.

Useful knobs: `top_n` (breadth of live verification vs freshness),
`budget_chaos` (the trade size margins assume), `min_unit_value` /
`max_unit_value` (ignore dust, or anything above your bankroll).

## Deploying it

Running it on a server instead of your own machine works, with two caveats
worth knowing before you start.

**GGG blocks the trade API from datacenter IPs.** This is measured, not
theoretical. From a cloud host, `www.pathofexile.com/` and `/api/leagues` both
return 200, while every `/api/trade/*` path returns GGG's own
`{"error":{"code":6,"message":"Forbidden"}}`. poe.ninja works fine from the same
address.

That means a cloud deployment gets the scan tier and loses live verification
entirely: every row stays marked `paper` and capped at grade C, which is most of
the value gone. **Run it on a home machine** — a desktop that stays on, or a
Raspberry Pi. A residential IP is the difference between the tool working and
half of it working.

**Set a password.** The dashboard has no access control unless you give it one,
and a deployed URL is reachable by anyone who finds it:

```bash
POEFLIP_AUTH_USER=you POEFLIP_AUTH_PASSWORD=something-long
```

It logs a warning if you bind it publicly without one. Your POESESSID, if you
set it, stays server-side and is never sent to the browser — but it is still a
credential sitting on a host, so decide whether you want it there at all. The
tool works without it, just with a smaller rate-limit budget.

### A home machine (recommended)

Any always-on box works, and this is the only way to get live verification,
per the IP note above.

```bash
docker build -t poeflip .
docker run -d --restart unless-stopped -p 8080:8080 \
    -e POEFLIP_CONTACT_EMAIL=you@example.com \
    -e POEFLIP_AUTH_USER=you \
    -e POEFLIP_AUTH_PASSWORD=something-long \
    --name poeflip poeflip
```

### Fly.io (scan tier only)

Included for completeness, but expect the trade API to refuse it, leaving every
row on paper data. A `Dockerfile` and `fly.toml` are provided. From a checkout:

```bash
fly launch --no-deploy          # claims an app name, rewrites fly.toml
fly secrets set \
    POEFLIP_CONTACT_EMAIL=you@example.com \
    POEFLIP_AUTH_USER=you \
    POEFLIP_AUTH_PASSWORD=something-long
fly deploy
fly open
```

The `fly.toml` deliberately sets `auto_stop_machines = false` and
`min_machines_running = 1`. This app is not request-driven — it runs background
scan and verification loops — so a machine that suspends between visits stops
collecting data, and every page load would show a cold, empty table. It also
pins a single machine: a second would double the trade-API request rate from the
same egress IP while each instance tracked its own budget, which is how you get
throttled.

`/api/health` is exempt from authentication so platform probes can reach it. It
reports process liveness only, deliberately not market-data health, so a
poe.ninja outage doesn't make the platform restart a working app.

### Anywhere else that runs a container

Railway, a VPS, anything that keeps a process alive. Avoid hosts that scale
to zero: the app runs background scan loops rather than serving on demand, so
a suspended machine stops collecting and every page load shows a cold table.
The same `docker run` command above applies.

### Offline demo

```bash
python -m poeflip --mock
```

Runs the entire pipeline against the fixtures in `fixtures/`, with no network
access at all. Useful for trying the interface, and it is how the test suite
exercises the app.

## First-run sanity check

poe.ninja reports the two sides of a currency pair in units that are not
documented stably, so the parser orients them itself: whichever side is dearer
is what it costs to acquire the item, since the reverse would be free money.
If it ever gets this wrong, everything inverts at once and it is obvious.

Check Divine Orb on first run. Its buy price should be slightly above its sell
price, and both should sit near the `Mid` column. Against live data in Allflame
this reads 187c ask against 175c bid on a 202c mid — a 7% spread, which is what
a healthy, heavily-traded currency looks like. If it ever inverts, the log line
`orientation swapped` records which convention the API used.

Be sceptical of very large percentage margins on items worth only a few chaos.
Chaos is an integer, so a 1c-versus-2c quote reads as a 100% spread without any
real opportunity behind it. The scan deliberately caps how much such a spread
can raise an item's verification priority, and the `paper` cap keeps it out of
the top grades until a live order book confirms it.

## Development

```bash
pip install -e ".[dev]"
pytest
```

The suite runs entirely on fixtures with no network access, and the rate-limiter
tests use an injected clock so multi-hour windows are exercised instantly.

Layout: `clients/` wraps the two APIs behind protocols (which is what makes
`--mock` possible), `ratelimit.py` self-throttles against the trade API's
advertised limits, `scoring.py` holds all the margin and confidence maths as
pure functions, `pipeline.py` orchestrates the two tiers, and `app.py` serves
the dashboard.

## Fair play

This is a read-only tool. It reads two public APIs and draws a table. It never
sends whispers, never lists or buys anything, and never automates any part of a
trade — you still do all of that yourself, in game, like everyone else. Keep it
that way if you modify it.
