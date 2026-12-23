"""Push notifications for breaking stories, sent from the ingest Lambda after the feed is written.

One user, one phone. The phone's Web Push subscription, the app's own origin (`site`, the VAPID `sub` claim) and the
notification preferences live in the SecureString parameter named by PUSH_REG_PARAM (registered by hand, never in the repo);
the VAPID private key (a PEM) is in the one named by PUSH_KEY_PARAM.
Nothing is sent if either is missing or invalid. A failure here is logged and never touches the feed.

Which stories qualify (strict on purpose, so a push means something):
  - six or more distinct outlets in one cluster, newest article under two hours old, topic switched on; or
  - a lead headline that starts with BREAKING / Developing / LIVE from an outlet on the trusted list, same age and topic rules.
Quiet hours hold pushes back (they are not marked sent, so a still-fresh story can go out afterwards). At most 2 pushes per run
and 5 per local day, and one story is pushed once (by cluster id, and by item ids in case its cluster merges into another): the
sent ids are kept in a private state file, pruned after 3 days.

Weather alerts: each active National Weather Service alert of Severe or Extreme severity (from the weather document the run just
built), not yet ended and not yet sent, when the registration has `weather` on. They go first, are sent through quiet hours (a
tornado warning at 3 a.m. is the point), and do not use up the daily cap, so a busy news day cannot hold one back; the per-run cap
still applies. Their sent ids start with "wx:".

Village alerts are another kind: every item from a feed listed under `alerts` in the location parameter, under two days old and
not yet sent, when the registration has `alerts` on (the default). They go before breaking stories, are sent through quiet hours
(an alert feed is rare and official), and share the per-run and per-day caps. Their sent ids start with "alert:"."""

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import boto3
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric import ec

from ingest import webpush
from ingest.articles import dumps

logger = logging.getLogger()

TOPICS = frozenset({"us", "world", "india", "sports", "tech", "business", "local"})
MIN_SOURCES = 6
MAX_AGE = timedelta(hours=2)
ALERT_MAX_AGE = timedelta(days=2)  # an official alert feed is quiet: an item a day old is still news
PER_RUN = 2
PER_DAY = 5
KEEP = timedelta(days=3)
KEEP_WEATHER = timedelta(days=14)  # a long-lived warning (a heat wave) must not be pushed again when its dedupe entry ages out
WEATHER_REPEAT = timedelta(hours=6)  # the NWS reissues a continuing warning under a new id: one push per event name per 6 hours
QUOTE_FRESH = timedelta(hours=2)  # a quote whose last trade is older than this is yesterday's session, not news
UNCAPPED = frozenset({"weather", "price"})  # exempt from the daily cap (weather also ignores quiet hours)
DEFAULT_QUIET = (22 * 60, 7 * 60)  # 22:00 to 07:00, when the registration says nothing
CONFIG_TTL_SECONDS = 600  # an edit to the parameters reaches a warm container within this long
NEGATIVE_TTL_SECONDS = 60  # "not set up" is re-checked sooner, so registering the phone takes effect within a minute
TRUSTED = frozenset({"BBC News", "NPR", "PBS NewsHour", "CBS News", "ABC News", "NBC News", "The Guardian", "Al Jazeera", "DW"})
NO_SOLO_PUSH = frozenset({"us-weather"})  # a search whose items carry real outlet names: weather has its own push
BREAKING = re.compile(r"\s*(?:breaking(?:\s+news)?|developing|live)\s*[:|–—-]", re.IGNORECASE)
WEATHER_SEVERITIES = frozenset({"Severe", "Extreme"})  # Moderate and Minor (a wind advisory, a frost) are not worth a buzz
TITLE_CHARS = 140
BODY_CHARS = 100


@dataclass(frozen=True)
class Registration:
    """The phone's subscription and what it asked for."""

    subscription: dict[str, Any]  # {"endpoint", "keys": {"p256dh", "auth"}}
    topics: frozenset[str]
    weather: bool  # push severe National Weather Service alerts
    quiet: tuple[int, int] | None  # minutes after local midnight: (start, end), end may be before start
    tz: ZoneInfo
    site: str  # https://<the app's origin>: the VAPID `sub` claim (the deploy cannot know it: see parse_registration)
    alerts: bool = True  # push the village alert feeds (a registration made before this existed gets them)
    prices: bool = True  # push the price alerts you set (a registration made before this existed gets them)


@dataclass(frozen=True)
class Notification:
    """One message to send. `kind` lets other producers (weather alerts, later) share the caps, quiet hours and state."""

    kind: str
    id: str  # the dedupe key: a cluster id for breaking stories
    title: str
    body: str
    url: str
    topic: str
    members: tuple[str, ...] = ()  # breaking: the story's item ids, so it is not pushed again under another cluster id
    group: str = ""  # weather: "wxe:<event>", a second dedupe key (the NWS reissues a continuing warning under a new id)

    def payload(self) -> dict[str, str]:
        return {"title": self.title, "body": self.body, "url": self.url, "tag": self.id}


def _minutes(text: Any) -> int | None:
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text) if isinstance(text, str) else None
    return int(match[1]) * 60 + int(match[2]) if match else None


def parse_registration(raw: str) -> Registration | None:
    """The registration parameter's JSON, checked. None (with one log line, never the value) if it is not usable."""
    try:
        doc = json.loads(raw)
        sub = doc["subscription"]
        endpoint, keys = sub["endpoint"], sub["keys"]
        if (
            doc.get("v") != 1
            or not isinstance(endpoint, str)
            or not isinstance(keys["p256dh"], str)
            or not isinstance(keys["auth"], str)
        ):
            raise ValueError("shape")
        webpush.check_endpoint(endpoint)
        site = doc.get("site", os.environ.get("SITE_URL", ""))  # the app writes its own origin; SITE_URL is an optional fallback
        if not (isinstance(site, str) and site.startswith("https://") and len(site) > len("https://")):
            raise ValueError("site")
        prefs = doc.get("prefs") or {}
        topics = prefs.get("topics", ["us", "world", "india", "sports", "local"])
        if not isinstance(topics, list):
            raise ValueError("topics")
        quiet: tuple[int, int] | None = DEFAULT_QUIET
        if "quiet" in prefs:
            q = prefs["quiet"]
            if q is None:
                quiet = None  # no quiet hours asked for
            elif isinstance(q, dict) and _minutes(q.get("start")) is not None and _minutes(q.get("end")) is not None:
                quiet = (_minutes(q["start"]) or 0, _minutes(q["end"]) or 0)
        return Registration(
            subscription={"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}},
            topics=frozenset(t for t in topics if t in TOPICS),
            weather=prefs.get("weather") is True,
            quiet=quiet,
            tz=ZoneInfo(str(prefs.get("tz", "UTC"))),
            site=site.rstrip("/"),
            alerts=prefs.get("alerts") is not False,
            prices=prefs.get("prices", prefs.get("vix")) is not False,  # "vix" is the switch it replaced
        )
    except Exception:  # noqa: BLE001  (bad JSON, a missing field, an unknown time zone: all mean "not registered")
        logger.warning("push registration is missing or invalid; no notifications are sent")
        return None


def _when(text: Any) -> datetime | None:
    """An ISO time as an aware datetime (no offset means UTC), or None if it is not one."""
    try:
        when = datetime.fromisoformat(text)
    except TypeError, ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def in_quiet(now: datetime, reg: Registration) -> bool:
    """Whether `now` falls inside the quiet hours, in the registration's time zone (a window may cross midnight)."""
    if reg.quiet is None:
        return False
    start, end = reg.quiet
    local = now.astimezone(reg.tz)
    minute = local.hour * 60 + local.minute
    if start == end:
        return False
    return start <= minute < end if start < end else minute >= start or minute < end


def local_day(now: datetime, reg: Registration) -> str:
    return now.astimezone(reg.tz).strftime("%Y-%m-%d")


def breaking(feed: dict[str, Any], reg: Registration, sent: dict[str, Any], now: datetime) -> list[Notification]:
    """The clusters that qualify, most outlets first (then newest). Already-sent ones are left out."""
    items = {i["id"]: i for i in feed.get("items", [])}
    found: list[tuple[int, datetime, Notification]] = []
    for cluster in feed.get("clusters", []):
        if cluster["id"] in sent or cluster["topic"] not in reg.topics:
            continue
        members = tuple(str(i) for i in cluster.get("items", []))
        if any(f"item:{i}" in sent for i in members):  # already pushed, then merged into a cluster with another id
            continue
        published = _when(cluster["published"])
        if published is None or now - published >= MAX_AGE:
            continue
        lead = items.get(cluster["lead"], {})
        source = str(lead.get("source", ""))
        title = str(cluster["title"])
        if not (
            cluster["sources"] >= MIN_SOURCES
            or (source in TRUSTED and lead.get("source_id") not in NO_SOLO_PUSH and BREAKING.match(title))
        ):
            continue
        many = cluster["sources"] > 1
        found.append(
            (
                cluster["sources"],
                published,
                Notification(
                    kind="breaking",
                    id=cluster["id"],
                    title=title[:TITLE_CHARS],
                    body=(f"{cluster['sources']} outlets \u00b7 {source}" if many else source)[:BODY_CHARS],
                    url=f"/#/story/{cluster['id']}" if many else f"/#/read/{cluster['lead']}",
                    topic=cluster["topic"],
                    members=members,
                ),
            )
        )
    found.sort(key=lambda f: f[1], reverse=True)  # newest first (by the instant, whatever the offset)...
    found.sort(key=lambda f: -f[0])  # ...then most outlets first (the sort is stable)
    return [n for _, _, n in found]


def village_alerts(
    feed: dict[str, Any], reg: Registration, sent: dict[str, Any], now: datetime, alert_ids: Iterable[str]
) -> list[Notification]:
    """The items from the alert feeds (`alert_ids`) that are under ALERT_MAX_AGE old and not yet sent, newest first."""
    if not reg.alerts:
        return []
    wanted = set(alert_ids)
    found: list[tuple[datetime, Notification]] = []
    for item in feed.get("items", []):
        key = f"alert:{item.get('id')}"
        if item.get("id") not in wanted or key in sent:
            continue
        published = _when(item.get("published"))
        if published is None or now - published >= ALERT_MAX_AGE:
            continue
        found.append(
            (
                published,
                Notification(
                    kind="alert",
                    id=key,
                    title=str(item.get("title", ""))[:TITLE_CHARS],
                    body=str(item.get("source", ""))[:BODY_CHARS],
                    url=f"/#/read/{item['id']}",
                    topic="local",
                ),
            )
        )
    found.sort(key=lambda f: f[0], reverse=True)
    return [n for _, n in found]


def weather_alerts(weather: dict[str, Any] | None, reg: Registration, sent: dict[str, Any], now: datetime) -> list[Notification]:
    """The Severe or Extreme NWS alerts in the weather document that have not ended and are not yet sent, most severe first."""
    if not reg.weather or not isinstance(weather, dict):
        return []
    found = []
    for alert in weather.get("alerts") or []:
        if not isinstance(alert, dict) or alert.get("severity") not in WEATHER_SEVERITIES or not alert.get("id"):
            continue
        key = f"wx:{alert['id']}"
        event = str(alert.get("event") or "Weather alert")
        group = f"wxe:{event}"
        ends = _when(alert.get("ends")) if alert.get("ends") else None
        if key in sent or (ends is not None and ends <= now):
            continue
        last = _when(sent.get(group))
        if last is not None and now - last < WEATHER_REPEAT:
            continue
        found.append(
            (
                alert["severity"] != "Extreme",  # False sorts first
                Notification(
                    kind="weather",
                    id=key,
                    title=event[:TITLE_CHARS],
                    body=str(alert.get("headline") or alert.get("instruction") or "")[:BODY_CHARS],
                    url="/",
                    topic="local",
                    group=group,
                ),
            )
        )
    found.sort(key=lambda f: f[0])
    return [n for _, n in found]


def _level(value: float) -> str:
    """A level as plain text, whole numbers without a decimal point and no six-digit rounding (it is part of the dedupe key)."""
    return format(value, "f").rstrip("0").rstrip(".") if value != int(value) else str(int(value))


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def price_alerts(
    rules: Iterable[dict[str, Any]], quotes: dict[str, dict[str, Any]], reg: Registration, sent: dict[str, Any], now: datetime
) -> list[Notification]:
    """One push per rule per local day when the symbol's price or its day high (above) or low (below) is at the rule's level."""
    if not reg.prices:
        return []
    found = []
    for rule in rules:
        symbol, above, level = rule["symbol"], rule["dir"] == "above", float(rule["level"])
        quote = quotes.get(symbol)
        if not isinstance(quote, dict) or quote.get("ok") is not True:
            continue
        traded = _when(quote.get("last_trade"))
        if traded is None or not timedelta(0) <= now - traded < QUOTE_FRESH:
            continue
        price, extreme = _number(quote.get("price")), _number(quote.get("day_high" if above else "day_low"))
        seen = [v for v in (price, extreme) if v is not None]
        key = f"px:{symbol}:{rule['dir']}:{_level(level)}:{local_day(now, reg)}"
        reached = bool(seen) and (max(seen) >= level if above else min(seen) <= level)
        if not reached or key in sent:
            continue
        label = symbol.lstrip("^")
        pct = _number(quote.get("change_pct"))
        parts = [
            f"Now {price:g}" if price is not None else "",
            f"day {'high' if above else 'low'} {extreme:g}" if extreme is not None else "",
            f"{pct:+.1f}% today" if pct is not None else "",
        ]
        body = " \u00b7 ".join(p for p in parts if p)
        found.append(
            Notification(
                kind="price",
                id=key,
                title=f"{label} {rule['dir']} {_level(level)}",
                body=body[:BODY_CHARS],
                url="/",
                topic="business",
            )
        )
    return found


def candidates(
    feed: dict[str, Any],
    reg: Registration,
    sent: dict[str, Any],
    now: datetime,
    alert_ids: Iterable[str] = (),
    quiet: bool = False,
    weather: dict[str, Any] | None = None,
    prices: tuple[Iterable[dict[str, Any]], dict[str, dict[str, Any]]] = ((), {}),
) -> list[Notification]:
    """Everything that could be pushed now: weather alerts, then village alerts, then price alerts and breaking stories unless it
    is quiet (the two kinds of alert go through quiet hours). The caps, dedupe and state in run_push apply to all of them."""
    return [
        *weather_alerts(weather, reg, sent, now),
        *village_alerts(feed, reg, sent, now, alert_ids),
        *([] if quiet else [*price_alerts(*prices, reg, sent, now), *breaking(feed, reg, sent, now)]),
    ]


@dataclass(frozen=True)
class Config:
    registration: Registration
    key: ec.EllipticCurvePrivateKey
    state_name: str  # data/<state_name>.json, a hash of the private key: not guessable


_config: tuple[float, Config | None] | None = None


def reset_config_cache() -> None:
    global _config
    _config = None


def _configured() -> bool:
    """Whether the deploy set the two parameter names."""
    return bool(os.environ.get("PUSH_KEY_PARAM") and os.environ.get("PUSH_REG_PARAM"))


def _read_config(ssm: Any) -> Config | None:
    try:
        raw_key = str(ssm.get_parameter(Name=os.environ["PUSH_KEY_PARAM"], WithDecryption=True)["Parameter"]["Value"])
        raw_reg = str(ssm.get_parameter(Name=os.environ["PUSH_REG_PARAM"], WithDecryption=True)["Parameter"]["Value"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ParameterNotFound":
            raise
        logger.info("push is not set up (parameter not found)")
        return None
    registration = parse_registration(raw_reg)
    if registration is None:
        return None
    try:
        key = webpush.load_vapid_key(raw_key)
    except webpush.PushError:
        logger.warning("the VAPID private key is not valid; no notifications are sent")
        return None
    return Config(registration, key, "push-" + hashlib.sha256(("push:" + raw_key.strip()).encode()).hexdigest())


def load_config(ssm: Any = None) -> Config | None:
    """The push configuration, read at most every CONFIG_TTL_SECONDS (None when not set up or not valid). A failed re-read keeps
    the last good value; a failed first read raises (the caller logs it, and the feed is unaffected)."""
    global _config
    if not _configured():
        logger.info("push is not configured")
        return None
    now = time.monotonic()
    if _config is not None and now - _config[0] < (CONFIG_TTL_SECONDS if _config[1] is not None else NEGATIVE_TTL_SECONDS):
        return _config[1]
    try:
        config = _read_config(ssm or boto3.client("ssm"))
    except Exception:
        if _config is None:
            raise
        logger.warning("could not refresh the push parameters; using the last good value")
        return _config[1]
    _config = (now, config)
    return config


def load_state(s3: Any, name: str, now: datetime) -> dict[str, Any]:
    """{"sent": {cluster id or "item:<id>": iso time}, "days": {local day: count}}, with entries older than KEEP dropped.
    A missing file is an empty state; any other read error is raised, so a storage hiccup never turns into the same story
    pushed again."""
    try:
        body = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=f"{os.environ['DATA_PREFIX']}/{name}.json")["Body"].read()
        doc = json.loads(body)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
            raise
        doc = {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    cutoff = now - KEEP
    weather_cutoff = now - KEEP_WEATHER
    sent_raw, days_raw = doc.get("sent"), doc.get("days")
    sent = {}
    for cid, at in (sent_raw if isinstance(sent_raw, dict) else {}).items():
        when = _when(at)
        if when is not None and when >= (weather_cutoff if str(cid).startswith("wx:") else cutoff):
            sent[cid] = at
    oldest_day = cutoff.date().isoformat()
    days = {d: n for d, n in (days_raw if isinstance(days_raw, dict) else {}).items() if isinstance(n, int) and d >= oldest_day}
    state: dict[str, Any] = {"sent": sent, "days": days}
    if isinstance(doc.get("seeded"), str):
        state["seeded"] = doc["seeded"]  # when the alert feeds were first seen (see run_push); never pruned
    if isinstance(doc.get("wx_seeded"), str):
        state["wx_seeded"] = doc["wx_seeded"]  # the same for weather alerts
    return state


def save_state(s3: Any, name: str, state: dict[str, Any], now: datetime) -> None:
    s3.put_object(
        Bucket=os.environ["DATA_BUCKET"],
        Key=f"{os.environ['DATA_PREFIX']}/{name}.json",
        Body=dumps({"generated": now.isoformat(timespec="seconds"), **state}),
        ContentType="application/json",
    )


def run_push(
    s3: Any,
    feed: dict[str, Any],
    alert_ids: Iterable[str] = (),
    *,
    now: datetime | None = None,
    config: Config | None = None,
    sender: Callable[..., int] = webpush.send,
    weather: dict[str, Any] | None = None,
    prices: tuple[Iterable[dict[str, Any]], dict[str, dict[str, Any]]] = ((), {}),
) -> str:
    """Send what qualifies. Returns a short status for the run's result: off, quiet, none, sent:N, expired or failed.
    `alert_ids` are the feed items that came from the village alert feeds; `weather` is the run's weather document;
    `prices` is the (rules, quotes) of your price alerts (the markets-only run)."""
    now = now or datetime.now(UTC)
    config = config or load_config()
    if config is None:
        return "off"
    reg = config.registration
    alert_ids = set(alert_ids)
    quiet = in_quiet(now, reg)
    urgent = bool(alert_ids and reg.alerts) or bool(weather_alerts(weather, reg, {}, now))
    if quiet and not urgent:
        return "quiet"
    state = load_state(s3, config.state_name, now)
    if alert_ids and reg.alerts and "seeded" not in state:
        # The first run that sees the alert feeds: what they already hold is old news, not a burst of alerts (some at night).
        # Mark it sent without pushing; only items that appear from now on are pushed.
        for note in village_alerts(feed, reg, state["sent"], now, alert_ids):
            state["sent"][note.id] = now.isoformat(timespec="seconds")
        state["seeded"] = now.isoformat(timespec="seconds")
        try:
            save_state(s3, config.state_name, state, now)
        except Exception:  # noqa: BLE001
            logger.exception("could not save the push state; the existing alerts may be pushed")
    if (
        reg.weather
        and "wx_seeded" not in state
        and isinstance(weather, dict)
        and weather.get("alerts_ok") is True  # a failed alerts read says nothing: seed on a run that could read them
    ):
        # The first run that can read the alerts (or the first after weather was switched on): what is active now is not new.
        for note in weather_alerts(weather, reg, {}, now):
            state["sent"][note.id] = now.isoformat(timespec="seconds")
            state["sent"][note.group] = now.isoformat(timespec="seconds")
        state["wx_seeded"] = now.isoformat(timespec="seconds")
        try:
            save_state(s3, config.state_name, state, now)
        except Exception:  # noqa: BLE001
            logger.exception("could not save the push state; the active weather alerts may be pushed")
    day = local_day(now, reg)
    room = max(min(PER_RUN, PER_DAY - state["days"].get(day, 0)), 0)
    wanted = candidates(feed, reg, state["sent"], now, alert_ids, quiet, weather, prices)
    others = [n for n in wanted if n.kind not in UNCAPPED]
    # Weather and price alerts are exempt from the daily cap, but one slot a run stays free for the rest when there is any, so a
    # storm's string of alerts cannot starve a breaking story or a village alert for hours.
    urgent_first = [n for n in wanted if n.kind in UNCAPPED][: PER_RUN - 1 if others and room else PER_RUN]
    rest = others[: max(min(room, PER_RUN - len(urgent_first)), 0)]
    todo = [*urgent_first, *rest]
    status = "quiet" if quiet else "none"
    count = 0
    for note in todo:
        try:
            sender(reg.subscription, note.payload(), config.key, reg.site)
        except webpush.Expired:
            logger.error("push subscription expired (the push service answered 404 or 410): register the phone again")
            status = "expired"
            break
        except Exception as exc:  # noqa: BLE001  (a bad key, a network failure, a rejection: stop, never raise)
            reason = exc if isinstance(exc, webpush.PushError) else type(exc).__name__  # PushError texts never hold secrets
            logger.warning("push failed (%s); stopping for this run", reason)
            status = "failed"
            break
        state["sent"][note.id] = now.isoformat(timespec="seconds")
        for item_id in note.members:
            state["sent"][f"item:{item_id}"] = now.isoformat(timespec="seconds")
        if note.group:
            state["sent"][note.group] = now.isoformat(timespec="seconds")
        if note.kind not in UNCAPPED:
            state["days"][day] = state["days"].get(day, 0) + 1
        count += 1
        status = f"sent:{count}"
        try:  # after each message, so a run that dies mid-way never repeats one that already went
            save_state(s3, config.state_name, state, now)
        except Exception:  # noqa: BLE001
            logger.exception("could not save the push state; the same stories may be pushed again next run")
    return status


def send_test(
    *,
    config: Config | None = None,
    sender: Callable[..., int] = webpush.send,
) -> str:
    """One fixed test message, for checking the whole path by hand (invoke the Lambda with {"only": "push-test"}). Ignores
    quiet hours, the caps and the dedupe state on purpose, and records nothing. Returns off, sent, expired or failed."""
    config = config or load_config()
    if config is None:
        return "off"
    reg = config.registration
    tag = f"push-test-{int(datetime.now(UTC).timestamp())}"  # unique, so a second test is not folded into the first
    note = {"title": "Test notification", "body": "Push is working.", "url": "/", "tag": tag}
    try:
        sender(reg.subscription, note, config.key, reg.site)
    except webpush.Expired:
        logger.error("push subscription expired (the push service answered 404 or 410): register the phone again")
        return "expired"
    except Exception as exc:  # noqa: BLE001
        reason = exc if isinstance(exc, webpush.PushError) else type(exc).__name__
        logger.warning("push test failed (%s)", reason)
        return "failed"
    return "sent"
