import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ingest import onscreen
from ingest.onscreen import on_screen

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


def row(i: str, topic: str, hours: float, sub: str | None = None, cluster: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": i, "topic": topic, "published": (NOW - timedelta(hours=hours)).isoformat()}
    if sub:
        out["subtopic"] = sub
    if cluster:
        out["cluster"] = cluster
    return out


def test_widely_covered_leads_come_first_and_other_members_are_left_out() -> None:
    items = [row("new", "us", 1), row("lead", "world", 2, cluster="c1"), row("member", "world", 1.5, cluster="c1")]
    clusters = [{"id": "c1", "topic": "world", "lead": "lead", "sources": 2, "items": ["lead", "member"]}]
    ids = on_screen(items, clusters, NOW)
    assert ids[0] == "lead" and "new" in ids and "member" not in ids


def test_a_widely_covered_story_older_than_a_day_is_not_ahead() -> None:
    items = [row("old", "world", 30, cluster="c1"), row("x", "world", 31, cluster="c1"), row("new", "us", 1)]
    clusters = [{"id": "c1", "topic": "world", "lead": "old", "sources": 2, "items": ["old", "x"]}]
    assert on_screen(items, clusters, NOW)[0] == "new"


def test_a_topic_tab_shows_its_first_page_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 3)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 1)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 1)
    items = [row(f"i{n}", "india", n) for n in range(6)]
    assert sorted(on_screen(items, [], NOW)) == ["i0", "i1", "i2"]


def test_sections_are_shared_out_so_a_busy_one_cannot_crowd_out_a_quiet_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 0)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    busy = [row(f"h{n}", "entertainment", n, "hollywood") for n in range(8)]
    quiet = [row("s0", "entertainment", 20, "south"), row("p0", "us", 30, "politics"), row("u0", "us", 25)]
    ids = on_screen([*busy, *quiet], [], NOW)
    assert ids.index("s0") < ids.index("h1") and ids.index("p0") < ids.index("h1")
    assert "h7" not in ids and len([i for i in ids if i.startswith("h")]) == onscreen.SECTION_ROWS


def test_local_science_and_sub_topic_lists_are_covered_and_each_id_is_listed_once() -> None:
    items = [
        row("loc", "local", 40),
        row("sci", "science", 50, "science"),
        row("gad", "tech", 60, "linux"),
        row("bad", "world", 0),
    ]
    items[2]["published"] = "not a date"
    ids = on_screen(items, [], NOW)
    assert sorted(ids) == ["bad", "gad", "loc", "sci"] and len(ids) == len(set(ids))


def test_a_news_tab_lists_only_its_own_clusters_and_an_unknown_cluster_still_shows() -> None:
    items = [
        row("us-lead", "us", 2, cluster="c1"),
        row("w-member", "world", 3, cluster="c1"),
        row("orphan-old", "india", 9, cluster="gone"),
        row("orphan-new", "india", 8, cluster="gone"),
        row("naive", "tech", 1),
    ]
    items[4]["published"] = "2026-12-11T11:00:00"  # no time zone: read as UTC
    clusters = [{"id": "c1", "topic": "us", "lead": "us-lead", "sources": "two", "items": ["us-lead", "w-member"]}]
    ids = on_screen(items, clusters, NOW)
    assert {"us-lead", "orphan-new", "naive"} <= set(ids) and "orphan-old" not in ids
    assert "w-member" not in ids  # the World tab leaves out a US story; For you shows its lead


def test_a_cluster_whose_lead_is_missing_is_shown_by_its_newest_member() -> None:
    items = [row("a", "sports", 5, "nfl", cluster="c1"), row("b", "sports", 4, "nfl", cluster="c1")]
    clusters = [{"id": "c1", "topic": "sports", "lead": "dropped", "sources": 3, "items": ["a", "b"]}]
    assert on_screen(items, clusters, NOW) == ["b"]
    assert on_screen([], []) == []  # the clock defaults to now


def test_the_politics_chip_gets_pictures_when_the_us_tab_is_full_of_other_stories(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 3)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 0)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    plain = [row(f"u{n}", "us", n) for n in range(1, 4)]  # newer than the politics stories: they fill the US tab's first page
    politics = [row(f"p{n}", "us", 10 + n, "politics") for n in range(3)]
    ids = on_screen([*plain, *politics], [], NOW)
    assert {"p0", "p1", "p2"} <= set(ids)


def test_the_general_view_gets_its_own_first_page_when_politics_stories_are_newer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 2)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 0)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    politics = [row(f"p{n}", "us", n, "politics") for n in range(1, 4)]
    plain = [row(f"u{n}", "us", 10 + n) for n in range(2)]
    ids = on_screen([*politics, *plain], [], NOW)
    assert {"u0", "u1"} <= set(ids)


def test_linux_stories_get_a_page_of_pictures_and_stay_out_of_the_technology_section(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 2)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 1)
    newer = [row("t1", "tech", 1), row("t2", "tech", 2)]  # the Technology section's one row, and a full Technology page
    linux = [row(f"g{n}", "tech", 10 + n, "linux") for n in range(2)]
    ids = on_screen([*newer, *linux], [], NOW)
    assert {"g0", "g1"} <= set(ids)  # the Linux view's first page is covered
    assert ("tech", None, "linux") in onscreen.SECTIONS  # the Technology section leaves Linux out


def test_the_ai_view_gets_its_own_first_page_when_the_tech_chips_is_full_of_newer_stories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 2)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 0)
    plain = [{**row(f"t{n}", "tech", n), "title": "A new chip design"} for n in range(3)]
    ai = [{**row(f"a{n}", "tech", 20 + n), "title": "OpenAI ships a model"} for n in range(3)]
    ids = on_screen([*plain, *ai], [], NOW)
    assert {"t0", "t1", "a0", "a1"} <= set(ids)
    assert "a2" not in ids


def test_the_science_chip_covers_stories_tagged_science_from_other_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 2)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 0)
    newer = [row(f"u{n}", "us", n) for n in range(1, 3)]  # they fill the US chip's first page
    tagged = row("s", "us", 10, "science")
    assert "s" in on_screen([*newer, tagged], [], NOW)


def test_a_headline_about_ai_is_recognised_like_the_app_does() -> None:
    ais = (
        "OpenAI ships a model",
        "How AI is changing search",
        "A.I. chatbots at work",
        "Claude gets memory",
        "GPT-6.3 now sees video",
    )
    for title in ais:
        assert onscreen._is_ai({"title": title}), title
    for title in ("Said it would wait", "Hawaii volcano erupts", "Llama sightings spike", "Mistral winds hit the coast"):
        assert not onscreen._is_ai({"title": title}), title


def test_a_story_is_ai_when_a_headline_in_its_cluster_is_even_if_the_lead_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onscreen, "PAGE", 1)
    monkeypatch.setattr(onscreen, "SUB_ROWS", 0)
    monkeypatch.setattr(onscreen, "SECTION_ROWS", 0)
    lead = {**row("l", "tech", 1, cluster="c1"), "title": "Google unveils a new Pixel feature"}
    member = {**row("m", "tech", 2, cluster="c1"), "title": "Gemini powers the new Pixel feature"}
    plain = {**row("p", "tech", 0.5), "title": "A new chip design"}  # takes the Tech chip's one row
    clusters = [{"id": "c1", "topic": "tech", "lead": "l", "sources": 2, "items": ["l", "m"]}]
    ids = on_screen([lead, member, plain], clusters, NOW)
    assert {"l", "p"} <= set(ids)  # the cluster is on the AI view's page


def test_the_ai_patterns_match_the_apps_copy_in_feed_ts() -> None:
    source = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "feed.ts").read_text()
    cased = re.search(r"const AI_CASED = /(.*)/;", source)
    words = re.search(r"const AI_WORDS = /(.*)/i;", source)
    assert cased and words
    assert onscreen._AI_CASED.pattern == cased.group(1)
    assert onscreen._AI_WORDS.pattern == words.group(1)
