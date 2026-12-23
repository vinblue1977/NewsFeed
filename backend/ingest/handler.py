"""Scheduled ingest Lambda: fetch the sources, normalise, dedupe, and write the feed JSON to S3."""

import json
import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

from ingest.articles import build_articles, dumps
from ingest.cluster import cluster_items
from ingest.config import cached_local_feeds, cached_location, earnings_name, finnhub_key, merged_local_feeds, watch_name
from ingest.earnings import build_earnings, is_due
from ingest.espn_pictures import add_pictures
from ingest.images import attach_images, known_flat, known_images, known_misses, share_cluster_pictures
from ingest.kernel import build_kernel
from ingest.markets import build_markets, fetch_quotes
from ingest.onscreen import on_screen
from ingest.onthisday import build_onthisday
from ingest.onthisday import is_due as onthisday_is_due
from ingest.page_pictures import add_page_pictures
from ingest.pipeline import carry_over, collect, local_sources
from ingest.schedule import build_schedule
from ingest.schedule import is_due as schedule_is_due
from ingest.scores import build_scores
from ingest.sources import SOURCES
from ingest.watchlist import read_alerts, read_watchlist
from ingest.weather import build_weather

logger = logging.getLogger()
MANUAL_MAX_AGE = 15  # a pull-to-refresh run still queued after this many seconds is dropped
PICTURE_CUTOFF_SECONDS = 50  # past this, no new pictures are fetched (the Lambda timeout is 90 s)
PUSH_CUTOFF_SECONDS = 70  # past this, no notifications are sent (a push may take 5 s per message)
WEATHER_EVERY = timedelta(minutes=25)  # the forecast is rebuilt when the last one is this old: every other 15-minute run


def previous_state(s3: Any) -> tuple[dict[str, str], dict[str, tuple[str, float]], dict[str, int], list[Any]]:
    """(item id -> cluster id, item id -> (picture file, when it was put), item id -> failed picture tries, the items) from
    the feed written last time, so clusters keep their ids, pictures are not fetched twice and a story its source stopped
    listing is kept a while (pipeline.carry_over). All empty if there is no usable feed."""
    try:
        body = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=f"{os.environ['DATA_PREFIX']}/feed.json")["Body"].read()
        items = json.loads(body)["items"]
        clusters = {i["id"]: i["cluster"] for i in items if "cluster" in i}
        return clusters, known_images(items), known_misses(items), list(items)
    except Exception:  # noqa: BLE001  (first run, bad file, no permission: ids are then simply derived afresh)
        logger.warning("could not read the previous feed", exc_info=True)
        return {}, {}, {}, []


def build_feed(
    location: dict[str, Any],
    previous: dict[str, str] | None = None,
    pictures: dict[str, tuple[str, float]] | None = None,
    misses: dict[str, int] | None = None,
    earlier: list[Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, set[str]]:
    """The feed, the articles document (None if it could not be built) and the ids of the items that came from the alert
    feeds (they are pushed, not published as such). Items flagged `full` are exactly those in the articles document."""
    official, alerts = merged_local_feeds(location, cached_local_feeds())
    sources = [*SOURCES, *local_sources(location["feeds"], official, alerts)]
    items, status = collect(sources, location["nearby"])
    carry_over(items, status, earlier or [], sources=sources)  # a story its source stopped listing stays a while (if it passes)
    alert_ids = {i["id"] for i in items if i.pop("_alert", False)}  # the flag never reaches feed.json
    bodies = {i["id"]: i.pop("_html") for i in items if "_html" in i}  # the raw HTML never goes into feed.json or clustering
    try:
        clusters = cluster_items(items, previous)
    except Exception:  # noqa: BLE001  (stories without "Full coverage" beat a stale feed)
        logger.exception("clustering failed; writing the feed without clusters")
        clusters = []
        for item in items:
            item.pop("cluster", None)
    visible = set(on_screen(items, clusters))  # only stories the app shows with a picture get one looked up
    add_pictures(items, only=visible)  # ESPN's RSS has none; its news API does (fail-soft)
    add_page_pictures(items, pictures, misses=misses, only=visible)  # the story page's own (new stories only, fail-soft)
    generated = datetime.now(UTC).isoformat(timespec="seconds")
    articles: dict[str, Any] | None = None
    try:
        articles, with_text = build_articles(items, bodies, generated)
        for item in items:
            if item["id"] in with_text:
                item["full"] = True
    except Exception:  # noqa: BLE001  (a feed without full text beats no feed)
        logger.exception("articles failed; writing the feed without full text")
        articles = None
        for item in items:
            item.pop("full", None)
    return {"generated": generated, "items": items, "clusters": clusters, "sources": status}, articles, alert_ids


def soft(name: str, build: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
    """A side document (weather, markets, scores, kernel, on this day), or None. Fail-soft: trouble is logged, never raised."""
    try:
        return build()
    except Exception:  # noqa: BLE001  (a missing side document must not fail the ingest run; its old file stays)
        logger.exception("%s update failed", name)
        return None


def saved_scores(s3: Any) -> Any:
    """The last scores.json, or None: without it, only the matches ESPN still lists are known to be over."""
    try:
        return read_doc(s3, "scores")
    except Exception:  # noqa: BLE001
        logger.warning("could not read the last scores file", exc_info=True)
        return None


def saved_symbols(s3: Any, key: str | None) -> list[str] | None:
    """The saved watchlist, [] without a key, None if it could not be read (logged; the old quotes file then stays)."""
    if not key:
        return []
    try:
        return read_watchlist(s3)
    except Exception:  # noqa: BLE001
        logger.exception("could not read the watchlist")
        return None


def watch_doc(markets: dict[str, Any] | None) -> tuple[dict[str, Any] | None, bool]:
    """(the watchlist quotes as their own document, whether any market is open). The indexes are fetched only to tell
    whether a market is open; they are not published."""
    if markets is None:
        return None, False
    is_open = any(q.get("open") for q in [*markets.get("indexes", []), *markets["tickers"]])  # a 24-hour symbol counts too
    return {
        "generated": markets["generated"],
        "indexes": [],
        "tickers": markets["tickers"],
        "premarket": markets.get("premarket"),
    }, is_open


def run_markets(s3: Any, location: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """The markets-only run (every 5 minutes in market hours): writes the quotes only if a market is open (or forced)."""
    key = location.get("watch_key")
    symbols = saved_symbols(s3, key)
    if symbols is None:
        return {"status": "ok", "markets": "failed"}
    if not key or (not symbols and not force):
        return {"status": "ok", "markets": "skipped"}
    doc, is_open = watch_doc(soft("markets", lambda: build_markets(symbols)))
    if doc is None:
        return {"status": "ok", "markets": "failed"}
    if not force and not quotes_due(s3, key, doc, is_open):
        return {"status": "ok", "markets": "closed"}
    return {"status": "ok", "markets": write_doc(s3, watch_name(key), doc)}


def quotes_due(s3: Any, key: str, doc: dict[str, Any], is_open: bool) -> bool:
    """Whether to write the quotes: a market is open or there is a pre-market read (before the open). While every market is
    closed, only if the file on hand is missing or unreadable, still says a market is open or has a pre-market read (the first
    run after the close writes the closing quotes once), or holds other symbols (the watchlist was edited). Otherwise the
    closing quotes stay as they are, and nights and weekends cost no writes."""
    if is_open or doc.get("premarket"):
        return True
    try:
        previous = read_doc(s3, watch_name(key))
    except Exception:  # noqa: BLE001  (writing a closed market's quotes again costs a write; skipping could leave wrong ones)
        logger.exception("could not read the quotes file; writing it")
        return True
    if not isinstance(previous, dict) or not isinstance(previous.get("tickers"), list) or previous.get("premarket"):
        return True
    before = previous["tickers"]
    if any(not isinstance(q, dict) or q.get("open") for q in before):
        return True
    return sorted(str(q.get("symbol")) for q in before) != sorted(str(q.get("symbol")) for q in doc["tickers"])


def read_doc(s3: Any, name: str) -> Any:
    """data/<name>.json as parsed JSON, or None if it is missing or not JSON. Any other error (access denied, throttling,
    an outage) is raised, so a hiccup is never mistaken for a missing file."""
    try:
        body = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=f"{os.environ['DATA_PREFIX']}/{name}.json")["Body"].read()
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise
    try:
        return json.loads(body)
    except ValueError:
        return None


def earnings_needed(s3: Any, key: str | None, symbols: list[str]) -> bool:
    """Whether to ask Finnhub again. A file that cannot be read (as opposed to missing) means no: asking every run would spend
    the free-tier calls that the portfolio tracker shares."""
    if not (key and symbols):
        return False
    try:
        previous = read_doc(s3, earnings_name(key))
    except Exception:  # noqa: BLE001
        logger.exception("could not read the earnings file; not rebuilding it this run")
        return False
    return is_due(previous, symbols)


def schedule_needed(s3: Any) -> bool:
    """Whether to rebuild the NFL schedule: it is missing or old. A file that cannot be read (as opposed to missing) means no,
    so a storage hiccup does not turn into eight ESPN requests on every run."""
    try:
        previous = read_doc(s3, "schedule")
    except Exception:  # noqa: BLE001
        logger.exception("could not read the schedule file; not rebuilding it this run")
        return False
    return schedule_is_due(previous)


def daily_needed(s3: Any, name: str, is_due: Callable[[Any], bool], now: datetime | None = None) -> bool:
    """Whether to rebuild data/<name>.json, a document built once a UTC day: `is_due(previous)` (None when it is missing). A
    file that may not be read (access denied) is rebuilt by the first run of each UTC day only, so it still changes daily
    while its source is asked about once a day; any other read error (throttling, an outage) means no, so a storage hiccup
    does not turn into outside requests on every run."""
    try:
        previous = read_doc(s3, name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "AccessDenied":
            now = now or datetime.now(UTC)
            first = now.hour == 0 and now.minute < 15  # the 00:00 UTC run (a run starts within seconds of its time)
            logger.exception("%s.json: access denied; %s", name, "rebuilding it" if first else "not rebuilding it this run")
            return first
        logger.exception("could not read %s.json; not rebuilding it this run", name)
        return False
    except Exception:  # noqa: BLE001
        logger.exception("could not read %s.json; not rebuilding it this run", name)
        return False
    return is_due(previous)


def onthisday_needed(s3: Any, now: datetime | None = None) -> bool:
    """Whether to fetch the on-this-day facts: they are missing or built for another UTC day (see daily_needed)."""
    return daily_needed(s3, "onthisday", onthisday_is_due, now)


def kernel_due(previous: Any, now: datetime | None = None) -> bool:
    """Whether to read kernel.org again: there is no readable table, or it was built on another UTC day (the releases change
    every few days; the app hides a table older than a week)."""
    try:
        built = datetime.fromisoformat(previous["generated"]).astimezone(UTC).date()
    except KeyError, TypeError, ValueError:
        return True
    return built != (now or datetime.now(UTC)).date()


def kernel_needed(s3: Any) -> bool:
    """Whether to rebuild the kernel table: once a UTC day (see daily_needed)."""
    return daily_needed(s3, "kernel", kernel_due)


def previous_weather(s3: Any, now: datetime | None = None) -> tuple[bool, dict[str, Any] | None]:
    """(whether to rebuild the weather, the last forecast if it is kept). It is rebuilt when the last one is WEATHER_EVERY old
    (the app trusts a forecast for 3 hours), and whenever it cannot be read or dated: the weather matters more than a write."""
    try:
        previous = read_doc(s3, "weather")
        age = (now or datetime.now(UTC)) - datetime.fromisoformat(previous["generated"])
    except Exception:  # noqa: BLE001  (missing, unreadable, undated: build a new one)
        logger.warning("could not read the last weather file; rebuilding it", exc_info=True)
        return True, None
    if age >= WEATHER_EVERY or age < -WEATHER_EVERY:  # a date in the future is a bad clock: rebuild
        return True, None
    return False, previous


def write_doc(s3: Any, name: str, doc: dict[str, Any] | None) -> str:
    """Write data/<name>.json ("failed" if there is nothing to write or the write fails). Each document carries `generated`."""
    if doc is None:
        return "failed"
    try:
        s3.put_object(
            Bucket=os.environ["DATA_BUCKET"],
            Key=f"{os.environ['DATA_PREFIX']}/{name}.json",
            Body=dumps(doc),
            ContentType="application/json",
        )
    except Exception:  # noqa: BLE001
        logger.exception("could not write %s.json", name)
        return "failed"
    return "ok"


def notify(
    s3: Any, feed: dict[str, Any], started: float, alert_ids: set[str] | None = None, weather: dict[str, Any] | None = None
) -> str:
    """Breaking-story, village-alert and weather-alert pushes, after the feed is safely written. Never raises: a missing
    `cryptography`, a bad parameter or a push service outage must not fail the run (the module is imported here so even a
    failed import is caught)."""
    if time.monotonic() - started > PUSH_CUTOFF_SECONDS:
        return "late"
    try:
        from ingest.push import run_push

        return run_push(s3, feed, alert_ids or set(), weather=weather)
    except Exception:  # noqa: BLE001
        logger.exception("push step failed")
        return "failed"


def price_push(s3: Any, now: datetime | None = None) -> str:
    """Push the price alerts you set (see ingest.push.price_alerts). Never raises. The push state (shared with the main run) is
    read only when some alert has been reached, and written only when one goes out."""
    try:
        from ingest.push import load_config, price_alerts, run_push

        config = load_config()
        if config is None or not config.registration.prices:
            return "off"
        rules = read_alerts(s3)
        if not rules:
            return "none"
        now = now or datetime.now(UTC)
        quotes = fetch_quotes((r["symbol"] for r in rules), now=now)
        for rule in rules:
            if not quotes.get(rule["symbol"], {}).get("ok"):
                logger.warning(
                    "price alert for %s: no quote could be read", rule["symbol"]
                )  # a typo never fires; say so in the log
        if not price_alerts(rules, quotes, config.registration, {}, now):
            return "none"
        return run_push(s3, {}, now=now, config=config, prices=(rules, quotes))
    except Exception:  # noqa: BLE001
        logger.exception("price alerts failed")
        return "failed"


def send_push_test() -> str:
    """The one-off test message (see ingest.push.send_test). Never raises."""
    try:
        from ingest.push import send_test

        return send_test()
    except Exception:  # noqa: BLE001
        logger.exception("push test failed")
        return "failed"


def handler(event: dict[str, Any], context: object) -> dict[str, Any]:
    """EventBridge entry point. Writes data/feed.json (kept as is if more than half the sources failed), plus weather.json
    (every 30 minutes), scores.json, kernel.json and onthisday.json (once a day) and the private watchlist quotes (while a market
    is open, and once after it closes). Those are fetched alongside the feed and
    written even when the feed run is rejected, so none of them holds up another."""
    started = time.monotonic()
    at = event.get("at")
    if event.get("manual") is True and isinstance(at, int | float) and time.time() - at > MANUAL_MAX_AGE:
        # a pull-to-refresh run that waited behind another run (the function runs one at a time): the scheduled run it
        # waited for has already refreshed the feed, so a late run would only repeat the work
        logger.info("manual run dropped: queued too long")
        return {"status": "skipped"}
    if event.get("only") == "push-test":  # by hand only: one test message, nothing else runs
        result = send_push_test()
        return {"status": "ok" if result == "sent" else "failed", "push": result}
    s3 = boto3.client("s3")
    location = cached_location()
    if event.get("only") == "markets":
        forced = event.get("force") is True  # a watchlist edit: no reason to check the VIX again
        return {**run_markets(s3, location, force=forced), "prices": "skipped" if forced else price_push(s3)}
    watch_key = location.get("watch_key")
    symbols = saved_symbols(s3, watch_key) or []
    pool = ThreadPoolExecutor(max_workers=7)
    side = {"scores": pool.submit(soft, "scores", lambda: build_scores(previous=saved_scores(s3)))}
    weather_due, weather_kept = previous_weather(s3)
    if weather_due:  # every 30 minutes
        side["weather"] = pool.submit(soft, "weather", lambda: build_weather(location["lat"], location["lon"]))
    if kernel_needed(s3):  # once a day
        side["kernel"] = pool.submit(soft, "kernel", build_kernel)
    if onthisday_needed(s3):  # once a day
        side["onthisday"] = pool.submit(soft, "onthisday", build_onthisday)
    if watch_key and symbols:  # no watchlist, no quotes to fetch
        side["markets"] = pool.submit(soft, "markets", lambda: build_markets(symbols))
    if schedule_needed(s3):
        side["schedule"] = pool.submit(soft, "schedule", build_schedule)
    earnings_due = earnings_needed(s3, watch_key, symbols)
    if earnings_due:
        side["earnings"] = pool.submit(soft, "earnings", lambda: build_earnings(symbols, finnhub_key()))
    statuses: dict[str, str] = {}
    articles_status = "failed"
    alert_ids: set[str] = set()
    weather_doc: dict[str, Any] | None = None
    try:
        clusters_before, images_before, misses_before, items_before = previous_state(s3)
        feed, articles, alert_ids = build_feed(location, clusters_before, images_before, misses_before, items_before)
        failed = [sid for sid, s in feed["sources"].items() if not s["ok"]]
        if len(failed) * 2 > len(feed["sources"]) or not feed["items"]:  # a bad run must not replace a good feed
            raise RuntimeError(f"{len(failed)} of {len(feed['sources'])} sources failed; keeping the previous feed")
        articles_status = write_doc(s3, "articles", articles)  # first, so a `full` flag in the feed always has its text
        if articles_status != "ok":
            for item in feed["items"]:
                item.pop("full", None)  # the flag must never promise text that is not there
        try:
            attach_images(
                s3,
                os.environ["DATA_BUCKET"],
                os.environ["DATA_PREFIX"],
                feed["items"],
                images_before,
                fetch_new=time.monotonic() - started < PICTURE_CUTOFF_SECONDS,  # a late run must still write the feed
                misses=misses_before,
                visible=on_screen(feed["items"], feed["clusters"]),  # the stories on screen, most important first
                flat=known_flat(items_before),
            )
            share_cluster_pictures(feed["items"], feed["clusters"])
        except Exception:  # noqa: BLE001  (a feed without pictures beats no feed)
            logger.exception("pictures failed; writing the feed without them")
            for item in feed["items"]:
                for key in ("_image", "_page", "_nopic", "img", "imgAt", "imgFlat", "nopic"):
                    item.pop(key, None)
        s3.put_object(
            Bucket=os.environ["DATA_BUCKET"],
            Key=f"{os.environ['DATA_PREFIX']}/feed.json",
            Body=dumps(feed),
            ContentType="application/json",
        )
    finally:
        docs = {name: future.result() for name, future in side.items()}
        weather_doc = docs.get("weather") if weather_due else weather_kept  # the alerts are pushed from the kept one too
        earnings = docs.pop("earnings", None)
        watch, is_open = watch_doc(docs.pop("markets", None))  # no public markets file: the quotes go to one only you can name
        statuses = {name: write_doc(s3, name, doc) for name, doc in docs.items()}
        if not (watch_key and symbols):
            statuses["earnings"] = "skipped"
            statuses["markets"] = "skipped"
        else:
            now_saved = saved_symbols(s3, watch_key)
            edited = (
                now_saved is not None and now_saved != symbols
            )  # the list was edited meanwhile: the refresh that edit started wins
            statuses["earnings"] = (
                "fresh" if not earnings_due else "superseded" if edited else write_doc(s3, earnings_name(watch_key), earnings)
            )
            statuses["markets"] = (
                "superseded"
                if edited
                else "closed"
                if watch is not None and not quotes_due(s3, watch_key, watch, is_open)
                else write_doc(s3, watch_name(watch_key), watch)
            )
        statuses.setdefault("schedule", "fresh")  # not rebuilt this run
        statuses.setdefault("onthisday", "fresh")
        statuses.setdefault("weather", "fresh")
        statuses.setdefault("kernel", "fresh")
        pool.shutdown(wait=False)
    push_status = notify(s3, feed, started, alert_ids, weather_doc)  # only reached when the feed was written
    return {
        "status": "ok",
        "articles": articles_status,
        **statuses,
        "push": push_status,
        "items": len(feed["items"]),
        "clusters": len(feed["clusters"]),
        "sources": len(feed["sources"]),
        "failed": failed,
    }
