"""What the model knows about the world beyond the instruments' own candles, every source dated:

- news(): headlines per topic (crypto, gold and macro, oil, world) from RSS / Atom feeds, each with its source,
  its publication time in UTC and its age in hours, newest first. A headline without a date, or older than
  `hours`, is dropped: the model must never read an old headline as today's news.
- calendar(): the week's high-impact releases for the dollar and the euro plus the oil events (the weekly US
  inventory reports, OPEC) of the past 7 days and ahead, with forecast, previous and - once released - actual
  when the feed carries it (ForexFactory's does not: the result is then in the news). Kept in
  state["macro_calendar_cache"] (risk.event_ahead reads the US high-impact ones from there) and downloaded
  at most every refresh_hours: the feed allows only a few requests per minutes.
- markets(): what moves gold, oil and bitcoin besides the US indices macro.fetch_us_markets already gives:
  Brent, gold and copper futures, EUR/USD, Europe's and Asia's stock indices (closed or trading at the
  morning cycle, hours fresher than Wall Street's close), the 2-year and the real 10-year yield and the
  inflation breakeven (the US Treasury's daily curves). Per series its last value with its date and as_of_utc.
- freshness(): how old each pair's price and candles are, so stale data is visible to the model and to the
  rules (cycle.execute opens nothing on a pair whose data is stale).

Every fetch goes through krakenbot.market.optional: a failing source is left out, and the cycle tells the
model which ones are missing (cycle.daily_cycle, data_missing).
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

from krakenbot import config as kb_config
from krakenbot import macro, market

FMT = "%Y-%m-%d %H:%M"


def gnews(query):
    """A Google News search as RSS: the newest articles on a topic from many publishers."""
    from urllib.parse import quote
    return f"https://news.google.com/rss/search?q={quote(query)}&hl=en-US&gl=US&ceid=US:en"


# topic -> feeds. config.json "news_feeds" as {topic: [urls]} replaces the topics it names; a plain list (the
# format up to 0.6, copied into every config.json then) replaces the crypto feeds only
FEEDS = {
    "crypto": ["https://www.coindesk.com/arc/outboundfeeds/rss/", "https://cointelegraph.com/rss",
               "https://decrypt.co/feed"],
    "gold_and_macro": [gnews("gold price OR Federal Reserve OR inflation OR Treasury yields when:1d"),
                       gnews("ECB OR eurozone economy OR dollar index when:1d")],
    "oil": [gnews("crude oil OR OPEC OR Brent OR oil inventories when:1d"), "https://oilprice.com/rss/main"],
    "world": ["https://feeds.bbci.co.uk/news/world/rss.xml", gnews("global markets OR Wall Street OR stock market when:1d"),
              gnews("sanctions OR tariffs OR war OR geopolitical markets when:1d")],
}


def feeds_of(cfg):
    own = cfg.get("news_feeds")
    if isinstance(own, list):
        own = {"crypto": own}
    return {**FEEDS, **(own or {})}


def _when(text):
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)  # RSS: RFC 822
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))  # Atom: ISO 8601
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(content, url=""):
    """[(published, title, source)] from an RSS or Atom document."""
    root = ET.fromstring(content)
    default = re.sub(r"^(www|feeds)\.", "", url.split("/")[2]) if url.count("/") >= 2 else ""
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        fields = {_local(c.tag): c for c in el}
        title = (fields["title"].text or "").strip() if "title" in fields else ""
        stamp = next((fields[k].text for k in ("pubDate", "published", "updated", "date") if k in fields), None)
        source = default
        if "source" in fields and (fields["source"].text or "").strip():  # Google News: the publisher
            source = fields["source"].text.strip()
            title = re.sub(rf"\s+-\s+{re.escape(source)}$", "", title)
        if title:
            out.append((_when(stamp), title, source))
    return out


def news(cfg, hours=24, per_topic=12, now=None, fetch=None):
    """{topic: [{"published_utc", "age_hours", "source", "title"}]} newest first; a topic none of whose feeds
    answered is missing. A headline seen in two feeds is kept once (the first topic that has it)."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    fetch = fetch or _download
    seen, out = set(), {}
    for topic, urls in feeds_of(cfg).items():
        items, answered = [], False
        for url in urls:
            try:
                items += parse_feed(fetch(url), url)
                answered = True
            except Exception as e:
                print(f"  [news {url}] skipped: {e}")
        fresh = sorted(((dt, title, src) for dt, title, src in items if dt and cutoff <= dt <= now + timedelta(minutes=10)),
                       key=lambda x: x[0], reverse=True)
        rows = []
        for dt, title, src in fresh:
            key = re.sub(r"\W+", " ", title.lower()).strip()
            if key in seen:
                continue
            seen.add(key)
            rows.append({"published_utc": dt.astimezone(timezone.utc).strftime(FMT),
                         "age_hours": round(max(0.0, (now - dt).total_seconds() / 3600), 1),
                         "source": src, "title": title[:200]})
            if len(rows) >= per_topic:
                break
        if answered:
            out[topic] = rows
    return out


def _download(url):
    r = requests.get(url, headers={**kb_config.UA, "Accept": "application/rss+xml, application/xml, text/xml"},
                     timeout=15)
    r.raise_for_status()
    return r.content


# --- the calendar -----------------------------------------------------------------------------------------
COUNTRIES = ("USD", "EUR")
OIL_EVENTS = re.compile(r"crude|oil|opec|petroleum", re.I)


def wanted(e):
    return (e.get("country") in COUNTRIES and e.get("impact") == "High") or bool(OIL_EVENTS.search(e.get("title", "")))


def calendar_rows(events, now, past_hours=24):
    out = []
    for e in events:
        if not wanted(e):
            continue
        try:
            when = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        if when < now - timedelta(hours=past_hours):
            continue
        row = {"time_utc": when.strftime(FMT), "country": e.get("country"), "impact": e.get("impact"),
               "event": e.get("title", ""), "in_hours": round((when - now).total_seconds() / 3600, 1),
               "forecast": e.get("forecast") or None, "previous": e.get("previous") or None}
        if when <= now:
            row["actual"] = e.get("actual") or None  # the feed may not carry it: then see the news
        out.append(row)
    return sorted(out, key=lambda x: x["time_utc"])


def feed_week(now):
    """ForexFactory's weeks start on Sunday: the feed rolls over to the next week then, not on Monday."""
    return (now - timedelta(days=(now.weekday() + 1) % 7)).strftime("%Y-%m-%d")


# releases on a fixed weekly schedule, listed while the feed has nothing ahead (around the weekend)
RECURRING = [{"event": "US crude oil inventories (EIA weekly petroleum status report)", "country": "USD",
              "when": "Wednesdays 10:30 New York time (a day later in a week with a US holiday)"},
             {"event": "US initial jobless claims", "country": "USD", "when": "Thursdays 08:30 New York time"}]


def calendar(state, refresh_hours=6, now=None, fetch=None):
    """{"covers", "fetched_utc", "events"[, "nothing_ahead"]} from the cached week. Refreshed every
    refresh_hours, and at every cycle while the cached week has nothing ahead (the feed rolls over on Sunday)."""
    now = now or datetime.now(timezone.utc)
    cache = state.get("macro_calendar_cache") or {}
    week = feed_week(now)
    stale_before = (now - timedelta(hours=refresh_hours)).strftime(FMT)
    ahead = cache.get("week") == week and any(r["in_hours"] > 0 for r in calendar_rows(cache.get("events") or [], now))
    if (cache.get("week") != week or cache.get("fetched", "") < stale_before or not cache.get("wide")
            or (not ahead and cache.get("fetched", "") < (now - timedelta(hours=1)).strftime(FMT))):
        try:
            events = (fetch or _calendar_json)()
            cache = {"week": week, "fetched": now.strftime(FMT), "wide": True,
                     "events": [e for e in events if wanted(e)]}
            state["macro_calendar_cache"] = cache
        except Exception:
            if cache.get("week") != week:  # last week's events are no use
                raise
    rows = calendar_rows(cache["events"], now, past_hours=7 * 24)
    out = {"covers": "the current week (Sunday to Saturday); the next week's releases appear when the feed rolls "
                     "over on Sunday", "fetched_utc": cache["fetched"], "events": rows}
    if not any(r["in_hours"] > 0 for r in rows):
        out["nothing_ahead"] = {
            "note": "no release ahead is listed because the next week's calendar is not published yet - not "
                    "because there is none: expect the usual high-impact releases next week",
            "usual_weekly_schedule": RECURRING}
    return out


def _calendar_json():
    r = requests.get(kb_config.MACRO_CALENDAR, headers=kb_config.UA, timeout=20)
    r.raise_for_status()
    return r.json()


# --- world markets ----------------------------------------------------------------------------------------
YAHOO = {"brent_usd": "BZ=F", "wti_futures_usd": "CL=F", "gold_futures_usd": "GC=F", "silver_futures_usd": "SI=F",
         "copper_futures_usd": "HG=F", "eurusd": "EURUSD=X", "euro_stoxx50": "^STOXX50E", "dax": "^GDAXI",
         "nikkei225": "^N225", "hang_seng": "^HSI"}
# US Treasury's own daily yield curves (FRED's CSV refuses non-browser clients with 403)
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"


def treasury(curve, now=None, fetch=None):
    """{column: [(date, value)] oldest first} of a Treasury curve: this year, and last year in January (the
    20-day change needs about a month of rows)."""
    import csv
    import io
    now = now or datetime.now(timezone.utc)
    years = [now.year - 1, now.year] if now.month == 1 else [now.year]
    out = {}
    for year in years:
        text = (fetch or _treasury_csv)(curve, year)
        for row in csv.DictReader(io.StringIO(text)):
            try:
                date = datetime.strptime(row.pop("Date"), "%m/%d/%Y").strftime("%Y-%m-%d")
            except (KeyError, ValueError):
                continue
            for col, value in row.items():
                try:
                    out.setdefault(col, {})[date] = float(value)
                except (TypeError, ValueError):
                    continue
    return {col: sorted(by_date.items()) for col, by_date in out.items()}


def _treasury_csv(curve, year):
    r = requests.get(f"{TREASURY}/{year}/all", params={"type": curve, "field_tdr_date_value": year, "page": "",
                                                      "_format": "csv"}, headers=kb_config.UA, timeout=30)
    r.raise_for_status()
    return r.text


def yields(now=None, fetch=None):
    """The 2-year yield, the 10-year real yield and the 10-year breakeven inflation (nominal minus real), each
    with its last daily close and the changes in points."""
    nominal = treasury("daily_treasury_yield_curve", now, fetch)
    real = treasury("daily_treasury_real_yield_curve", now, fetch)
    real10 = dict(real.get("10 YR", []))
    series = {"us2y_yield_pct": nominal.get("2 Yr", []), "us10y_real_yield_pct": real.get("10 YR", []),
              "us10y_breakeven_inflation_pct": [(d, round(v - real10[d], 2)) for d, v in nominal.get("10 Yr", [])
                                                if d in real10]}
    out = {}
    for name, rows in series.items():
        summary = macro.series_summary(rows, level=True)
        if summary:
            out[name] = {**summary, "source": "US Treasury daily close"}
    return out


def markets():
    out = {}
    for name, symbol in YAHOO.items():
        summary = market.optional(f"Yahoo {symbol}", macro.yahoo_summary, symbol)
        if summary:
            out[name] = summary
    out.update(market.optional("US Treasury yields", yields) or {})
    return out or None


# --- freshness --------------------------------------------------------------------------------------------
STALE_HOURLY_HOURS = 3  # the instruments trade 24/7 (PAXG, the oil index, bitcoin): a gap this long is a fault
STALE_DAILY_HOURS = 50  # the last closed daily candle started yesterday 00:00 UTC (up to 48 h ago)


def freshness(closed_daily, hourly, now):
    """{"last_daily_candle_utc", "last_hourly_candle_utc", "hourly_age_hours", "stale"} for one pair. The
    times are the candles' start; `stale` is a reason not to trust the price for a new position."""
    now = now.astimezone(timezone.utc)
    out, stale = {}, False
    if closed_daily:
        t = datetime.fromtimestamp(closed_daily[-1]["t"], timezone.utc)
        out["last_daily_candle_utc"] = t.strftime(FMT)
        stale |= (now - t).total_seconds() / 3600 > STALE_DAILY_HOURS
    else:
        stale = True
    if hourly:
        t = datetime.fromtimestamp(hourly[-1]["t"], timezone.utc)
        age = (now - t).total_seconds() / 3600 - 1  # the candle closed an hour after its start
        out["last_hourly_candle_utc"] = t.strftime(FMT)
        out["hourly_age_hours"] = round(max(0.0, age), 1)
        stale |= age > STALE_HOURLY_HOURS
    else:
        stale = True
    out["stale"] = stale
    return out


def clock(now):
    """The decision's time, so the model never has to guess the date."""
    utc = now.astimezone(timezone.utc)
    return {"utc": utc.strftime(FMT), "local": now.strftime(FMT), "weekday": utc.strftime("%A"),
            "iso_week": utc.strftime("%G-W%V")}
