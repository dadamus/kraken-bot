"""world.py: dated news per topic, the wider calendar, freshness of the candles, stale data blocks opens."""
from datetime import datetime, timedelta, timezone

from .cfd_helpers import NOW, fake_markets, sig

from cfd import cycle, risk, world

UTC_NOW = datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc)

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Fresh oil headline</title><pubDate>Fri, 18 Dec 2026 06:00:00 GMT</pubDate></item>
<item><title>Old oil headline</title><pubDate>Wed, 16 Dec 2026 06:00:00 GMT</pubDate></item>
<item><title>Undated headline</title></item>
<item><title>OPEC+ extends cuts - Reuters</title><pubDate>Fri, 18 Dec 2026 05:00:00 GMT</pubDate>
  <source url="https://reuters.com">Reuters</source></item>
</channel></rss>"""
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Gold at a record</title><updated>2026-12-18T06:30:00Z</updated></entry>
<entry><title>fresh oil headline!</title><updated>2026-12-18T06:10:00Z</updated></entry>
</feed>"""


def test_news_is_dated_fresh_newest_first_and_deduplicated():
    cfg = {"news_feeds": {"oil": ["https://www.oilprice.com/rss"], "gold_and_macro": ["https://x.com/atom"],
                          "crypto": ["https://down.example/rss"], "world": []}}
    feeds = {"https://www.oilprice.com/rss": RSS, "https://x.com/atom": ATOM}

    def fetch(url):
        if url not in feeds:
            raise OSError("down")
        return feeds[url]

    out = world.news(cfg, now=UTC_NOW, fetch=fetch)
    # gold_and_macro comes first and has the oil headline too: kept there once, newest first
    assert [r["title"] for r in out["gold_and_macro"]] == ["Gold at a record", "fresh oil headline!"]
    assert [r["title"] for r in out["oil"]] == ["OPEC+ extends cuts"]  # old and undated ones dropped
    assert out["oil"][0] == {"published_utc": "2026-12-18 05:00", "age_hours": 2.0, "source": "Reuters",
                             "title": "OPEC+ extends cuts"}
    assert world.news({"news_feeds": {"oil": ["https://www.oilprice.com/rss"]}}, now=UTC_NOW,
                      fetch=fetch)["oil"][0]["source"] == "oilprice.com"
    assert "crypto" not in out  # no feed answered: listed as missing by the cycle
    assert "bitcoin" not in str(out)


def test_an_old_list_of_feeds_replaces_only_the_crypto_topic():
    topics = world.feeds_of({"news_feeds": ["https://a/rss"]})
    assert topics["crypto"] == ["https://a/rss"] and topics["oil"] == world.FEEDS["oil"]
    assert world.feeds_of({}) == world.FEEDS


EVENTS = [
    {"title": "CPI m/m", "country": "USD", "impact": "High", "date": "2026-12-17T08:30:00-05:00",
     "forecast": "0.3%", "previous": "0.2%", "actual": "0.5%"},
    {"title": "ECB Rate Decision", "country": "EUR", "impact": "High", "date": "2026-12-18T08:15:00-05:00"},
    {"title": "Crude Oil Inventories", "country": "USD", "impact": "Medium", "date": "2026-12-19T10:30:00-05:00"},
    {"title": "Retail Sales m/m", "country": "GBP", "impact": "High", "date": "2026-12-18T02:00:00-05:00"},
]


def test_calendar_has_the_euro_and_oil_events_and_actuals():
    state = {}
    cal = world.calendar(state, now=UTC_NOW, fetch=lambda: EVENTS)
    assert [e["event"] for e in cal["events"]] == ["CPI m/m", "ECB Rate Decision", "Crude Oil Inventories"]
    assert cal["events"][0]["actual"] == "0.5%" and "actual" not in cal["events"][1]
    assert cal["fetched_utc"] == "2026-12-18 07:00" and "current week" in cal["covers"]
    # the cache refreshes at most every 6 hours and still feeds the event stops (US high-impact only)
    assert world.calendar(state, now=UTC_NOW + timedelta(hours=1), fetch=lambda: 1 / 0)["events"]
    cfg = {"risk": {"event_window_hours": 48}}
    assert risk.event_ahead(cfg, state, datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc))["event"] == "CPI m/m"


def test_freshness_flags_a_price_that_stopped_updating():
    day = int(datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp())
    hour = int(datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc).timestamp())
    ok = world.freshness([{"t": day}], [{"t": hour}], UTC_NOW)
    assert ok == {"last_daily_candle_utc": "2026-12-17 00:00", "last_hourly_candle_utc": "2026-12-18 05:00",
                  "hourly_age_hours": 1.0, "stale": False}
    assert world.freshness([{"t": day}], [{"t": hour - 4 * 3600}], UTC_NOW)["stale"]
    assert world.freshness([{"t": day}], None, UTC_NOW)["stale"]
    assert world.clock(UTC_NOW)["weekday"] == "Friday"


def test_stale_data_opens_nothing_but_still_closes(ccfg, cstate, monkeypatch, no_data):
    prices = {"XBTEUR": 50000.0, "ETHEUR": 3000.0, "SOLEUR": 150.0}
    load = fake_markets(prices)

    def stale(*a, **k):
        markets, p, c = load(*a, **k)
        markets["SOLEUR"]["data_freshness"] = {"stale": True}
        return markets, p, c

    monkeypatch.setattr(cycle, "load_markets", stale)
    cycle.daily_cycle(ccfg, cstate, now=NOW, ask=lambda c, p: (
        {"XBTEUR": sig("long", 0.9), "ETHEUR": sig("hold", 0.5), "SOLEUR": sig("long", 0.9)}, "s"))
    assert set(cstate["positions"]) == {"XBTEUR"}


def test_a_week_with_nothing_ahead_says_so_and_refetches_every_hour():
    saturday = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)
    state, calls = {}, []

    def fetch():
        calls.append(1)
        return EVENTS  # Sunday 13th to Saturday 19th: all past by Saturday
    cal = world.calendar(state, now=saturday, fetch=fetch)
    assert cal["events"] and "nothing_ahead" in cal
    assert "EIA" in cal["nothing_ahead"]["usual_weekly_schedule"][0]["event"]
    world.calendar(state, now=saturday + timedelta(minutes=30), fetch=fetch)
    assert len(calls) == 1  # not more than hourly
    sunday = datetime(2026, 12, 20, 7, 20, tzinfo=timezone.utc)
    nxt = [{"title": "CPI m/m", "country": "USD", "impact": "High", "date": "2026-12-22T08:30:00-05:00"}]
    cal = world.calendar(state, now=sunday, fetch=lambda: nxt)  # the feed rolled over: a new week
    assert [e["event"] for e in cal["events"]] == ["CPI m/m"] and "nothing_ahead" not in cal
    assert state["macro_calendar_cache"]["week"] == "2026-12-20"


NOMINAL = 'Date,"1 Mo","2 Yr","10 Yr"\n12/18/2026,4.31,4.81,4.98\n12/17/2026,4.31,4.81,4.99\n12/16/2026,4.3,4.70,N/A\n'
REAL = 'Date,"5 YR","10 YR"\n12/18/2026,2.69,2.84\n12/17/2026,2.71,2.86\n'


def test_treasury_yields_with_the_breakeven():
    out = world.yields(now=UTC_NOW, fetch=lambda curve, year: NOMINAL if curve.endswith("_yield_curve")
                       and "real" not in curve else REAL)
    assert out["us2y_yield_pct"]["last"] == 4.81 and out["us2y_yield_pct"]["change_1d_points"] == 0.0
    assert out["us2y_yield_pct"]["change_5d_points"] is None
    assert out["us10y_real_yield_pct"] == {"last": 2.84, "date": "2026-12-18", "change_1d_points": -0.02,
                                           "change_5d_points": None, "change_20d_points": None,
                                           "source": "US Treasury daily close"}
    assert out["us10y_breakeven_inflation_pct"]["last"] == 2.14
    assert world.treasury("x", now=datetime(2027, 1, 5, tzinfo=timezone.utc),
                          fetch=lambda c, y: NOMINAL if y == 2026 else 'Date,"2 Yr"\n01/04/2027,4.9\n')["2 Yr"][-1] \
        == ("2027-01-04", 4.9)
