import json
import threading
from datetime import UTC, datetime
from typing import Any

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


def side(name: str, home: bool, score: str = "") -> dict[str, Any]:
    return {"displayName": name, "homeAway": "home" if home else "away", "score": score}


def fixture(
    mid: str,
    status: str = "pre",
    cls: str = "1",
    date: str = "2026-11-13T10:00:00Z",
    scores_: tuple[str, str] = ("", ""),
    teams: tuple[str, str] = ("", ""),
) -> dict[str, Any]:
    home, away = teams[0] or f"Home {mid}", teams[1] or f"Away {mid}"
    return {
        "id": mid,
        "date": date,
        "status": status,
        "link": f"https://example.com/match/{mid}",
        "class": {"internationalClassId": cls},
        "competitors": [side(away, False, scores_[1]), side(home, True, scores_[0])],
    }


def cricket_doc(*events: dict[str, Any]) -> bytes:
    return json.dumps({"sports": [{"leagues": [{"events": list(events)}]}]}).encode()


def _cricket(*events: dict[str, Any]) -> list[dict[str, Any]]:
    return parse_cricket(cricket_doc(*events), NOW)


@pytest.mark.parametrize("cls", ["1", "2", "3", "8", "9", "10"])
def test_every_kind_of_official_international_is_kept(cls: str) -> None:
    assert [m["id"] for m in _cricket(fixture("1", cls=cls))] == ["cricket-1"]


@pytest.mark.parametrize("cls", ["0", "15", ""])
def test_domestic_franchise_and_youth_cricket_is_left_out(cls: str) -> None:
    assert [m["id"] for m in _cricket(fixture("1", cls=cls), fixture("2"))] == ["cricket-2"]


def test_parse_cricket_writes_a_score_line_home_side_first() -> None:
    (m,) = _cricket(fixture("1", "in", scores_=("181/6 (52.6 ov)", ""), teams=("North", "South")))
    assert m == {
        "id": "cricket-1",
        "line": "North 181/6 * v South",
        "live": True,
        "over": False,
        "url": "https://example.com/match/1",
        "state": "live",
        "start": "2026-11-13T10:00:00Z",
    }


@pytest.mark.parametrize(
    ("given", "line"),
    [
        (("157/9", "159/5 (17.3/20 ov, target 158)"), "A 157/9 v B 159/5 *"),
        (("247", "8/0 (4 ov)"), "A 247 v B 8/0 *"),
        (("257 (48 ov)", "12/1 (3/50 ov, target 258)"), "A 257 v B 12/1 *"),
        (("290 & 429/9d (154 ov) (f/o)", "503"), "A 290 & 429/9d * v B 503"),
        (("100", "90"), "A 100 v B 90"),  # nothing says who is batting
    ],
)
def test_the_side_batting_is_starred_while_play_goes_on(given: tuple[str, str], line: str) -> None:
    assert _cricket(fixture("1", "in", scores_=given, teams=("A", "B")))[0]["line"] == line


def test_a_finished_match_is_over_and_has_no_star() -> None:
    (m,) = _cricket(fixture("1", "post", scores_=("157/9", "159/5 (17.3/20 ov)"), teams=("A", "B")))
    assert (m["live"], m["over"], m["line"]) == (False, True, "A 157/9 v B 159/5")


def test_a_match_espn_calls_in_before_its_start_is_upcoming() -> None:
    before, after = _cricket(fixture("1", "in", date="2026-11-13T23:00:00Z"), fixture("2", "in", date="2026-11-13T14:00:00Z"))
    assert (before["live"], before["over"], after["live"]) == (False, False, True)


def test_one_malformed_cricket_match_is_skipped() -> None:
    assert [m["id"] for m in _cricket({**fixture("1"), "competitors": []}, fixture("2"))] == ["cricket-2"]


def test_no_cricket_today_is_not_an_error() -> None:
    assert _cricket() == [] and parse_cricket(b'{"sports": []}', NOW) == []


@pytest.mark.parametrize(
    "body",
    [
        b"garbage",
        b"[]",
        b'{"sports": [1]}',
        cricket_doc({"id": "1"}),
        cricket_doc({**fixture("1"), "competitors": None}),
    ],
)
def test_parse_cricket_refuses_an_unusable_payload(body: bytes) -> None:
    with pytest.raises(ScoresError):
        parse_cricket(body, NOW)


CRICKET = cricket_doc(fixture("1", "in"), fixture("2"))


def make_getter(answers: dict[str, bytes | Exception]) -> Any:
    def get(url: str, accept: str) -> bytes:
        for key, value in answers.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise FeedError("fetch failed: 404")

    return get


GOOD: dict[str, bytes | Exception] = {
    "nfl": nfl_doc(game("1", "post", "2026-11-13T01:15Z")),
    "atp": tennis_doc(match("7", "post", "2026-11-07T10:00Z")),
    "sport=cricket": CRICKET,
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
        return GOOD["sport=cricket"] if "sport=cricket" in url else GOOD["nfl"]

    doc = build_scores(getter=get, now=NOW)
    release.set()
    assert doc["tennis"]["ok"] is False and doc["nfl"]["ok"] is True and doc["cricket"]["ok"] is True


def test_default_getter_uses_the_right_accept_and_a_short_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_fetch(url: str, **kw: Any) -> bytes:
        calls.append((url, kw))
        return CRICKET if "sport=cricket" in url else nfl_doc()

    monkeypatch.setattr(scores, "fetch", fake_fetch)
    build_scores(now=NOW)
    assert len(calls) == 5  # NFL, tennis and three days of cricket
    assert {kw["accept"] for _, kw in calls} == {scores.JSON_ACCEPT}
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


def test_cricket_reads_yesterday_today_and_tomorrow_as_one_ordered_list() -> None:
    test_match = fixture("test", "in", date="2026-11-12T00:00:00Z")
    answers = {
        **GOOD,
        "dates=20261112": cricket_doc(fixture("old", "post", date="2026-11-12T09:00:00Z"), test_match),
        "dates=20261113": cricket_doc(test_match, fixture("tonight", date="2026-11-13T18:00:00Z")),
        "dates=20261114": cricket_doc(fixture("next", date="2026-11-14T09:00:00Z")),
    }
    del answers["sport=cricket"]
    entries = build_scores(getter=make_getter(answers), now=NOW)["cricket"]["entries"]
    assert [m["id"] for m in entries] == [f"cricket-{i}" for i in ("test", "tonight", "next", "old")]
    assert all(set(m) == {"id", "line", "live", "over", "url"} for m in entries)


def test_another_day_that_cannot_be_read_only_leaves_its_matches_out() -> None:
    answers = {"dates=20261112": FeedError("down"), "dates=20261114": b"garbage", **GOOD}
    doc = build_scores(getter=make_getter(answers), now=NOW)
    assert doc["cricket"]["ok"] is True and len(doc["cricket"]["entries"]) == 2


def test_cricket_is_unread_when_today_cannot_be_read() -> None:
    doc = build_scores(getter=make_getter({"dates=20261113": FeedError("down"), **GOOD}), now=NOW)
    assert doc["cricket"] == {"ok": False, "entries": []}


def test_many_internationals_are_all_kept() -> None:
    many = cricket_doc(*(fixture(str(i), cls="10") for i in range(40)))
    doc = build_scores(getter=make_getter({**GOOD, "sport=cricket": many}), now=NOW)
    assert len(doc["cricket"]["entries"]) == 40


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
        getter=make_getter({**answers, "atp": GOOD["atp"], "sport=cricket": CRICKET}), now=NOW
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


def test_a_full_week_of_results_and_a_full_week_to_come_are_both_kept() -> None:
    done = [game(f"d{n}", "post", "2026-12-20T18:00Z") for n in range(16)]
    coming = [game(f"c{n}", "pre", "2027-01-03T18:00Z") for n in range(16)]
    assert len(nfl_ids({"week=18": week(2, 18, *coming), "nfl": week(2, 17, *done)})) == 32


def test_the_next_week_does_not_wait_for_a_stalled_feed_of_another_sport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scores, "WAIT_SECONDS", 0.3)
    release = threading.Event()
    plain = make_getter({"week=18": week(2, 18, NEXT), "nfl": week(2, 17, DONE), "sport=cricket": CRICKET})

    def get(url: str, accept: str) -> bytes:
        if "atp" in url:
            release.wait(5)
        return plain(url, accept)

    doc = build_scores(getter=get, now=NOW)
    release.set()
    assert [g["id"] for g in doc["nfl"]["entries"]] == ["next", "done"]


def test_a_test_at_stumps_is_not_live_and_not_over() -> None:
    day = fixture("1", "in", date="2026-11-12T00:00:00Z", scores_=("247", "88/2 (30 ov)"), teams=("A", "B"))
    stumps, tea = _cricket({**day, "summary": "Stumps"}, {**day, "id": "2", "summary": "Tea"})
    assert (stumps["live"], stumps["over"], stumps["note"], stumps["line"]) == (False, False, "Stumps", "A 247 v B 88/2")
    assert tea["live"] is True and "note" not in tea and tea["line"].endswith("*")
