"""Sports scores for data/scores.json: NFL and ATP tennis from ESPN's scoreboard API, cricket from ESPNcricinfo's live RSS
(ESPN's scoreboard header says which of those matches are over).

ESPN's API is unofficial, so each sport fails soft: `ok` says whether it could be read, and one broken sport never hides the
others. Only when fewer than half could be read does the build raise, so the previous file stays in place."""

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET  # noqa: S405  (DOCTYPE/ENTITY declarations are rejected first; see check_safe_xml)
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from ingest.feeds import FeedError, check_safe_xml, clean_text, fetch, parse_xml

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
NFL_URL = f"{ESPN}/football/nfl/scoreboard"
ATP_URL = f"{ESPN}/tennis/atp/scoreboard"
CRICKET_URL = "https://static.espncricinfo.com/rss/livescores.xml"
CRICKET_RESULTS_URL = "https://site.api.espn.com/apis/personalized/v2/scoreboard/header?sport=cricket"
JSON_ACCEPT = "application/json"
XML_ACCEPT = "application/rss+xml, application/xml, text/xml"
MAX_PER_SPORT = 20
MAX_NFL = 32  # with the next week added: a full week of results (16) and a full week to come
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


_SCORE_TOKENS = re.compile(r"\d+(?:/\d+)?\*?|&")  # runs/wickets, the batting star and the innings separator


def _cricket_id(line: str, taken: set[str], position: int) -> str:
    """An id from the team names only, so it survives score updates and reordering of the feed. Two matches with the same
    teams get a numbered suffix; a line with no letters at all falls back to its position."""
    names = " ".join(_SCORE_TOKENS.sub(" ", line).lower().split())
    base = f"cricket-{hashlib.sha256(names.encode()).hexdigest()[:10]}" if names else f"cricket-pos{position}"
    ident, n = base, 1
    while ident in taken:
        n += 1
        ident = f"{base}-{n}"
    taken.add(ident)
    return ident


def parse_cricket(body: bytes) -> list[dict[str, Any]]:
    """ESPNcricinfo live-scores RSS -> matches. The title is one score line; a '*' marks the side now batting."""
    try:
        check_safe_xml(body)
        root = parse_xml(body)
    except (FeedError, ET.ParseError) as exc:
        raise ScoresError(f"cricket: not usable ({type(exc).__name__})") from exc
    matches = []
    taken: set[str] = set()
    for n, item in enumerate(root.iter("item")):
        line = clean_text(item.findtext("title"))
        if line:
            ident = clean_text(item.findtext("guid") or item.findtext("link"), 200)  # stable; the score line changes every update
            matches.append(
                {
                    "id": ident
                    if _link(ident)
                    else _cricket_id(line, taken, n),  # never the raw score line: it changes constantly
                    "line": line,
                    "live": "*" in line,
                    "url": _link(item.findtext("link")),
                }
            )
    return matches[:MAX_PER_SPORT]


def parse_cricket_finished(body: bytes) -> set[str]:
    """ESPN scoreboard header JSON -> ids of the matches that are over. The ids are the ones in cricinfo's match links."""
    try:
        return {
            str(event["id"])
            for sport in json.loads(body)["sports"]
            for league in sport["leagues"]
            for event in league["events"]
            if event.get("status") == "post"
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ScoresError(f"cricket results: not usable ({type(exc).__name__})") from exc


_MATCH_ID = re.compile(r"/match/(\d+)\.html")


def _match_id(match: dict[str, Any]) -> str | None:
    found = _MATCH_ID.search(f"{match['id']} {match['url']}")
    return found[1] if found else None


def _mark_finished(matches: list[dict[str, Any]], finished: set[str]) -> list[str]:
    """Mark the matches that are over, returning their ids. The RSS keeps the '*' on the side that batted last after the
    match ends, so ESPN's word on that wins."""
    over = []
    for m in matches:
        ident = _match_id(m)
        if ident and ident in finished:
            m.update(live=False, over=True, line=" ".join(m["line"].replace("*", " ").split()))
            over.append(ident)
    return over


def _finished_before(previous: Any) -> list[str]:
    """The finished match ids in the last scores.json: ESPN stops listing a match before the RSS does."""
    ids = previous.get("cricketOver") if isinstance(previous, dict) else None
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _result(future: Future[Any], fallback: Any) -> Any:
    return future.result() if future.done() else fallback


def _read(url: str, accept: str, parse: Any, get: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "entries": parse(get(url, accept))}
    except FeedError, ScoresError:
        return {"ok": False, "entries": []}


def build_scores(*, getter: Any = None, now: datetime | None = None, previous: Any = None) -> dict[str, Any]:
    """{"generated", "nfl": {"ok", "entries"}, "tennis": {...}, "cricket": {...}, "cricketOver": [ids]}. `previous` is the
    last document written. Raises ScoresError if under half are read."""
    now = now or datetime.now(UTC)
    get = getter or (lambda url, accept: fetch(url, accept=accept, deadline_seconds=DEADLINE_SECONDS))
    nfl_body: list[bytes] = []

    def nfl(body: bytes) -> list[dict[str, Any]]:
        nfl_body.append(body)
        return parse_nfl(body)

    jobs = {
        "nfl": (NFL_URL, JSON_ACCEPT, nfl),
        "tennis": (ATP_URL, JSON_ACCEPT, parse_tennis),
        "cricket": (CRICKET_URL, XML_ACCEPT, parse_cricket),
        "results": (CRICKET_RESULTS_URL, JSON_ACCEPT, parse_cricket_finished),  # not a sport: it only corrects cricket
    }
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
    results = sports.pop("results")
    over = _finished_before(previous)
    if sports["cricket"]["ok"]:  # kept as it was when the RSS could not be read, so nothing is forgotten
        finished = {*over, *(results["entries"] if results["ok"] else ())}
        over = _mark_finished(sports["cricket"]["entries"], finished)
    good = sum(v["ok"] for v in sports.values())
    if good * 2 < len(sports):  # a mostly failed run must not replace a good file (same rule as the feed)
        raise ScoresError(f"only {good} of {len(sports)} sports could be read; keeping the previous file")
    return {"generated": now.isoformat(timespec="seconds"), **sports, "cricketOver": over}
