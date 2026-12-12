"""Market quotes for the private watchlist file: the index strip plus an optional watchlist, from Yahoo Finance's chart endpoint.

The endpoint is unofficial and has no terms or SLA, so everything here fails soft: a symbol that cannot be read is reported
with `ok: false` and never sinks the others. Only when fewer than half of the symbols could be read does the build raise, so the
previous file stays in place instead of being replaced by a mostly empty one.

`open` is a snapshot taken when the file is built (inside the regular session and traded in the last 30 minutes), so it can
be up to one ingest interval out of date. `last_trade` (UTC, ISO) is the time of the last trade, so a client can judge
freshness itself."""

import json
import math
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from ingest import premarket
from ingest.config import SYMBOL
from ingest.feeds import USER_AGENT, FeedError, clean_text, fetch

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart"
JSON_ACCEPT = "application/json"
INDEXES = ("^GSPC", "^IXIC", "^DJI", "^NSEI", "^BSESN")
SERIES_POINTS = 40  # sparklines need no more than this
HISTORY_TTL_SECONDS = 6 * 3600  # daily closes change once a day: refetch a few times a day, not every 5 minutes
_HISTORY: dict[str, tuple[float, list[float]]] = {}  # per Lambda container; a cold start simply fetches again
HISTORY_POINTS = 70  # the 3-month graph: about 63 trading days
WAIT_SECONDS = 8  # a hard cap on the whole fetch; the socket timeout alone can run longer than the fetch deadline
DEADLINE_SECONDS = 6
RECENT_TRADE_SECONDS = 30 * 60  # the last trade must be this recent for the market to count as open


class MarketsError(Exception):
    """No quote could be read at all."""


def _num(value: Any, places: int = 2) -> float | None:
    """A finite number, or None (JSON gives null for gaps, and a bad value must not reach the page)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(float(value), places)


def chart_url(symbol: str, interval: str = "5m", span: str = "1d") -> str:
    return f"{YAHOO_CHART}/{quote(symbol, safe='')}?interval={interval}&range={span}"


def history_url(symbol: str) -> str:
    return chart_url(symbol, "1d", "3mo")


def parse_history(body: bytes) -> list[float]:
    """The daily closes of a 3-month chart, oldest first (empty if the document is not usable)."""
    try:
        closes = json.loads(body)["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        return downsample([v for v in (_num(c) for c in closes) if v is not None], HISTORY_POINTS)
    except ValueError, KeyError, IndexError, TypeError, AttributeError:
        return []


def downsample(values: list[float], points: int = SERIES_POINTS) -> list[float]:
    """At most `points` values spread evenly across the series, always keeping the first and the last."""
    if len(values) <= points:
        return values
    step = (len(values) - 1) / (points - 1)
    return [values[round(i * step)] for i in range(points)]


def _iso(timestamp: float | None) -> str | None:
    """A Unix time as an ISO UTC string, or None if it is missing or out of range."""
    if timestamp is None or timestamp <= 0:  # Yahoo sends 0 for an instrument with no trades: that is "unknown", not 1970
        return None
    try:
        return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds")
    except OverflowError, OSError, ValueError:
        return None


def parse_quote(symbol: str, body: bytes, now: datetime) -> dict[str, Any]:
    """Yahoo chart JSON -> one quote. Raises MarketsError if it has no usable price."""
    try:
        result = json.loads(body)["chart"]["result"][0]
        meta = result["meta"]
        price = _num(meta["regularMarketPrice"])
        prev = _num(meta["chartPreviousClose"] if meta.get("chartPreviousClose") is not None else meta.get("previousClose"))
        closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
        period = (meta.get("currentTradingPeriod") or {}).get("regular") or {}  # null for some instruments (crypto, FX, funds)
        start, end = _num(period.get("start"), 0), _num(period.get("end"), 0)
        traded = _num(meta.get("regularMarketTime"), 0)
        name = clean_text(meta.get("shortName") or meta.get("longName"), 60)
        currency = clean_text(meta.get("currency"), 8)
        series = [v for v in (_num(c) for c in closes) if v is not None]
        opens = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("open") or []
        day_open = next((v for v in (_num(o) for o in opens) if v is not None), None)  # the session's first 5-minute open
        day_high, day_low = _num(meta.get("regularMarketDayHigh")), _num(meta.get("regularMarketDayLow"))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise MarketsError(f"{symbol}: quote is not usable ({type(exc).__name__})") from exc
    if price is None:
        raise MarketsError(f"{symbol}: no price")
    change = round(price - prev, 2) if prev else None
    return {
        "symbol": symbol,
        "name": name or symbol,
        "ok": True,
        "price": price,
        "prev_close": prev,
        "change": change,
        "change_pct": round(change / prev * 100, 2) if change is not None and prev else None,
        "currency": currency,
        "day_open": day_open,
        "day_high": day_high,
        "day_low": day_low,
        "last_trade": _iso(traded),
        # open = inside the regular session AND traded recently (on an exchange holiday the session window still looks current,
        # but the last trade is from the previous day)
        "open": start is not None
        and end is not None
        and traded is not None
        and start <= now.timestamp() <= end
        and 0 <= now.timestamp() - traded <= RECENT_TRADE_SECONDS,
        "series": downsample(series),
    }


def _fetch_quote(symbol: str, now: datetime, get: Any) -> dict[str, Any]:
    try:
        return parse_quote(symbol, get(chart_url(symbol)), now)
    except FeedError, MarketsError:
        return {"symbol": symbol, "ok": False}


def _fetch_history(symbol: str, get: Any) -> list[float]:
    cached = _HISTORY.get(symbol)
    if cached and time.monotonic() - cached[0] < HISTORY_TTL_SECONDS:
        return cached[1]
    try:
        values = parse_history(get(history_url(symbol)))
    except FeedError:
        values = []
    if not values:
        return cached[1] if cached else []  # an old graph beats none
    _HISTORY[symbol] = (time.monotonic(), values)
    return values


def fetch_quotes(symbols: Iterable[str], *, getter: Any = None, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """The latest quote of each symbol (`ok: false` if it could not be read), fetched together. Never raises."""
    get = getter or (lambda url: fetch(url, accept=JSON_ACCEPT, deadline_seconds=DEADLINE_SECONDS, user_agent=USER_AGENT))
    when = now or datetime.now(UTC)
    wanted = list(dict.fromkeys(symbols))
    if not wanted:
        return {}
    pool = ThreadPoolExecutor(max_workers=len(wanted))
    try:
        futures = {s: pool.submit(_fetch_quote, s, when, get) for s in wanted}
        wait(futures.values(), timeout=WAIT_SECONDS)
        return {s: f.result() if f.done() else {"symbol": s, "ok": False} for s, f in futures.items()}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def build_markets(tickers: list[str] | None = None, *, getter: Any = None, now: datetime | None = None) -> dict[str, Any]:
    """The markets document: {"generated", "indexes": [...], "tickers": [...], "premarket": {...} | None}; each watchlist quote
    also carries a 3-month daily `history`, and `premarket` is the read from futures, VIX and the 10-year yield on a US trading
    day before the open (see ingest.premarket). Raises MarketsError if no more than half of the quotes could be read."""
    now = now or datetime.now(UTC)
    get = getter or (lambda url: fetch(url, accept=JSON_ACCEPT, deadline_seconds=DEADLINE_SECONDS, user_agent=USER_AGENT))
    # Case-insensitive, and an index named in the watchlist is not shown twice (it is already in the strip).
    extra = [t for t in dict.fromkeys(t.upper() for t in tickers or []) if SYMBOL.fullmatch(t) and t not in INDEXES]
    symbols = [*INDEXES, *extra]
    for gone in set(_HISTORY) - set(extra):  # symbols dropped from the watchlist do not stay cached
        del _HISTORY[gone]
    signal_symbols = premarket.SYMBOLS if premarket.in_window(now) else ()  # the pre-market read, only before the open
    pool = ThreadPoolExecutor(max_workers=len(symbols) + len(extra) + len(signal_symbols))
    try:
        futures = {s: pool.submit(_fetch_quote, s, now, get) for s in symbols}
        histories = {s: pool.submit(_fetch_history, s, get) for s in extra}  # a missing graph never fails the quote
        signals = {
            s: pool.submit(_fetch_quote, s, now, get) for s in signal_symbols
        }  # kept out of `quotes`: they never sink a run
        everything: list[Future[Any]] = [*futures.values(), *histories.values(), *signals.values()]
        wait(everything, timeout=WAIT_SECONDS)
        quotes = {s: f.result() if f.done() else {"symbol": s, "ok": False} for s, f in futures.items()}
        for s in extra:
            quotes[s]["history"] = histories[s].result() if histories[s].done() else []
        signal_quotes = {s: f.result() for s, f in signals.items() if f.done()}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # a stalled request is abandoned, not waited for
    good = sum(q["ok"] for q in quotes.values())
    if good * 2 < len(quotes):  # a mostly failed run must not replace a good file (same rule as the feed)
        raise MarketsError(f"only {good} of {len(quotes)} quotes could be read; keeping the previous file")
    return {
        "generated": now.isoformat(timespec="seconds"),
        "indexes": [quotes[s] for s in INDEXES],
        "tickers": [quotes[s] for s in extra],
        "premarket": premarket.read(signal_quotes, now) if signal_symbols else None,
    }
