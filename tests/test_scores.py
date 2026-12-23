import json
import threading
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape

import pytest

from ingest import scores
from ingest.feeds import FeedError
from ingest.scores import ScoresError, build_scores, parse_cricket, parse_nfl, parse_tennis

NOW = datetime(2026, 11, 13, 15, 0, tzinfo=UTC)


def competitor(side: str, name: str, score: Any = "0") -> dict[str, Any]:
    return {"homeAway": side, "score": score, "team": {"displayName": name}}


def game(gid: str, state: str, date: str, home: Any = None, away: Any = None, **over: Any) -> dict[str, Any]:
    kind = {"pre": "STATUS_SCHEDULED", "in": "STATUS_IN_PROGRESS", "post": "STATUS_FINAL"}[state]
    return {
        "id": gid,
        "date": date,
        "status": {"type": {"state": state, "name": kind, "shortDetail": f"detail {gid}"}},
        "competitions": [
            {"competitors": [home or competitor("home", f"Home {gid}", "21"), away or competitor("away", f"Away {gid}", "14")]}
        ],
        "links": [
            {"rel": ["boxscore", "desktop"], "href": "https://example.com/box"},
            {"rel": ["summary", "desktop", "event"], "href": f"https://example.com/game/{gid}"},
        ],
        **over,
    }


def nfl_doc(*events: dict[str, Any]) -> bytes:
    return json.dumps({"events": list(events)}).encode()


def test_parse_nfl_reads_a_game() -> None:
    (g,) = parse_nfl(nfl_doc(game("1", "post", "2026-11-13T01:15Z")))
    assert g == {
        "id": "1",
        "state": "final",
        "detail": "detail 1",
        "start": "2026-11-13T01:15Z",
        "home": {"name": "Home 1", "score": 21},
        "away": {"name": "Away 1", "score": 14},
        "url": "https://example.com/game/1",
    }


def test_parse_nfl_orders_live_then_upcoming_then_final() -> None:
    got = parse_nfl(
        nfl_doc(
            game("old", "post", "2026-11-09T18:00Z"),
            game("new", "post", "2026-11-12T18:00Z"),
            game("late", "pre", "2026-11-17T18:00Z"),
            game("soon", "pre", "2026-11-15T18:00Z"),
            game("now", "in", "2026-11-13T14:00Z"),
        )
    )
    assert [g["id"] for g in got] == ["now", "soon", "late", "new", "old"]
    assert got[0]["state"] == "live"


def test_parse_nfl_tolerates_missing_scores_links_and_unknown_state() -> None:
    odd = game("1", "pre", "2026-11-13T01:15Z", home=competitor("home", "H", None), away=competitor("away", "A", "x"), links=None)
    odd["status"]["type"]["state"] = "mystery"
    (g,) = parse_nfl(nfl_doc(odd))
    assert g["home"]["score"] is None and g["away"]["score"] is None and g["url"] is None and g["state"] == "pre"


def test_a_game_that_has_not_started_has_no_score() -> None:
    pre = game("1", "pre", "2026-11-14T01:15Z", home=competitor("home", "H", "0"), away=competitor("away", "A", "0"))
    live = game("2", "in", "2026-11-13T01:15Z", home=competitor("home", "H", "0"), away=competitor("away", "A", "3"))
    got = {g["id"]: g for g in parse_nfl(nfl_doc(pre, live))}
    assert got["1"]["home"]["score"] is None and got["1"]["away"]["score"] is None
    assert got["2"]["home"]["score"] == 0 and got["2"]["away"]["score"] == 3  # a real 0 stays 0 once play has started


def test_an_unrecognised_status_does_not_hide_a_real_score() -> None:
    delayed = game("1", "in", "2026-11-13T01:15Z", home=competitor("home", "H", "7"), away=competitor("away", "A", "3"))
    delayed["status"]["type"]["state"] = "delayed"  # not a state we know; the score is real
    (g,) = parse_nfl(nfl_doc(delayed))
    assert g["state"] == "pre" and g["home"]["score"] == 7 and g["away"]["score"] == 3


def test_an_unreadable_score_in_a_started_game_is_none() -> None:
    bad = game("1", "in", "2026-11-13T01:15Z", home=competitor("home", "H", "x"), away=competitor("away", "A", None))
    (g,) = parse_nfl(nfl_doc(bad))
    assert g["home"]["score"] is None and g["away"]["score"] is None


def test_parse_nfl_empty_scoreboard_is_fine_but_unreadable_events_are_an_error() -> None:
    assert parse_nfl(nfl_doc()) == []  # a quiet week
    assert parse_nfl(nfl_doc({"id": "x", "competitions": []}, {"id": "y"})) == []  # announced games with no data yet
    broken = {"id": "x", "competitions": [{"competitors": []}], "status": {"type": {"state": "pre"}}}
    with pytest.raises(ScoresError, match="games present"):
        parse_nfl(nfl_doc(broken))  # games came with data but none were readable: the payload changed shape


def test_parse_nfl_keeps_only_web_links() -> None:
    bad = game(
        "1", "post", "2026-11-13T01:15Z", links=[{"rel": ["summary"], "href": "javascript:alert(1)"}, "nope", {"rel": None}]
    )
    assert parse_nfl(nfl_doc(bad))[0]["url"] is None
    not_text = game("2", "post", "2026-11-13T01:15Z", links=[{"rel": ["summary"], "href": 5}])
    assert parse_nfl(nfl_doc(not_text))[0]["url"] is None


def test_parse_nfl_skips_a_malformed_game_and_keeps_the_rest() -> None:
    got = parse_nfl(nfl_doc({}, {"id": "x", "competitions": []}, None, game("ok", "post", "2026-11-13T01:15Z")))  # type: ignore[arg-type]
    assert [g["id"] for g in got] == ["ok"]


def test_parse_nfl_is_capped() -> None:
    got = parse_nfl(nfl_doc(*[game(str(i), "post", f"2026-11-13T01:{i:02d}Z") for i in range(30)]))
    assert len(got) == scores.MAX_PER_SPORT


@pytest.mark.parametrize("body", [b"nope", b"[]", b"{}", b'{"events": 5}'])
def test_parse_nfl_rejects_bad_input(body: bytes) -> None:
    with pytest.raises(ScoresError):
        parse_nfl(body)


def player(name: str, order: int, sets: list[Any], winner: bool = False) -> dict[str, Any]:
    return {"order": order, "winner": winner, "athlete": {"displayName": name}, "linescores": [{"value": v} for v in sets]}


def match(mid: str, state: str, date: str, players: Any = None, **over: Any) -> dict[str, Any]:
    return {
        "id": mid,
        "date": date,
        "status": {"type": {"state": state, "description": "Final" if state == "post" else "Scheduled"}},
        "competitors": players or [player("Player B", 2, [7.0, 4.0, 7.0], True), player("Player A", 1, [5.0, 6.0, 6.0])],
        **over,
    }


def tennis_doc(*matches: dict[str, Any], name: str = "Example Open") -> bytes:
    return json.dumps({"events": [{"name": name, "groupings": [{"competitions": list(matches)}]}]}).encode()


def test_parse_tennis_reads_a_match() -> None:
    (m,) = parse_tennis(tennis_doc(match("7", "post", "2026-11-07T10:00Z", startDate="2026-11-07T11:00Z")))
    assert m == {
        "id": "7",
        "state": "final",
        "detail": "Final",
        "start": "2026-11-07T11:00Z",
        "tournament": "Example Open",
        "players": [
            {"name": "Player A", "sets": [5, 6, 6], "winner": False},
            {"name": "Player B", "sets": [7, 4, 7], "winner": True},
        ],
    }


def test_parse_tennis_orders_like_nfl_and_uses_date_when_no_start_date() -> None:
    got = parse_tennis(
        tennis_doc(
            match("done", "post", "2026-11-07T10:00Z"),
            match("soon", "pre", "2026-11-15T10:00Z"),
            match("live", "in", "2026-11-13T10:00Z"),
        )
    )
    assert [m["id"] for m in got] == ["live", "soon", "done"] and got[0]["start"] == "2026-11-13T10:00Z"


def test_parse_tennis_handles_tournaments_without_groupings_and_bad_matches() -> None:
    body = json.dumps(
        {
            "events": [
                {"name": "No groups"},
                {
                    "name": "Bad",
                    "groupings": [{"competitions": [{}, match("x", "post", "2026-11-07T10:00Z", players=[{}]), None]}],
                },
                {"name": "Fine", "groupings": [{}, {"competitions": [match("ok", "post", "2026-11-07T10:00Z")]}]},
            ]
        }
    ).encode()
    assert [m["id"] for m in parse_tennis(body)] == ["ok"]


def test_a_match_that_has_not_started_has_no_sets() -> None:
    pre = match("1", "pre", "2026-11-15T10:00Z", players=[player("Player A", 1, [0.0]), player("Player B", 2, [0.0])])
    (m,) = parse_tennis(tennis_doc(pre))
    assert [p["sets"] for p in m["players"]] == [[], []]


def test_parse_tennis_empty_scoreboard_is_fine_but_unreadable_matches_are_an_error() -> None:
    assert parse_tennis(b'{"events": []}') == []  # nothing scheduled
    assert (
        parse_tennis(b'{"events": [{"name": "Open"}, {"name": "Draw", "groupings": [{"competitions": []}]}]}') == []
    )  # no draw yet
    body = json.dumps({"events": [{"name": "Open", "groupings": [{"competitions": [{}, None]}]}]}).encode()
    with pytest.raises(ScoresError, match="matches present"):
        parse_tennis(body)  # matches came with data but none were readable: the payload changed shape


def test_an_unrecognised_status_does_not_hide_set_scores() -> None:
    odd = match("1", "in", "2026-11-13T10:00Z")
    odd["status"]["type"]["state"] = "suspended"
    (m,) = parse_tennis(tennis_doc(odd))
    assert m["state"] == "pre" and [p["sets"] for p in m["players"]] == [[5, 6, 6], [7, 4, 7]]


def test_parse_tennis_is_capped() -> None:
    got = parse_tennis(tennis_doc(*[match(str(i), "post", f"2026-11-07T10:{i:02d}Z") for i in range(30)]))
    assert len(got) == scores.MAX_PER_SPORT


@pytest.mark.parametrize("body", [b"nope", b"{}", b'{"events": 5}', b'{"events": [5]}'])
def test_parse_tennis_rejects_bad_input(body: bytes) -> None:
    with pytest.raises(ScoresError):
        parse_tennis(body)


CRICKET = b"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0"><channel><title>Live Scores</title>
<item><title>Team A 204/10 &amp;  410/10  v Team B 325/10 &amp;  50/2 *</title>
<link>http://www.example.com/match/1.html?CMP=OTC-RSS </link><guid>http://www.example.com/match/1.html</guid></item>
<item><title>Team C 348/10  v Team D 133/10</title><link>javascript:alert(1)</link></item>
<item><title></title><link>http://www.example.com/match/3.html</link></item>
</channel></rss>"""


def test_parse_cricket_reads_score_lines() -> None:
    a, b = parse_cricket(CRICKET)
    assert a == {
        "id": "http://www.example.com/match/1.html",
        "line": "Team A 204/10 & 410/10 v Team B 325/10 & 50/2 *",
        "live": True,
        "url": "http://www.example.com/match/1.html?CMP=OTC-RSS",
    }
    assert b["line"] == "Team C 348/10 v Team D 133/10" and b["live"] is False and b["url"] is None
    assert b["id"].startswith("cricket-") and "348" not in b["id"]  # no usable guid or link: an id from the team names


def test_parse_cricket_id_stays_the_same_when_the_score_changes() -> None:
    def one(score: str, guid: str = "<guid>http://www.example.com/match/9.html</guid>") -> dict[str, Any]:
        body = f"<rss><channel><item><title>Team A {score} v Team B 3/0</title>{guid}</item></channel></rss>"
        return parse_cricket(body.encode())[0]

    assert one("10/1")["id"] == one("250/4")["id"] == "http://www.example.com/match/9.html"
    link_only = "<link>http://www.example.com/match/9.html</link>"
    assert one("10/1", link_only)["id"] == one("250/4", link_only)["id"] == "http://www.example.com/match/9.html"


def _cricket(*titles: str) -> list[dict[str, Any]]:
    items = "".join(f"<item><title>{escape(t)}</title></item>" for t in titles)
    return parse_cricket(f"<rss><channel>{items}</channel></rss>".encode())


def test_cricket_id_without_guid_or_link_does_not_change_with_the_score_or_the_feed_order() -> None:
    a1 = _cricket("Team A 10/1 v Team B 3/0")[0]["id"]
    a2 = _cricket("Team A 250/4 & 12/0 v Team B 399/10*")[0]["id"]
    assert a1 == a2
    reordered = _cricket("Team C 1/0 v Team D 2/0", "Team E 5/1 v Team F 6/0", "Team A 99/2* v Team B 3/0")
    assert reordered[2]["id"] == a1 and len({m["id"] for m in reordered}) == 3  # other matches get other ids


def test_cricket_ids_stay_distinct_when_the_same_teams_play_twice_or_the_line_has_no_names() -> None:
    twice = _cricket("Team A 1/0 v Team B 2/0", "Team A 150/3 v Team B 90/1")
    assert twice[0]["id"] != twice[1]["id"] and twice[1]["id"].endswith("-2")
    (numbers_only,) = _cricket("12/3 & 45/6*")
    assert numbers_only["id"] == "cricket-pos0"


def test_parse_cricket_is_capped() -> None:
    items = "".join(f"<item><title>Team {i} 1/0 v Other 2/0</title></item>" for i in range(30))
    assert len(parse_cricket(f"<rss><channel>{items}</channel></rss>".encode())) == scores.MAX_PER_SPORT


@pytest.mark.parametrize(
    "body",
    [
        b"not xml",
        b'<!DOCTYPE rss [<!ENTITY x "y">]><rss><channel><item><title>&x;</title></item></channel></rss>',
        "<?xml version='1.0' encoding='UTF-16'?><rss/>".encode("utf-16"),
    ],
)
def test_parse_cricket_refuses_unsafe_or_broken_xml(body: bytes) -> None:
    with pytest.raises(ScoresError):
        parse_cricket(body)


def make_getter(answers: dict[str, bytes | Exception]) -> Any:
    def get(url: str, accept: str) -> bytes:
        for key, value in answers.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise FeedError("fetch failed: 404")

    return get


GOOD = {
    "nfl": nfl_doc(game("1", "post", "2026-11-13T01:15Z")),
    "atp": tennis_doc(match("7", "post", "2026-11-07T10:00Z")),
    "livescores": CRICKET,
}


def test_build_scores_reports_every_sport() -> None:
    doc = build_scores(getter=make_getter(GOOD), now=NOW)
    assert doc["generated"] == "2026-11-13T15:00:00+00:00"
    assert [len(doc[s]["entries"]) for s in ("nfl", "tennis", "cricket")] == [1, 1, 2]
    assert all(doc[s]["ok"] for s in ("nfl", "tennis", "cricket"))


def test_one_failing_sport_does_not_hide_the_others() -> None:
    doc = build_scores(getter=make_getter({**GOOD, "atp": b"garbage"}), now=NOW)
    assert doc["tennis"] == {"ok": False, "entries": []}
    assert doc["nfl"]["ok"] is True and doc["cricket"]["ok"] is True


def test_build_scores_raises_when_nothing_could_be_read() -> None:
    with pytest.raises(ScoresError, match="previous file"):
        build_scores(getter=make_getter({}), now=NOW)


def test_a_mostly_failed_run_keeps_the_previous_file() -> None:
    with pytest.raises(ScoresError, match="only 1 of 3"):
        build_scores(getter=make_getter({"nfl": GOOD["nfl"]}), now=NOW)


def test_start_times_sort_by_the_moment_not_the_text() -> None:
    # same instant spelled three ways, plus a later one and an unparseable one
    got = parse_nfl(
        nfl_doc(
            game("late", "pre", "2026-11-15T10:00:30+00:00"),
            game("a", "pre", "2026-11-15T10:00Z"),
            game("z", "pre", "2026-11-15T05:00:00-05:00"),  # 10:00 UTC
            game("junk", "pre", "soon"),
            game("naive", "pre", "2026-11-15T09:00:00"),  # no zone: UTC
        )
    )
    assert [g["id"] for g in got][:2] == ["junk", "naive"]
    assert [g["id"] for g in got][-1] == "late"


def test_a_stalled_request_times_out_instead_of_hanging(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(scores, "WAIT_SECONDS", 0.05)

    def get(url: str, accept: str) -> bytes:
        if "atp" in url:
            release.wait(5)
            return b""
        return GOOD["livescores"] if "livescores" in url else GOOD["nfl"]

    doc = build_scores(getter=get, now=NOW)
    release.set()
    assert doc["tennis"]["ok"] is False and doc["nfl"]["ok"] is True and doc["cricket"]["ok"] is True


def test_default_getter_uses_the_right_accept_and_a_short_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_fetch(url: str, **kw: Any) -> bytes:
        calls.append((url, kw))
        return CRICKET if "livescores" in url else nfl_doc()

    monkeypatch.setattr(scores, "fetch", fake_fetch)
    build_scores(now=NOW)
    assert len(calls) == 4
    assert sorted(kw["accept"] for _, kw in calls) == sorted([*[scores.JSON_ACCEPT] * 3, scores.XML_ACCEPT])
    assert all(kw["deadline_seconds"] == scores.DEADLINE_SECONDS for _, kw in calls)


def test_parse_nfl_links_a_game_in_play_to_its_live_page() -> None:
    links = [
        {"rel": ["pbp", "desktop"], "href": "https://example.com/pbp/1"},
        {"rel": ["boxscore", "desktop"], "href": "https://example.com/box/1"},
        {"rel": ["live", "desktop", "event"], "href": "https://example.com/live/1"},
    ]

    def url(state: str, extra: list | None = None, drop: int = 0) -> str | None:
        event = game("1", state, "2026-11-13T01:15Z", links=[*links[drop:], *(extra or [])])
        return parse_nfl(nfl_doc(event))[0]["url"]

    assert url("in") == "https://example.com/live/1"
    assert url("in", drop=2) == "https://example.com/live/1"
    assert url("in", extra=[{"rel": ["summary"], "href": "https://example.com/s/1"}]) == "https://example.com/s/1"
    assert url("in", extra=[{"rel": ["live"], "href": "javascript:x"}], drop=2) == "https://example.com/live/1"


def test_parse_nfl_gives_a_game_not_in_play_only_its_summary() -> None:
    links = [{"rel": ["boxscore"], "href": "https://example.com/box/1"}, {"rel": ["live"], "href": "https://example.com/live/1"}]
    for state in ("pre", "post"):
        assert parse_nfl(nfl_doc(game("1", state, "2026-11-13T01:15Z", links=links)))[0]["url"] is None
    assert (
        parse_nfl(
            nfl_doc(game("2", "in", "2026-11-13T01:15Z", links=[{"rel": ["boxscore"], "href": "https://example.com/box/2"}]))
        )[0]["url"]
        == "https://example.com/box/2"
    )


def results(*events: tuple[str, str]) -> bytes:
    listed = [{"id": i, "status": status} for i, status in events]
    return json.dumps({"sports": [{"leagues": [{"events": listed}]}]}).encode()


CHASED = b"""<rss><channel>
<item><title>New Zealand Women 163/5 * v Bangladesh Women 162/10 </title>
<guid>http://www.cricinfo.com/ci/engine/match/1539526.html</guid></item>
<item><title>Team A 200 v Team B 250/3 *</title>
<link>http://www.cricinfo.com/ci/engine/match/2.html?CMP=x</link></item>
</channel></rss>"""


def test_a_cricket_match_espn_calls_over_is_not_live() -> None:
    answers = {**GOOD, "livescores": CHASED, "header": results(("1539526", "post"), ("2", "in"))}
    done, test_match = build_scores(getter=make_getter(answers), now=NOW)["cricket"]["entries"]
    assert done["live"] is False and done["over"] is True and done["line"] == "New Zealand Women 163/5 v Bangladesh Women 162/10"
    assert test_match["live"] is True and test_match["line"].endswith("*")  # ahead on first innings, still being played


@pytest.mark.parametrize("header", [FeedError("down"), b"garbage", b'{"sports": [1]}'])
def test_unreadable_cricket_results_leave_the_feed_as_it_is(header: bytes | Exception) -> None:
    doc = build_scores(getter=make_getter({**GOOD, "livescores": CHASED, "header": header}), now=NOW)
    assert doc["cricket"]["ok"] is True
    assert [m["live"] for m in doc["cricket"]["entries"]] == [True, True]


def week(season_type: int, number: int, *events: dict[str, Any]) -> bytes:
    calendar = [
        {"value": "2", "entries": [{"value": "17"}, {"value": "18"}]},
        {"value": "3", "entries": [{"value": "1"}]},
        {"value": "4"},
    ]
    doc = {
        "season": {"type": season_type},
        "week": {"number": number},
        "leagues": [{"calendar": calendar}],
        "events": list(events),
    }
    return json.dumps(doc).encode()


def nfl_ids(answers: dict[str, bytes | Exception]) -> list[str]:
    doc = build_scores(
        getter=make_getter({**answers, "atp": GOOD["atp"], "livescores": CRICKET}), now=NOW
    )  # the first key in the URL wins
    assert doc["nfl"]["ok"] is True
    return [g["id"] for g in doc["nfl"]["entries"]]


DONE = game("done", "post", "2026-12-22T01:15Z")
NEXT = game("next", "pre", "2027-01-03T18:00Z")


def test_when_every_game_is_final_the_next_week_is_added() -> None:
    unknown = game("tbd", "pre", "2027-01-03T18:00Z", home=competitor("home", "TBD"), away=competitor("away", "TBD"))
    answers = {"week=18": week(2, 18, NEXT, unknown), "nfl": week(2, 17, DONE)}
    assert nfl_ids(answers) == ["next", "done"]


def test_the_week_after_the_regular_season_is_the_first_playoff_week() -> None:
    assert nfl_ids({"seasontype=3&week=1": week(3, 1, NEXT), "nfl": week(2, 18, DONE)}) == ["next", "done"]


def test_no_next_week_is_asked_for_while_games_are_still_to_come() -> None:
    soon = game("soon", "pre", "2026-12-22T01:15Z")
    assert nfl_ids({"week=18": week(2, 18, NEXT), "nfl": week(2, 17, DONE, soon)}) == ["soon", "done"]


@pytest.mark.parametrize("later", [FeedError("down"), b"garbage"])
def test_a_failed_next_week_keeps_the_finals(later: bytes | Exception) -> None:
    assert nfl_ids({"week=18": later, "nfl": week(2, 17, DONE)}) == ["done"]


def test_no_next_week_after_the_last_one_in_the_calendar() -> None:
    assert nfl_ids({"seasontype": week(2, 17, NEXT), "nfl": week(3, 1, DONE)}) == ["done"]


def test_a_finished_match_stays_finished_after_espn_stops_listing_it() -> None:
    answers = {**GOOD, "livescores": CHASED}
    first = build_scores(getter=make_getter({**answers, "header": results(("1539526", "post"))}), now=NOW)
    later = build_scores(getter=make_getter({**answers, "header": results()}), now=NOW, previous=json.loads(json.dumps(first)))
    assert [m["live"] for m in later["cricket"]["entries"]] == [False, True]
    assert later["cricketOver"] == ["1539526"]
    # a run that cannot read the RSS forgets nothing; a match the RSS has dropped is forgotten
    no_rss = build_scores(getter=make_getter({**GOOD, "livescores": FeedError("down")}), now=NOW, previous=later)
    assert no_rss["cricketOver"] == ["1539526"]
    assert build_scores(getter=make_getter(GOOD), now=NOW, previous=later)["cricketOver"] == []


@pytest.mark.parametrize("previous", [None, [], {}, {"cricketOver": "1"}, {"cricketOver": [1]}])
def test_an_unusable_previous_document_is_ignored(previous: Any) -> None:
    assert build_scores(getter=make_getter(GOOD), now=NOW, previous=previous)["cricketOver"] == []


def test_a_full_week_of_results_and_a_full_week_to_come_are_both_kept() -> None:
    done = [game(f"d{n}", "post", "2026-12-20T18:00Z") for n in range(16)]
    coming = [game(f"c{n}", "pre", "2027-01-03T18:00Z") for n in range(16)]
    assert len(nfl_ids({"week=18": week(2, 18, *coming), "nfl": week(2, 17, *done)})) == 32


def test_the_next_week_does_not_wait_for_a_stalled_feed_of_another_sport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scores, "WAIT_SECONDS", 0.3)
    release = threading.Event()
    plain = make_getter({"week=18": week(2, 18, NEXT), "nfl": week(2, 17, DONE), "livescores": CRICKET})

    def get(url: str, accept: str) -> bytes:
        if "atp" in url:
            release.wait(5)
        return plain(url, accept)

    doc = build_scores(getter=get, now=NOW)
    release.set()
    assert [g["id"] for g in doc["nfl"]["entries"]] == ["next", "done"]
