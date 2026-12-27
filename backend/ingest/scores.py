"""Sports scores for data/scores.json: NFL and ATP tennis from ESPN's scoreboard API, international cricket from ESPN's
scoreboard header, asked for yesterday, today and tomorrow (UTC).

ESPN's API is unofficial, so each sport fails soft: `ok` says whether it could be read, and one broken sport never hides the
others. Only when fewer than half could be read does the build raise, so the previous file stays in place."""

import json
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from ingest.feeds import FeedError, clean_text, fetch

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
NFL_URL = f"{ESPN}/football/nfl/scoreboard"
ATP_URL = f"{ESPN}/tennis/atp/scoreboard"
CRICKET_URL = "https://site.api.espn.com/apis/personalized/v2/scoreboard/header?sport=cricket"
JSON_ACCEPT = "application/json"
MAX_PER_SPORT = 20
MAX_NFL = 32  # with the next week added: a full week of results (16) and a full week to come
MAX_CRICKET = 80  # three days of a busy month run to 30 or 40 internationals; none should be cut
WAIT_SECONDS = 8  # a hard cap on the whole fetch; the socket timeout alone can run longer than the fetch deadline
DEADLINE_SECONDS = 6


class ScoresError(Exception):
    """A sport's answer was not usable, or (from build_scores) no sport could be read at all."""


def _link(url: Any) -> str | None:
    """Only http(s) links with a host are kept."""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url.strip())
    return url.strip() if parts.scheme in ("http", "https") and parts.netloc else None


def _state(status: Any) -> tuple[str, str]:
    """(state, detail): state is 'pre', 'live' or 'final'."""
    kind = status["type"]
    state = {"pre": "pre", "in": "live", "post": "final"}.get(kind.get("state"), "pre")
    return state, clean_text(kind.get("shortDetail") or kind.get("description"), 40)


# a game has a "summary" page before and after play; during it ESPN labels its pages "live", "boxscore" and "pbp"
_LIVE_RELS = ("live", "boxscore", "pbp")


def _event_link(links: Any, *, live: bool = False) -> str | None:
    """The game's summary page. Only a game in play falls back to its live page, box score or play-by-play: for one that
    has not started, those pages are empty."""
    rels = ("summary", *_LIVE_RELS) if live else ("summary",)
    for rel in rels:
        for link in links if isinstance(links, list) else []:
            if isinstance(link, dict) and rel in (link.get("rel") or []) and (href := _link(link.get("href"))):
                return href
    return None


def _not_started(status: Any) -> bool:
    """True only when ESPN itself says the event has not started. An unrecognised status is not "not started": showing a
    real score is better than hiding it."""
    return bool(status["type"].get("state") == "pre")


def _score(competitor: dict[str, Any], *, started: bool) -> int | None:
    """The score, or None: a game that has not started has no score (ESPN sends 0 for it)."""
    if not started:
        return None
    try:
        return int(competitor["score"])
    except KeyError, TypeError, ValueError:
        return None


def _when(start: str) -> datetime:
    """A start time as a UTC datetime, so 'Z', '+00:00' and with/without seconds all sort alike. Unparseable sorts first."""
    try:
        parsed = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _order(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Live first, then upcoming (soonest first), then finished (latest first)."""
    rank = {"live": 0, "pre": 1, "final": 2}
    upcoming = sorted((e for e in entries if e["state"] == "pre"), key=lambda e: _when(e["start"]))
    others = sorted((e for e in entries if e["state"] != "pre"), key=lambda e: _when(e["start"]), reverse=True)
    return sorted([*upcoming, *others], key=lambda e: rank[e["state"]])


def parse_nfl(body: bytes) -> list[dict[str, Any]]:
    """ESPN NFL scoreboard JSON -> games, live first, then upcoming, then finished."""
    try:
        events = json.loads(body)["events"]
        games = []
        attempted = 0
        for event in events:
            try:  # one malformed game is skipped; the others are still shown
                if not event["competitions"]:
                    continue  # announced, but no game data yet
                attempted += 1
                teams = {c["homeAway"]: c for c in event["competitions"][0]["competitors"]}
                state, detail = _state(event["status"])
                started = not _not_started(event["status"])
                games.append(
                    {
                        "id": str(event["id"]),
                        "state": state,
                        "detail": detail,
                        "start": str(event["date"]),
                        "home": {
                            "name": clean_text(teams["home"]["team"]["displayName"], 40),
                            "score": _score(teams["home"], started=started),
                        },
                        "away": {
                            "name": clean_text(teams["away"]["team"]["displayName"], 40),
                            "score": _score(teams["away"], started=started),
                        },
                        "url": _event_link(event.get("links"), live=state == "live"),
                    }
                )
            except KeyError, IndexError, TypeError, AttributeError:
                continue
    except (ValueError, KeyError, TypeError) as exc:
        raise ScoresError(f"nfl: not usable ({type(exc).__name__})") from exc
    if attempted and not games:  # games came with data but none could be read: the payload shape changed, not "no games"
        raise ScoresError("nfl: games present but none could be read")
    return _order(games)[:MAX_PER_SPORT]


def _next_week_url(body: bytes) -> str | None:
    """The scoreboard of the week after the one shown, from the season calendar that comes with it; None when there is none."""
    try:
        doc = json.loads(body)
        current = (int(doc["season"]["type"]), int(doc["week"]["number"]))
        weeks = [
            (int(section["value"]), int(entry["value"]))
            for section in doc["leagues"][0]["calendar"]
            for entry in section.get("entries") or []
        ]
        season_type, week = weeks[weeks.index(current) + 1]
    except KeyError, IndexError, TypeError, ValueError, AttributeError:
        return None
    return f"{NFL_URL}?seasontype={season_type}&week={week}"


def _with_next_week(current: list[dict[str, Any]], later: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the next week's games that have not started. A playoff slot with neither team known yet says nothing: left out."""
    seen = {g["id"] for g in current}
    upcoming = [
        g for g in later if g["state"] == "pre" and g["id"] not in seen and {g["home"]["name"], g["away"]["name"]} != {"TBD"}
    ]
    return _order([*current, *upcoming])[:MAX_NFL]


def parse_tennis(body: bytes) -> list[dict[str, Any]]:
    """ESPN ATP scoreboard JSON -> matches from every tournament in the feed, same ordering as NFL."""
    try:
        events = json.loads(body)["events"]
        matches = []
        attempted = 0
        for event in events:
            for group in event.get("groupings") or []:
                for comp in group.get("competitions") or []:
                    attempted += 1
                    try:  # one malformed match is skipped; the others are still shown
                        state, detail = _state(comp["status"])
                        started = not _not_started(comp["status"])
                        players = sorted(comp["competitors"], key=lambda c: c.get("order", 0))
                        matches.append(
                            {
                                "id": str(comp["id"]),
                                "state": state,
                                "detail": detail,
                                "start": str(comp.get("startDate") or comp["date"]),
                                "tournament": clean_text(event.get("name"), 60),
                                "players": [
                                    {
                                        "name": clean_text(p["athlete"]["displayName"], 40),
                                        "sets": [int(s["value"]) for s in p.get("linescores") or []] if started else [],
                                        "winner": bool(p.get("winner")),
                                    }
                                    for p in players
                                ],
                            }
                        )
                    except KeyError, IndexError, TypeError, AttributeError, ValueError:
                        continue
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ScoresError(f"tennis: not usable ({type(exc).__name__})") from exc
    if attempted and not matches:  # matches came with data but none could be read: the payload shape changed
        raise ScoresError("tennis: matches present but none could be read")
    return _order(matches)[:MAX_PER_SPORT]


# ESPN's class ids for official internationals: men's Test, ODI and T20I (1-3), then women's (8-10). Associate members'
# official matches carry the same ids. Domestic and franchise cricket (IPL, BBL included) is "0"; Under-19s have their own.
_INTERNATIONAL = frozenset({"1", "2", "3", "8", "9", "10"})
_DETAIL = re.compile(r"\s*\([^)]*\)")  # "(17.3/20 ov, target 158)"
_STUMPS = re.compile(r"\bstumps\b", re.IGNORECASE)  # ESPN keeps a Test "in" overnight; only its summary says play is over


def _batting(scores: list[str]) -> int | None:
    """Which side is batting: ESPN gives overs only for an innings being (or last) batted, and a target only to a chase."""
    for marker in ("target", "ov"):
        found = [i for i, score in enumerate(scores) if marker in score]
        if len(found) == 1:
            return found[0]
    return None


def _cricket_match(event: dict[str, Any], now: datetime) -> dict[str, Any]:
    home, away = sorted(event["competitors"], key=lambda c: c.get("homeAway") != "home")
    names = [clean_text(c["displayName"], 40) for c in (home, away)]
    scores = [clean_text(c.get("score"), 80) for c in (home, away)]
    state = {"in": "live", "post": "final"}.get(event["status"], "pre")
    start = str(event["date"])
    if state == "live" and not any(scores) and _when(start) > now:  # ESPN calls a match "in" before its start on the day
        state = "pre"
    stumps = state == "live" and bool(_STUMPS.search(str(event.get("summary") or "")))
    live = state == "live" and not stumps
    batting = _batting(scores) if live else None
    sides = [
        " ".join(filter(None, (name, _DETAIL.sub("", score), "*" if i == batting else "")))
        for i, (name, score) in enumerate(zip(names, scores, strict=True))
    ]
    return {
        "id": f"cricket-{event['id']}",
        "line": " v ".join(sides),
        "live": live,
        "over": state == "final",
        **({"note": "Stumps"} if stumps else {}),
        "url": _link(event.get("link")),
        "state": state,  # for ordering; dropped before writing
        "start": start,
    }


def parse_cricket(body: bytes, now: datetime) -> list[dict[str, Any]]:
    """ESPN scoreboard header JSON -> the international matches in it, one score line each; a '*' marks the side batting."""
    try:
        events = [e for sport in json.loads(body)["sports"] for league in sport["leagues"] for e in league["events"]]
        classes = [str((e.get("class") or {}).get("internationalClassId") or "") for e in events]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ScoresError(f"cricket: not usable ({type(exc).__name__})") from exc
    if events and not any(classes):  # without the class nothing can be told apart: the payload shape changed
        raise ScoresError("cricket: no match says what class it is")
    international = [e for e, c in zip(events, classes, strict=True) if c in _INTERNATIONAL]
    matches = []
    for event in international:
        try:  # one malformed match is skipped; the others are still shown
            matches.append(_cricket_match(event, now))
        except KeyError, TypeError, ValueError, AttributeError:
            continue
    if international and not matches:
        raise ScoresError("cricket: matches present but none could be read")
    return matches


def _merge_cricket(days: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The days' matches as one list (a Test is listed on each of its days), live first, then upcoming, then finished."""
    matches = {m["id"]: m for day in days for m in day}
    ordered = _order(list(matches.values()))[:MAX_CRICKET]
    return [{k: v for k, v in m.items() if k not in ("state", "start")} for m in ordered]


def _result(future: Future[Any], fallback: Any) -> Any:
    return future.result() if future.done() else fallback


def _read(url: str, accept: str, parse: Any, get: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "entries": parse(get(url, accept))}
    except FeedError, ScoresError:
        return {"ok": False, "entries": []}


_CRICKET_DAYS = {"cricket-yesterday": -1, "cricket": 0, "cricket-tomorrow": 1}  # in date order: the later day wins


def build_scores(*, getter: Any = None, now: datetime | None = None) -> dict[str, Any]:
    """{"generated", "nfl": {"ok", "entries"}, "tennis": {...}, "cricket": {...}}. Raises ScoresError if under half are
    read."""
    now = now or datetime.now(UTC)
    get = getter or (lambda url, accept: fetch(url, accept=accept, deadline_seconds=DEADLINE_SECONDS))
    nfl_body: list[bytes] = []

    def nfl(body: bytes) -> list[dict[str, Any]]:
        nfl_body.append(body)
        return parse_nfl(body)

    jobs = {
        "nfl": (NFL_URL, JSON_ACCEPT, nfl),
        "tennis": (ATP_URL, JSON_ACCEPT, parse_tennis),
    }
    for name, offset in _CRICKET_DAYS.items():
        day = (now + timedelta(days=offset)).astimezone(UTC)
        jobs[name] = (f"{CRICKET_URL}&dates={day:%Y%m%d}", JSON_ACCEPT, lambda body: parse_cricket(body, now))
    end = time.monotonic() + WAIT_SECONDS
    failed: dict[str, Any] = {"ok": False, "entries": []}
    pool = ThreadPoolExecutor(max_workers=len(jobs) + 1)  # one spare for the next NFL week
    try:
        futures = {s: pool.submit(_read, url, accept, parse, get) for s, (url, accept, parse) in jobs.items()}
        # From the last game of a week until Wednesday 08:00 UTC, ESPN's default scoreboard still shows that week, all finals.
        # The next week is asked for as soon as that is known, so a slow feed of another sport takes none of its time.
        wait([futures["nfl"]], timeout=WAIT_SECONDS)
        current = _result(futures["nfl"], failed)
        later = None
        if current["ok"] and all(g["state"] == "final" for g in current["entries"]) and (url := _next_week_url(nfl_body[0])):
            later = pool.submit(_read, url, JSON_ACCEPT, parse_nfl, get)
        pending = [*futures.values(), *([later] if later else [])]
        wait(pending, timeout=max(0, end - time.monotonic()))
        sports = {s: _result(f, dict(failed)) for s, f in futures.items()}
        if later:
            sports["nfl"]["entries"] = _with_next_week(sports["nfl"]["entries"], _result(later, failed)["entries"])
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # a stalled request is abandoned, not waited for
    days = [sports.pop(name) for name in _CRICKET_DAYS]
    today = sports["cricket"] = days[1]  # without today's matches cricket counts as unread; the other days only add to it
    if today["ok"]:
        today["entries"] = _merge_cricket([d["entries"] for d in days])
    good = sum(v["ok"] for v in sports.values())
    if good * 2 < len(sports):  # a mostly failed run must not replace a good file (same rule as the feed)
        raise ScoresError(f"only {good} of {len(sports)} sports could be read; keeping the previous file")
    return {"generated": now.isoformat(timespec="seconds"), **sports}
