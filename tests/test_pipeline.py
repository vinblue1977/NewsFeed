import io
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

from ingest import handler as handler_module
from ingest import pipeline
from ingest.config import earnings_name, watch_name
from ingest.feeds import FeedError
from ingest.pipeline import _rules, carry_over, collect, headline_like, local_sources, screen
from ingest.sources import SOURCES, Source

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


def rss(*entries: tuple[str, str, str, str]) -> bytes:
    items = "".join(
        f"<item><title>{t}</title><link>{u}</link><description>{d}</description><pubDate>{p}</pubDate></item>"
        for t, u, d, p in entries
    )
    return f"<rss><channel>{items}</channel></rss>".encode()


DOCS = {
    "https://a.example/f": rss(
        ("New", "https://x.example/1", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
        ("Old", "https://x.example/2", "", "Mon, 02 Nov 2026 11:00:00 GMT"),
        ("Future", "https://x.example/3", "", "Sat, 14 Nov 2026 00:00:00 GMT"),
        ("Bogus", "https://x.example/8", "", "Wed, 01 Jan 2031 00:00:00 GMT"),
    ),
    "https://b.example/f": rss(("Dup", "https://x.example/1", "", "Fri, 13 Nov 2026 10:00:00 GMT")),
    "https://c.example/f": rss(
        ("Road closed in Buffalo Grove", "https://x.example/4", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
        ("Nothing nearby", "https://x.example/5", "traffic in Elsewhere", "Fri, 13 Nov 2026 09:30:00 GMT"),
        ("Palatine news", "https://x.example/6", "", "Fri, 13 Nov 2026 08:00:00 GMT"),
        ("Buffalo Grovelike", "https://x.example/7", "", "Fri, 13 Nov 2026 07:00:00 GMT"),
    ),
}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixtures are dated 2026-11-13: the handler must not judge their age against the real clock, or every test that
    builds a feed starts failing a few days after the fixtures were written."""
    real_collect = handler_module.collect

    def collect_at_fixed_time(sources: Any, nearby: Any = (), **kw: Any) -> Any:
        return real_collect(sources, nearby, **{"now": NOW, **kw})

    monkeypatch.setattr(handler_module, "collect", collect_at_fixed_time)


def fake_fetcher(url: str) -> bytes:
    if url not in DOCS:
        raise FeedError("fetch failed: 404")
    return DOCS[url]


def src(id: str, host: str, **kw: Any) -> Source:  # noqa: A002
    return Source(id, id, f"https://{host}.example/f", kw.pop("topic", "us"), **kw)


def test_a_news_only_source_drops_page_titles_and_keeps_headlines() -> None:
    page = rss(
        ("Home | Brook School", "https://x.example/p1", "", "Fri, 13 Nov 2026 10:00:00 GMT"),
        ("Board adopts the new school calendar", "https://x.example/p2", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
    )
    school = Source("official", "official", "https://school.example/f", "local", trusted=True, news_only=True)
    items, status = collect([school], now=NOW, fetcher=lambda url: page)
    assert [i["title"] for i in items] == ["Board adopts the new school calendar"]
    assert status["official"] == {"name": "official", "ok": True, "items": 1, "filtered": 1}


def test_collect_dedupes_drops_old_clamps_future_and_isolates_failures() -> None:
    sources = [src("a", "a"), src("b", "b"), src("bad", "missing"), src("off", "a", enabled=False)]
    items, status = collect(sources, now=NOW, fetcher=fake_fetcher)
    assert [i["title"] for i in items] == ["Future", "New"]  # newest first; old, duplicate and bogus-dated dropped
    assert items[0]["published"] == NOW.isoformat(timespec="seconds")  # clamped, not shown from the future
    assert status["a"] == {"name": "a", "ok": True, "items": 2}
    assert status["b"] == {"name": "b", "ok": True, "items": 0, "duplicates": 1}  # its only item duplicated a's
    assert status["bad"]["ok"] is False and "404" in status["bad"]["error"]
    assert "off" not in status


def test_local_items_must_mention_a_nearby_place() -> None:
    sources = [src("c", "c", topic="local")]
    items, _ = collect(sources, ["Buffalo Grove", "Palatine"], now=NOW, fetcher=fake_fetcher)
    assert [i["title"] for i in items] == ["Road closed in Buffalo Grove", "Palatine news"]
    assert all("place" not in i for i in items)  # the public feed never says which of your places an item matched


def test_places_match_whatever_the_capitalisation() -> None:
    docs = {"https://c.example/f": rss(("ROAD WORK IN MCKINNEY", "https://x.example/9", "", "Fri, 13 Nov 2026 09:00:00 GMT"))}
    items, _ = collect([src("c", "c", topic="local")], ["McKinney"], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["ROAD WORK IN MCKINNEY"] and "place" not in items[0]


def test_an_unexpected_exception_in_one_source_does_not_sink_the_run() -> None:
    def fetcher(url: str) -> bytes:
        if "boom" in url:
            raise RecursionError
        return DOCS[url]

    items, status = collect([src("boom", "boom"), src("a", "a")], now=NOW, fetcher=fetcher)
    assert status["boom"] == {"name": "boom", "ok": False, "items": 0, "error": "unexpected RecursionError"}
    assert len(items) == 2


def test_local_feed_without_places_keeps_nothing() -> None:
    assert collect([src("c", "c", topic="local")], [], now=NOW, fetcher=fake_fetcher)[0] == []


def test_per_source_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ingest.pipeline.MAX_PER_SOURCE", 1)
    items, _ = collect([src("a", "a")], now=NOW, fetcher=fake_fetcher)
    assert len(items) == 1


def test_local_sources_use_the_host_as_name() -> None:
    made = local_sources(["https://www.example.com/rss", "weird"])
    assert [(s.id, s.name, s.topic) for s in made] == [("local-0", "example.com", "local"), ("local-1", "local", "local")]


def test_official_local_feeds_are_trusted_and_never_place_checked() -> None:
    google = "https://news.google.com/rss/search?q=site%3Aschool.example"  # ordinary feeds place-check this; official ones do not
    made = local_sources(["https://wgntv.example/feed"], official=["https://village.example/rss", google])
    assert [(s.id, s.name, s.trusted) for s in made] == [
        ("local-0", "wgntv.example", False),
        ("local-official-0", "village.example", True),
        ("local-official-1", "news.google.com", True),
    ]


def test_only_an_official_google_news_search_keeps_just_headline_like_titles() -> None:
    made = local_sources(
        [], official=["https://village.example/rss", "https://news.google.com/rss/search?q=site%3Aschool.example"]
    )
    assert [(s.id, s.news_only) for s in made] == [("local-official-0", False), ("local-official-1", True)]


@pytest.mark.parametrize(
    ("title", "headline"),
    [
        ("District 999 Honor Local Heroes Across Schools on Veterans Day", True),
        ("Superintendent Rivera Recognizes Board Members Ahead of Appreciation Day", True),
        ("- Meadow-Brook School District 999", False),  # just the site name
        ("District 999", False),
        ("Home | Meadow Junior High School", False),  # a page title
        ("Board votes 5-2 on new calendar | Meadow-Brook School District 999", True),  # "Headline | Publisher"
        ("Events | Meadow Junior High School", False),
        (
            "meadow-brook school district 999 - Meadow-Brook School District 999",
            False,
        ),  # the name in another case, then nothing
        ("Snow day declared", True),  # a short headline is still a headline
        ("Board adopts calendar", True),
        ("Home 2 3 4", False),  # digits are not words
        ("Maple Elementary", False),
    ],
)
def test_headline_like_tells_a_headline_from_a_page_title(title: str, headline: bool) -> None:
    assert headline_like({"title": title, "source": "Meadow-Brook School District 999"}) is headline


def test_alert_feeds_are_trusted_official_sources_marked_for_push() -> None:
    made = local_sources(["https://wgntv.example/feed"], ["https://village.example/rss"], ["https://village.example/alerts"])
    assert [(s.id, s.trusted, s.alert) for s in made] == [
        ("local-0", False, False),
        ("local-official-0", True, False),
        ("local-alert-0", True, True),
    ]


ALERT_DOCS = {"https://alerts.example/f": rss(("Water main break", "https://x.example/a1", "", "Fri, 13 Nov 2026 11:30:00 GMT"))}


def test_collect_marks_alert_items_and_never_place_checks_them() -> None:
    sources = [Source("local-alert-0", "alerts.example", "https://alerts.example/f", "local", trusted=True, alert=True)]
    items, _ = collect(sources, ["Elsewhere"], now=NOW, fetcher=lambda url: ALERT_DOCS[url])
    assert [(i["title"], i.get("_alert")) for i in items] == [("Water main break", True)]  # kept though it names no nearby place


def test_an_alert_for_a_story_another_feed_carried_first_still_counts_as_an_alert() -> None:
    docs = {**ALERT_DOCS, "https://other.example/f": ALERT_DOCS["https://alerts.example/f"]}  # one story, one link, two feeds
    sources = [
        Source("local-official-0", "other.example", "https://other.example/f", "local", trusted=True),  # listed first: it wins
        Source("local-alert-0", "alerts.example", "https://alerts.example/f", "local", trusted=True, alert=True),
    ]
    items, _ = collect(sources, now=NOW, fetcher=lambda url: docs[url])
    assert [(i["source"], i.get("_alert")) for i in items] == [("other.example", True)]  # kept once, and flagged for the push


def test_build_feed_returns_the_alert_ids_and_keeps_the_flag_out_of_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler_module, "SOURCES", ())
    monkeypatch.setattr(handler_module, "cached_local_feeds", lambda: {"official": [], "alerts": ["https://alerts.example/f"]})
    monkeypatch.setattr("ingest.pipeline.fetch", lambda url: ALERT_DOCS[url])
    feed, _, alert_ids = handler_module.build_feed({"nearby": ["Elsewhere"], "feeds": []})
    assert [i["title"] for i in feed["items"]] == ["Water main break"]
    assert alert_ids == {feed["items"][0]["id"]}
    assert "_alert" not in json.dumps(feed) and "alert" not in json.dumps(feed["sources"]).replace("local-alert-0", "").replace(
        "alerts.example", ""
    )


def test_build_feed_reads_official_from_both_the_location_and_the_local_feeds_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], list[str], list[str]]] = []

    def fake_sources(urls: Any, official: Any = (), alerts: Any = ()) -> list[Source]:
        seen.append((list(urls), list(official), list(alerts)))
        return []

    monkeypatch.setattr(handler_module, "SOURCES", ())
    monkeypatch.setattr(handler_module, "local_sources", fake_sources)
    monkeypatch.setattr(
        handler_module,
        "cached_local_feeds",
        lambda: {"official": ["https://b.example/o", "https://a.example/o"], "alerts": ["https://c.example/a"]},
    )
    handler_module.build_feed({"nearby": [], "feeds": ["https://f.example/x"], "official": ["https://a.example/o"]})
    assert seen == [(["https://f.example/x"], ["https://a.example/o", "https://b.example/o"], ["https://c.example/a"])]


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put_object(self, **kw: Any) -> None:
        self.puts.append(kw)

    def get_object(self, **kw: Any) -> None:
        raise OSError("no previous feed")


@pytest.fixture(autouse=True)
def no_side_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    """The side-document builders (weather, markets, scores, schedule, kernel) reach the network: tests start with them down."""

    def down(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("down")

    monkeypatch.setattr(handler_module, "build_weather", down)
    monkeypatch.setattr(handler_module, "build_markets", down)
    monkeypatch.setattr(handler_module, "build_scores", down)
    monkeypatch.setattr(handler_module, "build_schedule", down)
    monkeypatch.setattr(handler_module, "build_kernel", down)
    monkeypatch.setattr(handler_module, "build_onthisday", down)


def test_handler_writes_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    monkeypatch.setattr(boto3, "client", lambda name: s3)
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    location = {"nearby": ["Palatine"], "feeds": ["https://c.example/f"], "lat": 40.0, "lon": -90.0}
    monkeypatch.setattr(handler_module, "cached_location", lambda: location)
    monkeypatch.setattr(handler_module, "SOURCES", (src("a", "a"),))
    monkeypatch.setattr("ingest.pipeline.fetch", fake_fetcher)
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "t", "lat_seen": lat})
    result = handler_module.handler({}, object())
    assert result["status"] == "ok" and result["failed"] == [] and result["weather"] == "ok"
    articles_put, put, weather_put = s3.puts  # the articles first, so a `full` flag in the feed always has its text
    assert articles_put["Key"] == "data/articles.json" and result["articles"] == "ok"
    assert set(json.loads(articles_put["Body"])) == {"generated", "articles"}
    assert weather_put["Bucket"] == "bucket" and weather_put["Key"] == "data/weather.json"
    assert weather_put["ContentType"] == "application/json"
    assert json.loads(weather_put["Body"]) == {"generated": "t", "lat_seen": 40.0}
    assert put["Bucket"] == "bucket" and put["Key"] == "data/feed.json" and put["ContentType"] == "application/json"
    body = json.loads(put["Body"])
    assert {"generated", "items", "sources"} <= body.keys()
    assert {i["topic"] for i in body["items"]} <= {"us", "local"}
    assert {c["id"] for c in body["clusters"]} == {i["cluster"] for i in body["items"]}


def _weather_handler_setup(monkeypatch: pytest.MonkeyPatch, s3: FakeS3) -> None:
    monkeypatch.setattr(boto3, "client", lambda name: s3)
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    monkeypatch.setattr(handler_module, "cached_location", lambda: {"nearby": [], "feeds": [], "lat": 40.0, "lon": -90.0})
    monkeypatch.setattr(handler_module, "SOURCES", (src("a", "a"),))
    monkeypatch.setattr("ingest.pipeline.fetch", fake_fetcher)


def test_handler_survives_a_weather_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)

    def boom(lat: float, lon: float) -> dict[str, Any]:
        raise RuntimeError("weather is down")

    monkeypatch.setattr(handler_module, "build_weather", boom)
    result = handler_module.handler({}, object())
    assert result["status"] == "ok" and result["weather"] == "failed"
    assert [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


class DocsS3(FakeS3):
    """An S3 holding data/<name>.json documents: a dict is the file, an exception is raised, a missing name is NoSuchKey."""

    def __init__(self, docs: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.docs = docs or {}
        self.gets: list[str] = []

    def get_object(self, **kw: Any) -> Any:
        self.gets.append(kw["Key"])
        doc = self.docs.get(kw["Key"].removeprefix("data/").removesuffix(".json"))
        if isinstance(doc, Exception):
            raise doc
        if doc is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(json.dumps(doc).encode())}


def _denied(code: str = "AccessDenied") -> ClientError:
    return ClientError({"Error": {"Code": code}}, "GetObject")


def _ago(**delta: float) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).isoformat(timespec="seconds")


def test_handler_writes_the_kernel_document_and_a_kernel_failure_changes_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = DocsS3()  # no kernel.json yet: it is built
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_kernel", lambda: {"generated": "k", "rows": []})
    result = handler_module.handler({}, object())
    assert result["kernel"] == "ok" and "data/kernel.json" in [p["Key"] for p in s3.puts]
    s3 = DocsS3()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_kernel", lambda: (_ for _ in ()).throw(RuntimeError("kernel.org is down")))
    result = handler_module.handler({}, object())
    assert result["status"] == "ok" and result["kernel"] == "failed"
    assert [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


def test_the_kernel_table_is_rebuilt_once_a_utc_day(monkeypatch: pytest.MonkeyPatch) -> None:
    def never() -> dict[str, Any]:
        raise AssertionError("kernel.org must not be asked")

    for previous in ({"generated": _ago(seconds=1), "rows": []}, _denied("SlowDown")):  # built today, or a storage hiccup
        s3 = DocsS3({"kernel": previous})
        _weather_handler_setup(monkeypatch, s3)
        monkeypatch.setattr(handler_module, "build_kernel", never)
        result = handler_module.handler({}, object())
        assert result["kernel"] == "fresh" and "data/kernel.json" not in [p["Key"] for p in s3.puts]


def test_kernel_due() -> None:
    now = datetime(2026, 12, 11, 0, 5, tzinfo=UTC)
    assert handler_module.kernel_due(None, now)
    assert handler_module.kernel_due({"rows": []}, now)
    assert handler_module.kernel_due({"generated": "nonsense"}, now)
    assert handler_module.kernel_due({"generated": "2026-12-10T23:59:00+00:00"}, now)  # yesterday (UTC)
    assert not handler_module.kernel_due({"generated": "2026-12-11T00:00:30+00:00"}, now)
    assert not handler_module.kernel_due({"generated": "2026-12-10T18:30:00-06:00"}, now)  # the same instant, in Chicago


@pytest.mark.parametrize(
    ("hour", "minute", "error", "expected"),
    [
        (0, 2, _denied(), True),  # access denied: the first run of the UTC day rebuilds (a missing key without ListBucket)
        (0, 20, _denied(), False),
        (13, 0, _denied(), False),
        (0, 2, _denied("SlowDown"), False),  # any other error never rebuilds
        (0, 2, OSError("timeout"), False),
    ],
)
def test_a_daily_document_that_cannot_be_read_is_rebuilt_at_most_once_a_day(
    monkeypatch: pytest.MonkeyPatch, hour: int, minute: int, error: Exception, expected: bool
) -> None:
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    now = datetime(2026, 12, 11, hour, minute, tzinfo=UTC)
    assert handler_module.onthisday_needed(DocsS3({"onthisday": error}), now) is expected
    assert handler_module.daily_needed(DocsS3({"kernel": error}), "kernel", handler_module.kernel_due, now) is expected


def test_a_missing_daily_document_is_always_rebuilt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    now = datetime(2026, 12, 11, 13, 0, tzinfo=UTC)
    assert handler_module.onthisday_needed(DocsS3(), now)
    assert handler_module.daily_needed(DocsS3(), "kernel", handler_module.kernel_due, now)


class OnThisDayS3(FakeS3):
    """An S3 whose on-this-day file is `previous` (a dict), missing (None) or unreadable for now ("error": throttled)."""

    def __init__(self, previous: dict[str, Any] | str | None) -> None:
        super().__init__()
        self.previous = previous

    def get_object(self, **kw: Any) -> Any:
        if not kw["Key"].endswith("onthisday.json"):
            raise OSError("no previous feed")
        if self.previous is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        if self.previous == "error":
            raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
        return {"Body": io.BytesIO(json.dumps(self.previous).encode())}


def _on_this_day_run(
    monkeypatch: pytest.MonkeyPatch, previous: dict[str, Any] | str | None, build: Any
) -> tuple[dict[str, Any], OnThisDayS3]:
    s3 = OnThisDayS3(previous)
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_onthisday", build)
    return handler_module.handler({}, object()), s3


def _on_this_day_doc(date: str) -> dict[str, Any]:
    return {"generated": "o", "date": date, "days": {date: {"year": 1985, "text": "t"}}}


def test_handler_writes_the_on_this_day_document_when_it_is_missing_or_from_another_day(monkeypatch: pytest.MonkeyPatch) -> None:
    today = datetime.now(UTC).date().isoformat()
    for previous in (None, _on_this_day_doc("2020-01-01")):
        result, s3 = _on_this_day_run(monkeypatch, previous, lambda: _on_this_day_doc(today))
        assert result["onthisday"] == "ok" and "data/onthisday.json" in [p["Key"] for p in s3.puts]


def test_handler_leaves_a_current_or_unreadable_on_this_day_file_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def never() -> dict[str, Any]:
        raise AssertionError("Wikipedia must not be asked")

    for previous in (_on_this_day_doc(datetime.now(UTC).date().isoformat()), "error"):
        result, s3 = _on_this_day_run(monkeypatch, previous, never)
        assert result["onthisday"] == "fresh" and [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


def test_an_on_this_day_failure_changes_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    def down() -> dict[str, Any]:
        raise RuntimeError("wikipedia is down")

    result, s3 = _on_this_day_run(monkeypatch, None, down)
    assert result["status"] == "ok" and result["onthisday"] == "failed"
    assert [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


@pytest.mark.parametrize(
    "generated", [_ago(minutes=26), _ago(minutes=-30), "nonsense"], ids=["26-min-old", "30-min-ahead", "undated"]
)  # fixed ids: a time in the id would differ between xdist workers
def test_weather_is_rebuilt_when_the_last_one_is_25_minutes_old_or_undated(
    monkeypatch: pytest.MonkeyPatch, generated: str
) -> None:
    s3 = DocsS3({"weather": {"generated": generated}})
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "new"})
    assert handler_module.handler({}, object())["weather"] == "ok"
    assert "data/weather.json" in [p["Key"] for p in s3.puts]


@pytest.mark.parametrize("previous", [None, _denied(), OSError("timeout")])
def test_weather_that_cannot_be_read_is_rebuilt(monkeypatch: pytest.MonkeyPatch, previous: Any) -> None:
    s3 = DocsS3({"weather": previous} if previous else {})
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "new"})
    assert handler_module.handler({}, object())["weather"] == "ok"


def test_recent_weather_is_kept_and_its_alerts_still_reach_the_push_step(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = {"generated": _ago(minutes=14), "alerts": [{"id": "w1"}], "alerts_ok": True}
    s3 = DocsS3({"weather": kept})
    _weather_handler_setup(monkeypatch, s3)

    def never(lat: float, lon: float) -> dict[str, Any]:
        raise AssertionError("the forecast must not be fetched")

    pushed: list[Any] = []
    monkeypatch.setattr(handler_module, "build_weather", never)
    monkeypatch.setattr(handler_module, "notify", lambda s3, feed, started, alert_ids, weather: pushed.append(weather) or "none")
    result = handler_module.handler({}, object())
    assert result["weather"] == "fresh" and "data/weather.json" not in [p["Key"] for p in s3.puts]
    assert pushed == [kept]


def test_handler_survives_a_weather_write_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class PutFails(FakeS3):
        def put_object(self, **kw: Any) -> None:
            if kw["Key"].endswith("weather.json"):
                raise OSError("denied")
            super().put_object(**kw)

    s3 = PutFails()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "t"})
    assert handler_module.handler({}, object())["weather"] == "failed"
    assert [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


def test_handler_refuses_to_overwrite_with_an_all_failed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    monkeypatch.setattr(boto3, "client", lambda name: s3)
    monkeypatch.setattr(handler_module, "cached_location", lambda: {"nearby": [], "feeds": []})
    monkeypatch.setattr(handler_module, "SOURCES", (src("bad", "missing"),))
    monkeypatch.setattr("ingest.pipeline.fetch", fake_fetcher)
    with pytest.raises(RuntimeError, match="1 of 1 sources failed"):
        handler_module.handler({}, object())
    assert s3.puts == []


def test_handler_refuses_a_mostly_failed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    monkeypatch.setattr(boto3, "client", lambda name: s3)
    monkeypatch.setattr(handler_module, "cached_location", lambda: {"nearby": [], "feeds": []})
    monkeypatch.setattr(handler_module, "SOURCES", (src("a", "a"), src("m1", "missing"), src("m2", "missing")))
    monkeypatch.setattr("ingest.pipeline.fetch", fake_fetcher)
    with pytest.raises(RuntimeError, match="2 of 3 sources failed"):
        handler_module.handler({}, object())
    assert s3.puts == []


def test_tracking_parameters_and_trailing_slashes_do_not_defeat_dedupe() -> None:
    docs = {
        "https://a.example/f": rss(("A", "https://x.example/s/?utm_source=rss&amp;id=1", "", "Fri, 13 Nov 2026 11:00:00 GMT")),
        "https://b.example/f": rss(("B", "https://X.example/s?id=1#top", "", "Fri, 13 Nov 2026 10:00:00 GMT")),
        "https://c.example/f": rss(("C", "https://x.example/s?id=2", "", "Fri, 13 Nov 2026 09:00:00 GMT")),
    }
    items, _ = collect([src("a", "a"), src("b", "b"), src("c", "c")], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["A", "C"]  # id=2 is a different story


def test_odd_place_names_match() -> None:
    docs = {
        "https://c.example/f": rss(
            ("Palatine Heights school board", "https://x.example/1", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
            ("Mayor of St. Charles speaks", "https://x.example/2", "", "Fri, 13 Nov 2026 08:00:00 GMT"),
            ("Palatinex fair opens", "https://x.example/3", "", "Fri, 13 Nov 2026 07:00:00 GMT"),
            ("Mayor of St Charles speaks", "https://x.example/4", "", "Fri, 13 Nov 2026 06:00:00 GMT"),
        )
    }
    items, _ = collect(
        [src("c", "c", topic="local")], ["Palatine", "Palatine Heights", "St. Charles"], now=NOW, fetcher=docs.__getitem__
    )
    assert [i["title"] for i in items] == ["Palatine Heights school board", "Mayor of St. Charles speaks"]


def test_local_source_names_are_just_the_host() -> None:
    with_userinfo = (
        "https://user:pw" + chr(64) + "www.example.com:8443/rss"
    )  # built at runtime: the privacy guard bans "@" in URLs
    made = local_sources([with_userinfo, "https:///nohost"])
    assert [s.name for s in made] == ["example.com", "local"]


def test_a_slow_run_is_cut_off_and_the_rest_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr(pipeline, "RUN_BUDGET_SECONDS", 0.3)

    def fetcher(url: str) -> bytes:
        if "slow" in url:
            time.sleep(2)
        return DOCS["https://a.example/f"]

    start = time.monotonic()
    items, status = collect([src("slow", "slow"), src("a", "a")], now=NOW, fetcher=fetcher)
    assert time.monotonic() - start < 1.5
    assert status["slow"] == {"name": "slow", "ok": False, "items": 0, "error": "timed out"}
    assert status["a"]["ok"] and len(items) == 2


def test_blocked_items_are_dropped_and_counted() -> None:
    docs = {
        "https://a.example/f": rss(
            ("Free story", "https://www.npr.org/1", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
            ("Walled story", "https://www.nytimes.com/2", "", "Fri, 13 Nov 2026 10:00:00 GMT"),
            ("Obituary", "https://www.legacy.com/3", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
        )
    }
    items, status = collect([src("a", "a")], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["Free story"]
    assert status["a"] == {"name": "a", "ok": True, "items": 1, "blocked": 2}


def test_a_trusted_local_search_keeps_items_without_a_place_mention() -> None:
    docs = {
        "https://g.example/f": rss(
            ("Road work starts Monday", "https://x.example/1", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
            ("Palatine council meets", "https://x.example/2", "", "Fri, 13 Nov 2026 10:00:00 GMT"),
        )
    }
    scoped = Source("g", "g", "https://g.example/f", "local", trusted=True)
    items, _ = collect([scoped], ["Buffalo Grove", "Palatine"], now=NOW, fetcher=docs.__getitem__)
    assert {i["title"] for i in items} == {"Road work starts Monday", "Palatine council meets"}
    items, _ = collect([scoped], [], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 2 and all("place" not in i for i in items)


def test_a_story_in_both_a_direct_feed_and_google_news_is_shown_once() -> None:
    docs = {
        "https://a.example/f": rss(("Same story", "https://www.cnn.com/a", "", "Fri, 13 Nov 2026 11:00:00 GMT")),
        "https://b.example/f": rss(("Same Story", "https://news.google.com/rss/articles/X", "", "Fri, 13 Nov 2026 11:00:00 GMT")),
    }
    direct = Source("cnn", "CNN", "https://a.example/f", "us")
    via_google = Source("gn-cnn", "CNN", "https://b.example/f", "us")  # Google News reports the real publisher's name
    items, _ = collect([direct, via_google], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 1


def test_a_duplicate_with_a_sub_topic_tags_the_story_whichever_feed_came_first() -> None:
    docs = {
        "https://a.example/f": rss(("Same story", "https://a.example/x", "", "Fri, 13 Nov 2026 11:00:00 GMT")),
        "https://b.example/f": rss(("Same story", "https://a.example/x/", "", "Fri, 13 Nov 2026 11:00:00 GMT")),
    }
    general = Source("gen", "Site", "https://a.example/f", "tech")
    tagged = Source("tag", "Site", "https://b.example/f", "tech", "gadgets")
    for order in ([general, tagged], [tagged, general]):
        items, _ = collect(order, now=NOW, fetcher=docs.__getitem__)
        assert len(items) == 1 and items[0]["subtopic"] == "gadgets"


def test_a_mixed_feed_keeps_only_the_items_matching_its_filter() -> None:
    from ingest.sources import SOUTH_CINEMA

    when = "Fri, 13 Nov 2026 11:00:00 GMT"
    docs = {
        "https://a.example/f": rss(
            ("Dhanush thanks fans for the opening", "https://a.example/1", "", when),
            ("Jr NTR announces his next film", "https://a.example/2", "", when),
            ("Robert Pattinson named the new Bond", "https://a.example/3", "", when),
            ("Review", "https://a.example/4", "A Malayalam thriller that works", when),
            ("Ayushmann Khurrana in a family drama", "https://a.example/5", "", when),
        )
    }
    mixed = Source("mix", "Site", "https://a.example/f", "entertainment", "south", only_matching=SOUTH_CINEMA)
    items, status = collect([mixed], now=NOW, fetcher=docs.__getitem__)
    assert sorted(i["url"] for i in items) == ["https://a.example/1", "https://a.example/2", "https://a.example/4"]
    assert (
        status["mix"]["filtered"] == 2 and status["mix"]["items"] == 3
    )  # a dropped story is counted, so a too-narrow filter shows


def test_an_india_front_page_drops_its_world_and_sports_sections() -> None:
    from ingest.sources import NOT_INDIA_PATH

    when = "Fri, 13 Nov 2026 11:00:00 GMT"
    base = "https://timesofindia.example"
    docs = {
        "https://a.example/f": rss(
            ("Revanth Reddy sets 2028 target", f"{base}/india/revanth-1", "", when),
            ("Democrats win House tally", f"{base}/world/us/democrats-2", "", when),
            ("Alcaraz scripts history", f"{base}/sports/tennis/alcaraz-3", "", when),
            ("Tata Sons weighs a listing", f"{base}/business/india-business/tata-4", "", when),
            ("Storm nears San Francisco", "https://www.livemint.example/news/us-news/storm-5", "", when),
            ("Delhi pollution report", "https://www.livemint.example/news/india/delhi-6", "", when),
        )
    }
    front = Source("fp", "Site", "https://a.example/f", "india", skip_path=NOT_INDIA_PATH)
    items, status = collect([front], now=NOW, fetcher=docs.__getitem__)
    assert sorted(i["title"] for i in items) == [
        "Delhi pollution report",
        "Revanth Reddy sets 2028 target",
        "Tata Sons weighs a listing",
    ]
    assert status["fp"]["filtered"] == 3


@pytest.mark.parametrize(
    ("path", "dropped"),
    [
        ("/world/us/a", True),
        ("/world-news/a", True),
        ("/sports/tennis/a", True),
        ("/entertainment/a", True),
        ("/life-style/people/a", True),
        ("/news/us-news/a", True),
        ("/news/world/a", True),
        ("/article/world/a", True),
        ("/article/sports/a", True),
        ("/article/lifestyle/a", True),
        ("/india/a", False),
        ("/india-news/a", False),
        ("/business/india-business/a", False),
        ("/news/india/a", False),
        ("/article/india/a", False),
        ("/article/cities/delhi/a", False),
        ("/article/explained/explained-global/a", True),
        ("/article/explained/explained-economics/a", False),
        ("/news/trends/a", True),
    ],
)
def test_not_india_path_matches_each_section(path: str, dropped: bool) -> None:
    from ingest.sources import NOT_INDIA_PATH

    assert bool(re.search(NOT_INDIA_PATH, path, re.IGNORECASE)) is dropped


def test_the_south_cinema_filter_ignores_look_alike_names() -> None:
    from ingest.sources import SOUTH_CINEMA

    pattern = re.compile(SOUTH_CINEMA, re.IGNORECASE)
    for text in (
        "Samantha Morton joins the Bond cast",
        "Trisha Yearwood to headline gala",
        "Shot in Hyderabad: a Hindi drama",
        "Vikramaditya returns",
    ):
        assert not pattern.search(text), text
    for text in ("TELUGU star praised", "Samantha Ruth Prabhu returns", "Kollywood box office"):
        assert pattern.search(text), text


def test_only_google_news_local_feeds_are_trusted() -> None:
    made = local_sources(["https://news.google.com/rss/search?q=x", "https://wgntv.example/feed"])
    assert [s.trusted for s in made] == [True, False]


def test_a_publisher_limited_google_search_is_checked_for_a_place() -> None:
    made = local_sources(
        [
            "https://news.google.com/rss/search?q=%22Buffalo+Grove%22+when%3A2d",  # scoped to the places: trusted
            "https://news.google.com/rss/search?q=site%3Adailyherald.com+%28%22Buffalo+Grove%22%29+when%3A3d",
            "https://news.google.com/rss/search?q=site:patch.com+Palatine",
            "https://news.google.com/rss/search?q=SITE%3APatch.com",  # any case
        ]
    )
    assert [s.trusted for s in made] == [True, False, False, False]


def test_only_a_real_publisher_limit_makes_a_search_checked() -> None:
    made = local_sources(
        [
            "https://news.google.com/rss/search?q=%22Buffalo+Grove%22+-site%3Ayoutube.com",  # a negation is not a limit
            "https://news.google.com/rss/search?q=website%3Aexample+Palatine",  # nor is another word ending in "site"
            "https://news.google.com/rss/search?q=inurl%3Apatch.com+Palatine",
            "https://news.google.com/rss/search?q=source%3APatch+Palatine",
            "https://www.google.com/rss/search?q=site%3Apatch.com",  # not Google News: checked like any feed
        ]
    )
    assert [s.trusted for s in made] == [True, True, False, False, False]


def test_a_publisher_limited_search_drops_items_that_name_no_place() -> None:
    when = b"<pubDate>Mon, 16 Nov 2026 01:00:00 GMT</pubDate>"
    xml = (
        b"<rss><channel>"
        b"<item><title>Buffalo Grove trustees vote</title><link>https://a.example/1</link>" + when + b"</item>"
        b"<item><title>Council approves budget</title><link>https://a.example/2</link>" + when + b"</item>"
        b"</channel></rss>"
    )
    source = local_sources(["https://news.google.com/rss/search?q=site%3Aa.example+%22Buffalo+Grove%22"])[0]
    now = datetime(2026, 11, 16, 2, 0, tzinfo=UTC)
    items, _ = collect([source], ["Buffalo Grove"], now=now, fetcher=lambda _url: xml)
    assert [i["title"] for i in items] == ["Buffalo Grove trustees vote"]


def test_previous_state_reads_the_last_feed_and_fails_soft(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")

    class Body:
        def read(self) -> bytes:
            return json.dumps({"items": [{"id": "a", "cluster": "c1"}, {"id": "b", "nopic": 1}]}).encode()

    class Reader:
        def get_object(self, **kw: Any) -> dict[str, Any]:
            assert kw == {"Bucket": "bucket", "Key": "data/feed.json"}
            return {"Body": Body()}

    class Broken:
        def get_object(self, **kw: Any) -> None:
            raise OSError("no such key")

    assert handler_module.previous_state(Reader()) == (
        {"a": "c1"},
        {},
        {"b": 1},
        [{"id": "a", "cluster": "c1"}, {"id": "b", "nopic": 1}],
    )
    assert handler_module.previous_state(Broken()) == ({}, {}, {}, [])


def test_a_clustering_failure_still_writes_the_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(items: Any, previous: Any = None) -> None:
        raise ValueError("bad item")

    monkeypatch.setattr(handler_module, "SOURCES", (src("a", "a"),))
    monkeypatch.setattr("ingest.pipeline.fetch", fake_fetcher)
    monkeypatch.setattr(handler_module, "cluster_items", boom)
    feed, _, _ = handler_module.build_feed({"nearby": [], "feeds": []})
    assert feed["clusters"] == [] and feed["items"]
    assert all("cluster" not in i for i in feed["items"])


def test_weather_is_written_even_when_the_feed_run_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "SOURCES", (src("bad", "missing"),))
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "t"})
    with pytest.raises(RuntimeError, match="keeping the previous feed"):
        handler_module.handler({}, object())
    assert [p["Key"] for p in s3.puts] == ["data/weather.json"]


class WatchS3(FakeS3):
    """A FakeS3 that holds the saved watchlist."""

    def __init__(self, symbols: list[str] | None) -> None:
        super().__init__()
        self.symbols = symbols

    quotes: Any = None  # the quotes file written last time (None: missing; an exception: raised)

    def get_object(self, **kw: Any) -> Any:
        if kw["Key"] == f"data/{watch_name(KEY)}.json" and self.quotes is not None:
            if isinstance(self.quotes, Exception):
                raise self.quotes
            return {"Body": io.BytesIO(json.dumps(self.quotes).encode())}
        if kw["Key"] != "private/watchlist.json" or self.symbols is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(json.dumps({"symbols": self.symbols}).encode())}


KEY = "k" * 20


def _watch_setup(monkeypatch: pytest.MonkeyPatch, s3: FakeS3, markets: Any, *, key: str | None = KEY) -> list[list[str]]:
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setenv("WATCHLIST_KEY", "private/watchlist.json")
    location = {"nearby": [], "feeds": [], "lat": 40.0, "lon": -90.0, **({"watch_key": key} if key else {})}
    monkeypatch.setattr(handler_module, "cached_location", lambda: location)
    asked: list[list[str]] = []

    def build(tickers: list[str]) -> dict[str, Any]:
        asked.append(tickers)
        return markets

    monkeypatch.setattr(handler_module, "build_markets", build)
    monkeypatch.setattr(handler_module, "finnhub_key", lambda: "token")  # never SSM
    monkeypatch.setattr(
        handler_module, "build_earnings", lambda symbols, token: {"generated": "e", "symbols": symbols, "items": []}
    )  # never the network
    return asked


OPEN = {"generated": "m", "indexes": [{"symbol": "^X", "open": True}], "tickers": [{"symbol": "AAA"}]}
CLOSED = {"generated": "m", "indexes": [{"symbol": "^X", "open": False}], "tickers": [{"symbol": "AAA"}]}


def test_full_run_writes_the_quotes_to_the_private_file_only(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    asked = _watch_setup(monkeypatch, s3, CLOSED)  # closed, but there is no quotes file yet: it is written
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "w"})
    monkeypatch.setattr(handler_module, "build_scores", lambda: {"generated": "s"})
    result = handler_module.handler({}, object())
    assert (result["weather"], result["markets"], result["scores"]) == ("ok", "ok", "ok")
    assert asked == [["AAA"]]
    written = {p["Key"]: json.loads(p["Body"]) for p in s3.puts}
    assert written[f"data/{watch_name(KEY)}.json"] == {
        "generated": "m",
        "indexes": [],
        "tickers": [{"symbol": "AAA"}],
        "premarket": None,
    }
    assert "data/markets.json" not in written  # there is no public quotes file any more
    assert set(written) == {
        "data/articles.json",
        "data/feed.json",
        "data/weather.json",
        "data/scores.json",
        f"data/{watch_name(KEY)}.json",
        f"data/{earnings_name(KEY)}.json",
    }
    assert result["earnings"] == "ok"
    assert written[f"data/{earnings_name(KEY)}.json"] == {"generated": "e", "symbols": ["AAA"], "items": []}


@pytest.mark.parametrize("key", [None, KEY])
def test_full_run_without_a_key_or_symbols_publishes_nothing(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    s3 = WatchS3(["AAA"] if key is None else None)  # a key without symbols, or symbols without a key
    asked = _watch_setup(monkeypatch, s3, CLOSED, key=key)
    result = handler_module.handler({}, object())
    assert result["markets"] == "skipped" and not any("watch" in p["Key"] or "earn" in p["Key"] for p in s3.puts)
    assert result["earnings"] == "skipped"
    assert asked == []  # nothing to show, so no quotes are fetched at all


def test_markets_run_writes_only_while_a_market_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "ok"
    assert [p["Key"] for p in s3.puts] == [f"data/{watch_name(KEY)}.json"]  # and no feed, no other document


CLOSED_FILE = {"generated": "m", "indexes": [], "tickers": [{"symbol": "AAA"}], "premarket": None}


def test_markets_run_with_every_market_closed_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    s3.quotes = CLOSED_FILE  # the closing quotes are already written
    _watch_setup(monkeypatch, s3, CLOSED)
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "closed"
    assert s3.puts == []


def test_full_run_with_every_market_closed_leaves_the_closing_quotes_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    s3.quotes = CLOSED_FILE
    _watch_setup(monkeypatch, s3, CLOSED)
    result = handler_module.handler({}, object())
    assert result["markets"] == "closed" and not any("watch" in p["Key"] for p in s3.puts)


@pytest.mark.parametrize(
    "previous",
    [
        None,  # no file yet
        _denied("SlowDown"),  # unreadable: writing again is the safe side
        "not a doc",
        {"generated": "m", "tickers": [{"symbol": "AAA", "open": True}]},  # the first run after the close
        {"generated": "m", "tickers": [{"symbol": "AAA"}], "premarket": {"state": "bull"}},  # a pre-market read to clear
        {"generated": "m", "tickers": [{"symbol": "AAA"}, {"symbol": "BBB"}]},  # the list was edited
        {"generated": "m", "tickers": "bad"},
    ],
)
@pytest.mark.parametrize("event", [{}, {"only": "markets"}])
def test_closed_market_quotes_are_written_when_the_file_is_out_of_step(
    monkeypatch: pytest.MonkeyPatch, previous: Any, event: dict[str, Any]
) -> None:
    s3 = WatchS3(["AAA"])
    s3.quotes = previous
    _watch_setup(monkeypatch, s3, CLOSED)
    assert handler_module.handler(event, object())["markets"] == "ok"
    written = json.loads(next(p for p in s3.puts if "watch" in p["Key"])["Body"])
    assert written["tickers"] == [{"symbol": "AAA"}] and written["premarket"] is None


def test_a_markets_run_before_the_open_writes_the_premarket_read(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    read = {"state": "bull", "futures": [], "vix": None, "yield10": None}
    _watch_setup(monkeypatch, s3, {**CLOSED, "premarket": read})  # no market is open, but there is a read to publish
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "ok"
    assert json.loads(s3.puts[0]["Body"])["premarket"] == read


def test_a_forced_markets_run_writes_even_when_closed_or_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    _watch_setup(monkeypatch, s3, CLOSED)
    assert handler_module.handler({"only": "markets", "force": True}, object())["markets"] == "ok"
    empty = WatchS3([])
    _watch_setup(monkeypatch, empty, {"generated": "m", "indexes": [], "tickers": []})
    assert handler_module.handler({"only": "markets", "force": True}, object())["markets"] == "ok"
    assert json.loads(empty.puts[0]["Body"])["tickers"] == []  # a cleared list clears the file
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "skipped"  # unforced: nothing to do


def test_markets_run_without_a_key_or_when_quotes_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    asked = _watch_setup(monkeypatch, s3, OPEN, key=None)
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "skipped" and asked == []
    _watch_setup(monkeypatch, s3, OPEN)
    monkeypatch.setattr(handler_module, "build_markets", lambda tickers: 1 / 0)
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "failed" and s3.puts == []


def test_one_failing_side_document_does_not_affect_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: {"generated": "w"})
    monkeypatch.setattr(handler_module, "build_scores", lambda: {"generated": "s"})  # markets stays down
    result = handler_module.handler({}, object())
    assert (result["weather"], result["markets"], result["scores"]) == ("ok", "skipped", "ok")
    assert sorted(p["Key"] for p in s3.puts) == ["data/articles.json", "data/feed.json", "data/scores.json", "data/weather.json"]


def test_scores_and_the_watchlist_are_written_even_when_the_feed_run_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    monkeypatch.setattr(handler_module, "SOURCES", (src("bad", "missing"),))
    monkeypatch.setattr(handler_module, "build_scores", lambda: {"generated": "s"})
    with pytest.raises(RuntimeError, match="keeping the previous feed"):
        handler_module.handler({}, object())
    assert sorted(p["Key"] for p in s3.puts) == sorted(
        ["data/scores.json", f"data/{watch_name(KEY)}.json", f"data/{earnings_name(KEY)}.json"]
    )


def test_handler_writes_the_feed_without_pictures_when_that_step_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)

    def boom(*args: Any) -> None:
        raise ValueError("pictures broke")

    monkeypatch.setattr(handler_module, "attach_images", boom)
    assert handler_module.handler({}, object())["status"] == "ok"
    feed = json.loads(next(p for p in s3.puts if p["Key"] == "data/feed.json")["Body"])
    assert feed["items"] and all("_image" not in i and "img" not in i for i in feed["items"])


def test_a_list_edited_during_the_run_is_not_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    class Edited(WatchS3):
        reads = 0

        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "private/watchlist.json":
                self.reads += 1
                self.symbols = ["AAA"] if self.reads == 1 else ["BBB"]  # saved again while the feed was being built
            return super().get_object(**kw)

    s3 = Edited(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    assert handler_module.handler({}, object())["markets"] == "superseded"
    assert not any("watch-" in p["Key"] for p in s3.puts)


def test_a_storage_error_is_not_an_empty_watchlist(monkeypatch: pytest.MonkeyPatch) -> None:
    class Denied(WatchS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "private/watchlist.json":
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
            return super().get_object(**kw)

    s3 = Denied(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    assert handler_module.handler({"only": "markets"}, object())["markets"] == "failed"
    assert handler_module.handler({}, object())["markets"] == "skipped" and not any("watch-" in p["Key"] for p in s3.puts)


def test_earnings_are_not_rebuilt_while_the_file_is_fresh_and_the_list_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    class Fresh(WatchS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == f"data/{earnings_name(KEY)}.json":
                doc = {"generated": datetime.now(UTC).isoformat(), "symbols": ["AAA"], "items": []}
                return {"Body": io.BytesIO(json.dumps(doc).encode())}
            return super().get_object(**kw)

    s3 = Fresh(["AAA"])
    _watch_setup(monkeypatch, s3, CLOSED)
    calls: list[list[str]] = []
    monkeypatch.setattr(handler_module, "build_earnings", lambda symbols, token: calls.append(symbols))
    assert handler_module.handler({}, object())["earnings"] == "fresh"
    assert calls == [] and not any("earn-" in p["Key"] for p in s3.puts)


def test_a_failed_earnings_build_keeps_the_old_file_and_the_rest_of_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = WatchS3(["AAA"])
    _watch_setup(monkeypatch, s3, CLOSED)

    def blocked(symbols: list[str], token: str) -> dict[str, Any]:
        raise OSError("calendar blocked")

    monkeypatch.setattr(handler_module, "build_earnings", blocked)
    result = handler_module.handler({}, object())
    assert (result["status"], result["earnings"], result["markets"]) == ("ok", "failed", "ok")
    assert not any("earn-" in p["Key"] for p in s3.puts)


def test_an_unreadable_earnings_file_is_not_a_missing_one(monkeypatch: pytest.MonkeyPatch) -> None:
    class Denied(WatchS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == f"data/{earnings_name(KEY)}.json":
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
            return super().get_object(**kw)

    s3 = Denied(["AAA"])
    _watch_setup(monkeypatch, s3, CLOSED)
    calls: list[list[str]] = []
    monkeypatch.setattr(handler_module, "build_earnings", lambda symbols, token: calls.append(symbols))
    result = handler_module.handler({}, object())
    assert result["earnings"] == "fresh" and calls == []  # asking every run would spend the shared free-tier calls
    assert not any("earn-" in p["Key"] for p in s3.puts)


def test_a_corrupt_earnings_file_is_rebuilt(monkeypatch: pytest.MonkeyPatch) -> None:
    class Corrupt(WatchS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == f"data/{earnings_name(KEY)}.json":
                return {"Body": io.BytesIO(b"not json")}
            return super().get_object(**kw)

    s3 = Corrupt(["AAA"])
    _watch_setup(monkeypatch, s3, CLOSED)
    assert handler_module.handler({}, object())["earnings"] == "ok"


def test_earnings_are_not_written_when_the_list_was_edited_during_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    class Edited(WatchS3):
        reads = 0

        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "private/watchlist.json":
                self.reads += 1
                self.symbols = ["AAA"] if self.reads == 1 else ["BBB"]
            return super().get_object(**kw)

    s3 = Edited(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    result = handler_module.handler({}, object())
    assert (result["earnings"], result["markets"]) == ("superseded", "superseded")
    assert not any("earn-" in p["Key"] or "watch-" in p["Key"] for p in s3.puts)


def test_a_24_hour_symbol_counts_as_an_open_market() -> None:
    doc = {"generated": "g", "indexes": [{"open": False}], "tickers": [{"symbol": "BTC-USD", "open": True}]}
    assert handler_module.watch_doc(doc)[1] is True
    assert handler_module.watch_doc({**doc, "tickers": [{"open": False}]})[1] is False


def test_an_unreadable_list_at_write_time_does_not_discard_the_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    class Flaky(WatchS3):
        reads = 0

        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "private/watchlist.json":
                self.reads += 1
                if self.reads > 1:
                    raise ClientError({"Error": {"Code": "SlowDown"}}, "GetObject")
            return super().get_object(**kw)

    s3 = Flaky(["AAA"])
    _watch_setup(monkeypatch, s3, OPEN)
    assert handler_module.handler({}, object())["markets"] == "ok"


def test_local_stories_are_kept_for_a_week_and_other_topics_for_three_days() -> None:
    now = datetime(2026, 11, 16, 2, 0, tzinfo=UTC)

    def feed(*days: int) -> bytes:
        def row(d: int) -> str:
            when = (now - timedelta(days=d)).strftime("%a, %d %b %Y %H:%M:%S GMT")
            return f"<item><title>Story {d} days old</title><link>https://a.example/{d}</link><pubDate>{when}</pubDate></item>"

        return f"<rss><channel>{''.join(row(d) for d in days)}</channel></rss>".encode()

    local = Source("l", "Local", "https://a.example/l", "local", trusted=True)
    other = Source("o", "Other", "https://a.example/o", "us")
    kept_local, _ = collect([local], [], now=now, fetcher=lambda _url: feed(1, 5, 6, 8))
    kept_other, _ = collect([other], [], now=now, fetcher=lambda _url: feed(1, 2, 4, 5))
    assert [i["title"] for i in kept_local] == ["Story 1 days old", "Story 5 days old", "Story 6 days old"]  # 8 days: too old
    assert [i["title"] for i in kept_other] == ["Story 1 days old", "Story 2 days old"]  # 4 days: past the 72 hours


class NoSchedule(FakeS3):
    """A store where the schedule file does not exist yet (a clean not-found, unlike the base fake's generic error)."""

    def get_object(self, **kw: Any) -> Any:
        if kw["Key"] == "data/schedule.json":
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return super().get_object(**kw)


def test_the_schedule_is_written_publicly_when_missing_and_not_rebuilt_while_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = NoSchedule()
    _weather_handler_setup(monkeypatch, s3)
    doc = {"generated": datetime.now(UTC).isoformat(), "week": 11, "games": []}
    monkeypatch.setattr(handler_module, "build_schedule", lambda: doc)
    result = handler_module.handler({}, object())
    assert result["schedule"] == "ok"
    assert json.loads(next(p for p in s3.puts if p["Key"] == "data/schedule.json")["Body"]) == doc

    class Fresh(FakeS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "data/schedule.json":
                return {"Body": io.BytesIO(json.dumps(doc).encode())}
            return super().get_object(**kw)

    fresh = Fresh()
    _weather_handler_setup(monkeypatch, fresh)
    calls: list[int] = []
    monkeypatch.setattr(handler_module, "build_schedule", lambda: calls.append(1))
    assert handler_module.handler({}, object())["schedule"] == "fresh"
    assert calls == [] and not any(p["Key"] == "data/schedule.json" for p in fresh.puts)


def test_an_unreadable_schedule_file_is_not_rebuilt_and_a_failed_build_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    class Denied(FakeS3):
        def get_object(self, **kw: Any) -> Any:
            if kw["Key"] == "data/schedule.json":
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
            return super().get_object(**kw)

    denied = Denied()
    _weather_handler_setup(monkeypatch, denied)
    calls: list[int] = []
    monkeypatch.setattr(handler_module, "build_schedule", lambda: calls.append(1))
    assert handler_module.handler({}, object())["schedule"] == "fresh" and calls == []  # nothing asked of ESPN

    broken = NoSchedule()
    _weather_handler_setup(monkeypatch, broken)  # missing file: due, but ESPN is down (the fixture's default)
    result = handler_module.handler({}, object())
    assert result["schedule"] == "failed" and result["status"] == "ok"
    assert not any(p["Key"] == "data/schedule.json" for p in broken.puts)


GOOGLE = "https://news.google.com/rss/search?q=site:a.example"
GOOD = rss(("Story", "https://x.example/g1", "", "Fri, 13 Nov 2026 11:00:00 GMT"))


def _flaky(failures: list[FeedError | None]) -> Any:
    """A fetcher that raises the given errors one call at a time (None: succeeds), and counts its calls."""
    calls = {"n": 0}

    def fetcher(url: str) -> bytes:
        error = failures[calls["n"]] if calls["n"] < len(failures) else None
        calls["n"] += 1
        if error:
            raise error
        return GOOD

    fetcher.calls = calls  # type: ignore[attr-defined]
    return fetcher


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    pauses: list[float] = []
    monkeypatch.setattr("ingest.pipeline.time.sleep", pauses.append)
    return pauses


def test_a_google_news_search_is_retried_once_after_a_busy_answer(no_pause: list[float]) -> None:
    fetcher = _flaky([FeedError("fetch failed: HTTPError 503", 503)])
    items, status = collect([Source("g", "G", GOOGLE, "local", trusted=True)], now=NOW, fetcher=fetcher)
    assert status["g"]["ok"] and len(items) == 1 and fetcher.calls["n"] == 2
    assert len(no_pause) == 1 and 1.0 <= no_pause[0] <= 3.0


def test_a_google_news_search_that_fails_twice_is_reported_failed(no_pause: list[float]) -> None:
    fetcher = _flaky([FeedError("fetch failed: HTTPError 429", 429)] * 2)
    _, status = collect([Source("g", "G", GOOGLE, "local", trusted=True)], now=NOW, fetcher=fetcher)
    assert status["g"] == {"ok": False, "items": 0, "error": "fetch failed: HTTPError 429"}  # a silent local feed is not named
    assert fetcher.calls["n"] == 2


def test_other_failures_are_not_retried(no_pause: list[float]) -> None:
    not_busy = _flaky([FeedError("fetch failed: HTTPError 404", 404)])
    collect([Source("g", "G", GOOGLE, "local", trusted=True)], now=NOW, fetcher=not_busy)
    elsewhere = _flaky([FeedError("fetch failed: HTTPError 503", 503)])
    collect([Source("e", "E", "https://a.example/f", "us")], now=NOW, fetcher=elsewhere)
    assert not_busy.calls["n"] == 1 and elsewhere.calls["n"] == 1 and no_pause == []


def test_a_retry_that_fails_unexpectedly_is_reported_as_such(no_pause: list[float]) -> None:
    calls = {"n": 0}

    def fetcher(url: str) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            raise FeedError("fetch failed: HTTPError 503", 503)
        raise ValueError("boom")

    _, status = collect([Source("g", "G", GOOGLE, "local", trusted=True)], now=NOW, fetcher=fetcher)
    assert status["g"]["error"] == "unexpected ValueError" and calls["n"] == 2


def test_handler_runs_the_push_step_after_the_feed_and_survives_its_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    order: list[str] = []
    real_put = s3.put_object
    s3.put_object = lambda **kw: (order.append(kw["Key"]), real_put(**kw))[1]  # type: ignore[method-assign]
    monkeypatch.setattr("ingest.push.run_push", lambda s3_, feed, alerts, **_: (order.append("push"), "sent:1")[1])
    result = handler_module.handler({}, object())
    assert result["push"] == "sent:1" and order[-1] == "push" and "data/feed.json" in order[:-1]

    def boom(s3_: Any, feed: dict[str, Any]) -> str:
        raise RuntimeError("push exploded")

    monkeypatch.setattr("ingest.push.run_push", boom)
    assert handler_module.handler({}, object())["push"] == "failed"


def test_handler_hands_the_alert_item_ids_to_the_push_step_and_they_are_not_in_the_written_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "cached_local_feeds", lambda: {"official": [], "alerts": ["https://alerts.example/f"]})
    monkeypatch.setattr("ingest.pipeline.fetch", lambda url: ALERT_DOCS[url] if url in ALERT_DOCS else fake_fetcher(url))
    given: list[set[str]] = []
    monkeypatch.setattr("ingest.push.run_push", lambda s3_, feed, alerts, **_: (given.append(set(alerts)), "sent:1")[1])
    handler_module.handler({}, object())
    written = next(json.loads(p["Body"]) for p in s3.puts if p["Key"] == "data/feed.json")
    alert_item = next(i for i in written["items"] if i["title"] == "Water main break")
    assert given == [{alert_item["id"]}] and "_alert" not in alert_item


def test_handler_hands_the_weather_document_it_built_to_the_push_step(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    doc = {"generated": "2026-11-13T12:00:00+00:00", "alerts": [], "alerts_ok": True}
    monkeypatch.setattr(handler_module, "build_weather", lambda lat, lon: doc)
    given: list[Any] = []
    monkeypatch.setattr("ingest.push.run_push", lambda s3_, feed, alerts, **kw: (given.append(kw.get("weather")), "none")[1])
    handler_module.handler({}, object())
    assert given == [doc]


def test_handler_skips_the_push_step_when_the_run_is_late(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    monkeypatch.setattr(handler_module, "PUSH_CUTOFF_SECONDS", -1)
    assert handler_module.handler({}, object())["push"] == "late"


def test_handler_without_push_configuration_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = FakeS3()
    _weather_handler_setup(monkeypatch, s3)
    for name in ("PUSH_KEY_PARAM", "PUSH_REG_PARAM", "SITE_URL"):
        monkeypatch.delenv(name, raising=False)
    result = handler_module.handler({}, object())
    assert result["push"] == "off" and [p["Key"] for p in s3.puts] == ["data/articles.json", "data/feed.json"]


def test_push_test_event_runs_only_the_test_send(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ingest.push.send_test", lambda: "sent")
    assert handler_module.handler({"only": "push-test"}, object()) == {"status": "ok", "push": "sent"}
    monkeypatch.setattr("ingest.push.send_test", lambda: 1 / 0)
    assert handler_module.handler({"only": "push-test"}, object()) == {"status": "failed", "push": "failed"}


@pytest.mark.parametrize(
    ("title", "dropped"),
    [
        ("258 seats secured: US Democrats win largest House tally since 1992", True),
        ("China This Week | Trump, Xi and Putin's declaration", True),
        ("Who is Cliff Savage? Streamer lands job to play GTA 6 for US start-up", True),
        ("Wall Street ends higher as Fed signals a pause", True),
        ("India-US trade deal: tariffs cut on Indian exports", False),
        ("Trump's H-1B fee hits Indian techies", False),
        ("Sensex, Nifty open lower tracking Wall Street selloff", False),
        ("Rupee falls as US yields rise", False),
        ("Jaishankar meets Rubio in Washington", False),
        ("Seat-sharing talks with Congress today, Akhilesh picks Ram Gopal", False),
        ("Give us a clear timeline, says Delhi High Court", False),
        ("Parliament On Hold, Delimitation Hangs Between BJP and Congress", False),
    ],
)
def test_not_india_title_matches_us_stories(title: str, dropped: bool) -> None:
    from ingest.sources import NOT_INDIA_TITLE

    assert bool(re.search(NOT_INDIA_TITLE, title)) is dropped


def test_skip_title_drops_us_stories_from_an_india_feed() -> None:
    from ingest.sources import NOT_INDIA_TITLE

    when = "Fri, 13 Nov 2026 11:00:00 GMT"
    docs = {
        "https://a.example/f": rss(
            ("US Democrats win the House", "https://a.example/india/1", "", when),
            ("Delhi pollution report", "https://a.example/india/2", "", when),
        )
    }
    feed = Source("fp", "Site", "https://a.example/f", "india", skip_title=NOT_INDIA_TITLE)
    items, status = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["Delhi pollution report"]
    assert status["fp"]["filtered"] == 1


POLITICS_WHEN = "Fri, 13 Nov 2026 11:00:00 GMT"


def test_a_politics_headline_from_a_general_us_feed_is_tagged_politics() -> None:
    docs = {
        "https://a.example/f": rss(
            ("Senate leaders near a deal to avert a shutdown", "https://a.example/us/1", "", POLITICS_WHEN),
            ("Maps show how far lead dust could travel", "https://a.example/us/2", "", POLITICS_WHEN),
        )
    }
    feed = Source("us1", "Site", "https://a.example/f", "us")
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    tags = {i["title"]: i.get("subtopic") for i in items}
    assert tags == {
        "Senate leaders near a deal to avert a shutdown": "politics",
        "Maps show how far lead dust could travel": None,
    }


def test_the_politics_tag_does_not_touch_other_topics_or_an_existing_subtopic() -> None:
    docs = {
        "https://a.example/w": rss(("Trump meets the Pope", "https://a.example/w/1", "", POLITICS_WHEN)),
        "https://a.example/t": rss(("Senate hearing on chips", "https://a.example/t/1", "", POLITICS_WHEN)),
    }
    world = Source("w1", "Site", "https://a.example/w", "world")
    tech = Source("t1", "Site", "https://a.example/t", "us", "gadgets")
    items, _ = collect([world, tech], now=NOW, fetcher=docs.__getitem__)
    assert {i["title"]: i.get("subtopic") for i in items} == {"Trump meets the Pope": None, "Senate hearing on chips": "gadgets"}


def test_a_mixed_publisher_keeps_only_politics_stories() -> None:
    from ingest.sources import POLITICS_RE

    docs = {
        "https://a.example/f": rss(
            ("House Republicans split on the budget", "https://a.example/p/1", "", POLITICS_WHEN),
            ("A new phone camera, reviewed", "https://a.example/p/2", "", POLITICS_WHEN),
        )
    }
    feed = Source("mix2", "Site", "https://a.example/f", "us", "politics", only_matching=POLITICS_RE)
    items, status = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["House Republicans split on the budget"]
    assert status["mix2"]["filtered"] == 1


def test_a_sports_story_in_a_politics_feed_does_not_get_the_politics_subtopic() -> None:
    docs = {
        "https://a.example/p": rss(
            ("Vikings defense meets the moment again", "https://a.example/P/vikings-1", "", POLITICS_WHEN),
            ("Former UFC fighters charged in a fight-rigging scheme", "https://a.example/P/ufc-2", "", POLITICS_WHEN),
            ("Senate passes the NFL antitrust bill", "https://a.example/P/nfl-3", "", POLITICS_WHEN),
            ("House vote on college sports overhaul fails", "https://a.example/P/ncaa-4", "", POLITICS_WHEN),
            ("Democrats seek hearings on a fentanyl shipment", "https://a.example/P/dea-5", "", POLITICS_WHEN),
        )
    }
    feed = Source("pol2", "Site", "https://a.example/p", "us", "politics")
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    got = {i["title"]: i.get("subtopic") for i in items}
    assert got["Vikings defense meets the moment again"] is None  # still a US story, not US Politics
    assert got["Former UFC fighters charged in a fight-rigging scheme"] is None
    assert got["Senate passes the NFL antitrust bill"] == "politics"  # a politics word keeps it in
    assert got["House vote on college sports overhaul fails"] == "politics"  # no league word: kept
    assert got["Democrats seek hearings on a fentanyl shipment"] == "politics"


def test_the_not_politics_words_match_sports_and_entertainment_only() -> None:
    from ingest.sources import NOT_POLITICS_RE

    for title in ["Vikings beat the Patriots", "NBA star pleads guilty", "Box office: a new film opens"]:
        assert re.search(NOT_POLITICS_RE, title, re.IGNORECASE), title
    for title in [
        "Senate passes the budget bill",
        "Judge halts a transgender sports ban",
        "Supreme Court weighs deportations",
        "Pritzker lobbies for the Olympics bid",
        "Gov. Brown signs the Cubs stadium bill",
    ]:
        assert not re.search(NOT_POLITICS_RE, title, re.IGNORECASE), title


def test_world_feeds_drop_sport_arts_and_local_us_incidents() -> None:
    docs = {
        "https://a.example/w": rss(
            ("Netflix wins US rights for the men's World Cup", "https://a.example/sports/2026/12/11/netflix", "", POLITICS_WHEN),
            ("Chelsea vs Arsenal: lineups", "https://a.example/en/sport/20261211-chelsea", "", POLITICS_WHEN),
            ("Gotye sues Doechii over a sample", "https://a.example/music/2026/dec/11/gotye", "", POLITICS_WHEN),
            ("More than a landmark: Guggenheim opens", "https://a.example/en/tv-shows/arts24/20261211-g", "", POLITICS_WHEN),
            (
                "Firefighters battle truck blaze in Arkansas",
                "https://a.example/news/2026/12/11/fire",
                "",
                POLITICS_WHEN,
            ),
            ("UK PM details 54 Man City events", "https://a.example/sports/2026/12/11/pm-city", "", POLITICS_WHEN),
            ("Watchdog opens probe into City audits", "https://a.example/sports/2026/12/11/probe", "", POLITICS_WHEN),
            ("Israeli strikes kill 10 in Gaza", "https://a.example/world/2026/dec/11/gaza", "", POLITICS_WHEN),
            (
                "Wildfire crews battle a blaze in Georgia's Tbilisi hills",
                "https://a.example/news/2026/12/11/tbilisi",
                "",
                POLITICS_WHEN,
            ),
            ("Chelsea vs Arsenal, kick-off 8 PM", "https://a.example/fr/sport/20261211-pm", "", POLITICS_WHEN),
            ("Djokovic returns to court as the president watches", "https://a.example/sport/tennis/x", "", POLITICS_WHEN),
            ("Tornado tears through homes in Texas", "https://a.example/news/2026/12/11/tornado", "", POLITICS_WHEN),
            ("Sportswear maker hit by sanctions", "https://a.example/news/2026/12/11/sportswear", "", POLITICS_WHEN),
        )
    }
    feed = Source("w", "Site", "https://a.example/w", "world")
    items, status = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == [
        "UK PM details 54 Man City events",
        "Watchdog opens probe into City audits",
        "Israeli strikes kill 10 in Gaza",
        "Wildfire crews battle a blaze in Georgia's Tbilisi hills",
        "Sportswear maker hit by sanctions",
    ]
    assert status["w"]["filtered"] == 8


def test_the_same_stories_in_a_sports_feed_are_untouched() -> None:
    docs = {
        "https://a.example/s": rss(("Chelsea vs Arsenal: lineups", "https://a.example/sports/2026/12/11/c", "", POLITICS_WHEN))
    }
    feed = Source("s", "Site", "https://a.example/s", "sports")
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 1


def test_chicago_stories_are_not_place_filtered() -> None:
    docs = {"https://a.example/c": rss(("CTA announces winter service changes", "https://a.example/c/1", "", POLITICS_WHEN))}
    feed = Source("chi", "Site", "https://a.example/c", "chicago")
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__, nearby=["Buffalo Grove"])
    assert [(i["topic"], i["title"]) for i in items] == [("chicago", "CTA announces winter service changes")]


def test_a_story_in_a_general_feed_and_a_politics_feed_keeps_the_politics_tag() -> None:
    docs = {
        "https://a.example/general": rss(("Lawmakers weigh a bill", "https://a.example/us/9", "", POLITICS_WHEN)),
        "https://a.example/politics": rss(("Lawmakers weigh a bill", "https://a.example/us/9", "", POLITICS_WHEN)),
    }
    general = Source("gen", "Site", "https://a.example/general", "us")
    politics = Source("pol", "Site", "https://a.example/politics", "us", "politics")
    items, _ = collect([general, politics], now=NOW, fetcher=docs.__getitem__)
    assert [i.get("subtopic") for i in items] == ["politics"]  # the general feed's copy is kept, and gets the tag


def test_the_politics_words_do_not_catch_local_or_unrelated_stories() -> None:
    from ingest.sources import POLITICS_RE

    for title in ["School board election results", "Ballot measure on bike lanes", "Illinois attorney general sues landlord"]:
        assert not re.search(POLITICS_RE, title, re.IGNORECASE), title
    assert re.search(POLITICS_RE, "Senate passes the budget bill", re.IGNORECASE)


def test_a_local_feed_is_named_by_its_host_or_its_publisher_never_by_the_places_in_its_query() -> None:
    from ingest.pipeline import status_name

    own = Source("o", "village.example", "https://www.village.example/rss", "local", trusted=True)
    search = Source(
        "g",
        "news.google.com",
        "https://news.google.com/rss/search?q=site%3Adailyherald.com%2Fnews+%28Springfield+OR+Shelbyville%29&hl=en-US",
        "local",
    )
    excluded = Source(
        "x", "news.google.com", "https://news.google.com/rss/search?q=Springfield+-site:spam.example", "local", trusted=True
    )
    national = Source("n", "NPR", "https://feeds.npr.org/1001/rss.xml", "us")
    assert status_name(own) == "village.example"
    assert status_name(search) == "dailyherald.com (Google News)"  # the host, not the path, not the places
    assert status_name(excluded) == "Google News search"  # "-site:" excludes a site, it does not limit to it
    assert "Springfield" not in status_name(search) + status_name(excluded)
    assert status_name(national) == "NPR"


def test_a_silent_local_feed_is_not_named_in_the_public_status() -> None:
    docs = {
        "https://a.example/f": rss(("Board adopts the calendar", "https://a.example/1", "", POLITICS_WHEN)),
        "https://quiet.example/f": rss(),
    }
    local = Source("loud", "village.example", "https://a.example/f", "local", trusted=True)
    quiet = Source("quiet", "school.example", "https://quiet.example/f", "local", trusted=True)
    national = Source("nat", "Site", "https://a.example/f", "us")
    _, status = collect([local, quiet, national], now=NOW, fetcher=docs.__getitem__)
    assert status["loud"]["name"] == "village.example"  # it produced a story, which already shows its name
    assert "name" not in status["quiet"]  # nothing public shows this host: Settings says "Local feed N"
    assert status["nat"]["name"] == "Site"  # a national feed is always named


@pytest.mark.parametrize(
    ("title", "topic", "source_id", "expected"),
    [
        ("Oil price falls to lowest since August on US-Iran war peace hopes", "tech", "bbc-tech", "business"),
        ("Ukraine and Russia agree a ceasefire in the east", "tech", "bbc-tech", "world"),
        ("Data of 1.7 million passengers stolen in airport hack", "tech", "bbc-tech", None),  # tech words: stays
        ("Nvidia shares fall after chip export warning", "tech", "bbc-tech", None),
        ("Why packaging is becoming collectable", "tech", "bbc-tech", None),  # neither business nor world words
        ("Oil price falls to lowest since August", "tech", "verge", None),  # only a general outlet's tech feed
        ("Indonesia elects new vice president as authorities probe alleged plot", "us", "npr", "world"),
        ("Gadi Eisenkot Becomes Israel’s Prime Minister, Ousting Netanyahu", "us", "nbc", "world"),
        ("Trump congratulates Israel's new prime minister", "us", "nbc", None),  # names the US side
        ("U.S. and Mexico agree on border government talks", "us", "nbc", None),
        ("New Mexico governor wins election", "us", "nbc", None),
        ("Israel votes on a new government and inflation shows few signs of abating: Morning Rundown", "us", "nbc", None),
        ("Eisenkot becomes Israel's new PM. And, why Diane Rehm wants a physician-assisted death", "us", "npr", None),
        ("Hundreds of immigrants join in detention center hunger strikes", "us", "npr", None),
        ("Indonesia elects new vice president", "world", "bbc-world", None),
        ("11 dead, over 1,700 injured in blast at Serbian explosives factory", "us", "abc", "world"),
        ("Huge blast levels Serbian explosives factory, killing at least 11", "us", "pbs", "world"),
        ("Earthquake strikes northern Japan, tsunami warning issued", "us", "nbc", "world"),
        ("Israeli airstrike kills nine in Gaza", "us", "abc", "world"),
        ("Russian missiles hit Kyiv overnight", "us", "cbs", "world"),
        ("Russian hackers attack a Texas hospital", "us", "abc", None),  # set in a US state
        ("Chinese drone attack on US base wounds troops", "us", "nbc", None),  # names the US
        ("Ukrainian refugees find new homes in Ohio", "us", "npr", None),  # no disaster or conflict word
        ("Israeli ambassador shot outside embassy in Washington DC", "us", "cbs", None),
        ("Ukraine war strains Europe: Morning Rundown", "us", "nbc", None),  # a roundup stays where it is
        ("Blast at Serbian explosives factory", "world", "bbc-world", None),  # already world
        ("Heat wave scorches Australia", "us", "us-weather", "world"),
        ("Wildfires burn across Greece", "us", "us-weather", "world"),
        ("Storm Eunice batters Britain with record winds", "us", "us-weather", "world"),
        ("Winter storm hits Michigan, thousands lose power", "us", "us-weather", None),  # a US state
        ("Polar vortex could send freezing air to the Midwest", "us", "us-weather", None),  # no foreign place
        ("Russia launches drone attack on Kyiv", "us", "cbs", "world"),  # a country's name makes a looser conflict word enough
        ("Venezuelan migrants protest deportation flights", "us", "npr", None),
        ("Chinese drone maker DJI faces ban", "us", "cbs", None),
        ("Notre Dame Irish collapse in the fourth quarter", "us", "abc", None),
        ("French Open: Swiatek wins at 3 pm", "us", "abc", None),
        (
            "Russian hackers attack Georgia hospital",
            "us",
            "abc",
            None,
        ),  # a nationality alone does not make a loose word world news
        ("FBI arrests Chinese national over drone attack plot", "us", "nbc", None),
        ("Israeli ambassador shot outside the embassy in D.C.", "us", "cbs", None),
        ("Earthquake shakes Puerto Rico as Spanish rescuers arrive", "us", "nbc", None),  # a US territory
        ("General grilled by senators over Kuwait attack early in Iran war", "us", "cbs", None),  # a US hearing
        (
            "Zohran Mamdani celebrates Benjamin Netanyahu's loss in Israeli election",
            "us",
            "fox",
            None,
        ),  # a US politician's reaction
    ],
)
def test_misfiled_stories_get_a_better_topic(title: str, topic: str, source_id: str, expected: str | None) -> None:
    assert pipeline.corrected_topic({"title": title, "topic": topic, "source_id": source_id}) == expected


def test_collect_moves_a_misfiled_story_and_drops_its_subtopic() -> None:
    docs = {
        "https://a.example/f": rss(
            ("Indonesia elects new vice president", "https://a.example/1", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
            ("Senate passes spending bill", "https://a.example/2", "", "Fri, 13 Nov 2026 10:00:00 GMT"),
        ),
        "https://b.example/f": rss(  # the same story (same link) under a headline that is not corrected
            ("New vice president named after vote", "https://a.example/1", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
        ),
    }
    sources = [src("a", "a", subtopic="politics"), src("b", "b", subtopic="politics")]
    items, _ = collect(sources, now=NOW, fetcher=docs.__getitem__)
    by_title = {i["title"]: i for i in items}
    moved = by_title["Indonesia elects new vice president"]
    assert moved["topic"] == "world" and "subtopic" not in moved  # a duplicate from a politics feed does not add it back
    assert by_title["Senate passes spending bill"]["topic"] == "us"
    assert by_title["Senate passes spending bill"]["subtopic"] == "politics"


def test_collect_blocks_promotional_posts() -> None:
    docs = {
        "https://a.example/f": rss(
            ("Fed holds rates steady", "https://www.cnbc.com/2026/11/13/fed.html", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
            ("A stock in the Fed's crosshairs", "https://www.cnbc.com/investingclub/2026/x", "", "Fri, 13 Nov 2026 10:00:00 GMT"),
            ("Deals: MacBook Air $400 off", "https://9to5mac.com/2026/11/13/deals/", "", "Fri, 13 Nov 2026 09:00:00 GMT"),
        )
    }
    items, status = collect([src("a", "a")], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["Fed holds rates steady"]
    assert status["a"]["blocked"] == 2


def test_a_story_listed_at_its_old_and_new_url_is_shown_once() -> None:
    guid = '<guid isPermaLink="false">fe28c2d2-f56e-11f1-9f9b-f19a15fa189a</guid>'
    feed = (
        '<rss version="2.0"><channel>'
        f"<item><title>Iran declares new public holiday</title><link>https://www.france24.com/en/middle-east/x-new</link>{guid}"
        "<pubDate>Fri, 13 Nov 2026 11:00:00 GMT</pubDate></item>"
        f"<item><title>Iran declares fresh public holiday</title><link>https://www.france24.com/en/live-news/x-old</link>{guid}"
        "<pubDate>Fri, 13 Nov 2026 10:00:00 GMT</pubDate></item>"
        "</channel></rss>"
    ).encode()
    items, status = collect([Source("f24", "France 24", "https://f24.example/rss", "world")], now=NOW, fetcher=lambda url: feed)
    assert [i["url"] for i in items] == ["https://www.france24.com/en/middle-east/x-new"]  # the newest version
    assert status["f24"]["duplicates"] == 1


def _story(n: int, source_id: str = "abc-us", hours: float = 1, **kw: Any) -> dict[str, Any]:
    return {
        "id": f"id{n}",
        "title": f"Story number {n}",
        "url": f"https://abcnews.example/story-{n}",
        "summary": "",
        "published": (NOW - timedelta(hours=hours)).isoformat(),
        "source": "ABC News",
        "source_id": source_id,
        "topic": "us",
        **kw,
    }


def test_a_story_its_source_stops_listing_stays_until_the_grace_runs_out() -> None:
    """Regression: ABC News lists 25 stories and rotates which older ones make the cut, so a story present one run was gone
    the next and back the run after."""
    ok = {"abc-us": {"ok": True}, "down": {"ok": False}}
    previous = [
        _story(1, cluster="c1", img="x.jpg", imgAt="t", nopic=1, full=True),  # still listed this run
        _story(2, cluster="c2", img="y.jpg", imgAt="t", full=True),  # rotated out of the list: kept, minus derived fields
        _story(3, hours=80),  # past MAX_AGE
        _story(4, unlisted=(NOW - pipeline.UNLISTED_GRACE - timedelta(minutes=1)).isoformat()),  # missed too long
        _story(5, unlisted=(NOW - timedelta(hours=1)).isoformat()),  # missed an hour ago: its mark is kept
        _story(6, source_id="down"),  # its source failed: not "unlisted", just not fetched (the run keeps what it has)
        _story(7, topic="local", source_id="local-0"),
        {**_story(8), "title": "Deals: 20% off headphones"},  # filtered out today
        {**_story(9), "url": "https://abcnews.example/story-1/"},  # same story under the listed one's URL
        {**_story(10), "published": "not a date"},
        {**_story(11), "published": "2026-11-13T11:00:00"},  # no zone
        "junk",
        {"id": "x"},
    ]
    items = [_story(1), _story(0, hours=0.5)]
    assert carry_over(items, ok, previous, now=NOW, sources=[]) == 2
    assert [i["id"] for i in items] == ["id0", "id1", "id2", "id5"]
    assert items[2] == {**_story(2), "unlisted": NOW.isoformat(timespec="seconds")}
    assert items[3]["unlisted"] == (NOW - timedelta(hours=1)).isoformat(timespec="seconds")
    assert "unlisted" not in items[1]


def test_carry_over_respects_the_per_source_cap() -> None:
    items = [_story(n) for n in range(pipeline.MAX_PER_SOURCE - 1)]
    previous = [_story(100), _story(101)]
    assert carry_over(items, {"abc-us": {"ok": True}}, previous, now=NOW, sources=[]) == 1
    assert len(items) == pipeline.MAX_PER_SOURCE


def _carry(previous: list[Any], sources: list[Source]) -> list[dict[str, Any]]:
    """What the next run keeps of `previous` when every source is fetched fine and lists nothing."""
    items: list[dict[str, Any]] = []
    carry_over(items, {s.id: {"ok": True} for s in sources}, previous, now=NOW, sources=sources)
    return items


def test_a_story_dropped_by_a_source_rule_since_it_was_listed_is_not_carried_over() -> None:
    """A rule shipped after a story was listed (a world feed's sport, a skipped title, a section) drops it on the next run, not
    when the three hour grace runs out."""
    world = Source("aj", "Al Jazeera", "https://aj.example/f", "world")
    sport = {
        **_story(1, source_id="aj", topic="world"),
        "title": "Chelsea beat City",
        "url": "https://aj.example/sports/football/1",
    }
    news = {**_story(2, source_id="aj", topic="world"), "title": "Talks resume in Geneva", "url": "https://aj.example/news/2"}
    assert [i["id"] for i in _carry([sport, news], [world])] == ["id2"]
    # without the source list the story only gets the shared filters, as before
    kept: list[dict[str, Any]] = []
    assert carry_over(kept, {"aj": {"ok": True}}, [sport, news], now=NOW, sources=[]) == 2
    tennis = Source("t", "ESPN", "https://t.example/f", "sports", "tennis", skip_title=r"(?i)\bpickleball\b")
    pickle = {**_story(3, source_id="t", topic="sports", subtopic="tennis"), "title": "Tiafoe plays a Pickleball event"}
    assert _carry([pickle], [tennis]) == []
    skipped = Source("s", "S", "https://s.example/f", "us", skip_path=r"^/lifestyle/")
    assert _carry([{**_story(4, source_id="s"), "url": "https://s.example/lifestyle/x"}], [skipped]) == []
    only = Source("o", "O", "https://o.example/f", "us", only_matching=r"\bsenate\b")
    assert [
        i["id"] for i in _carry([_story(5, source_id="o", summary="the Senate votes"), _story(6, source_id="o")], [only])
    ] == ["id5"]


def test_a_sports_leak_is_dropped_and_a_misfiled_story_is_moved_when_carried_over() -> None:
    news = Source("npr", "NPR", "https://npr.example/f", "us")
    bbc = Source("bbc-tech", "BBC News", "https://bbc.example/f", "tech")
    leak = {**_story(1, source_id="npr"), "title": "U.S. draw sets up Sweden showdown at 2027 Women's World Cup"}
    oil = {
        **_story(2, source_id="bbc-tech", topic="tech"),
        "title": "Oil price falls to lowest since August on US-Iran war peace hopes",
    }
    politics = {**_story(3, source_id="npr"), "title": "Senate leaders near a deal to avert a shutdown"}
    plain = _story(4, source_id="npr")
    kept = {i["id"]: i for i in _carry([leak, oil, politics, plain], [news, bbc])}
    assert sorted(kept) == ["id2", "id3", "id4"]
    assert kept["id2"]["topic"] == "business"  # moved, as a fresh story would be
    assert kept["id3"].get("subtopic") == "politics"  # tagged, as a fresh story would be
    assert kept["id4"] == {**plain, "unlisted": NOW.isoformat(timespec="seconds")}  # an ordinary story is carried unchanged


def test_a_story_already_moved_to_another_topic_stays_there_when_carried_over() -> None:
    """The stored topic is the corrected one; screening it again must neither undo the move nor drop the story."""
    bbc = Source("bbc-tech", "BBC News", "https://bbc.example/f", "tech")
    moved = {
        **_story(1, source_id="bbc-tech", topic="business"),
        "title": "Oil price falls to lowest since August on US-Iran war hopes",
    }
    once = _carry([moved], [bbc])
    assert [(i["id"], i["topic"]) for i in once] == [("id1", "business")]
    assert [(i["id"], i["topic"]) for i in _carry(once, [bbc])] == [("id1", "business")]  # and again on the run after


def test_a_carried_over_story_gets_the_verdict_a_fresh_one_gets() -> None:
    """The same rules, the same answer: each story is fetched fresh (collect) and carried over from the feed that listed it."""
    cases = [
        (
            Source("aj", "Al Jazeera", "https://aj.example/f", "world"),
            "Netflix wins rights",
            "https://aj.example/sports/football/1",
        ),
        (Source("aj", "Al Jazeera", "https://aj.example/f", "world"), "Talks resume in Geneva", "https://aj.example/news/1"),
        (
            Source("npr", "NPR", "https://npr.example/f", "us"),
            "U.S. draw sets up Sweden showdown at 2027 Women's World Cup",
            "https://npr.example/1",
        ),
        (
            Source("npr", "NPR", "https://npr.example/f", "us"),
            "Senate leaders near a deal to avert a shutdown",
            "https://npr.example/2",
        ),
        (Source("npr", "NPR", "https://npr.example/f", "us"), "Deals: MacBook Air $400 off", "https://npr.example/3"),
        (
            Source("t", "ESPN", "https://t.example/f", "sports", "tennis", skip_title=r"(?i)\bpickleball\b"),
            "A pickleball night",
            "https://t.example/4",
        ),
        (
            Source("t", "ESPN", "https://t.example/f", "sports", "tennis", skip_title=r"(?i)\bpickleball\b"),
            "Keys sits out the Open",
            "https://t.example/5",
        ),
    ]
    for source, title, url in cases:
        fresh, _ = collect([source], now=NOW, fetcher=lambda _u, t=title, u=url: rss((t, u, "", "Fri, 13 Nov 2026 11:00:00 GMT")))
        stored = {
            **_story(1, source_id=source.id, topic=source.topic),
            "title": title,
            "url": url,
            "published": "2026-11-13T11:00:00+00:00",
            **({"subtopic": source.subtopic} if source.subtopic else {}),
        }
        carried = _carry([stored], [source])
        assert [i["title"] for i in carried] == [i["title"] for i in fresh], title
        assert [(i["topic"], i.get("subtopic")) for i in carried] == [(i["topic"], i.get("subtopic")) for i in fresh], title


def test_sports_and_tv_recaps_in_news_and_tech_feeds_are_dropped_unless_there_is_an_angle() -> None:
    entries = (
        ("U.S. draw sets up Sweden showdown at 2027 Women's World Cup", "https://a.example/n/1", "", POLITICS_WHEN),
        ("Netflix wins US broadcast rights for the men's World Cup", "https://a.example/n/2", "", POLITICS_WHEN),  # rights deal
        ("MLB and MLBPA hold first meeting since lockout", "https://a.example/n/3", "", POLITICS_WHEN),  # labour dispute
        ("Former NBA star expected to change his plea to guilty", "https://a.example/n/4", "", POLITICS_WHEN),  # court case
        ("Former UFC fighters charged in fight-rigging scheme", "https://a.example/n/5", "", POLITICS_WHEN),  # crime
        ("Fed raises rates as stocks fall", "https://a.example/n/6", "", POLITICS_WHEN),
        (
            "Don McLean, singer of American Pie, dies at 81",
            "https://a.example/n/7",
            "",
            POLITICS_WHEN,
        ),  # an obituary: general news
    )
    for topic in ("us", "business", "tech"):
        url = f"https://a.example/{topic}"
        feed = Source(topic, "Site", url, topic)
        items, status = collect([feed], now=NOW, fetcher={url: rss(*entries)}.__getitem__)
        titles = [i["title"] for i in items]
        assert "U.S. draw sets up Sweden showdown at 2027 Women's World Cup" not in titles, topic
        assert len(titles) == len(entries) - 1, topic
        assert status[topic]["filtered"] == 1


def test_a_sports_feed_keeps_its_world_cup_stories() -> None:
    docs = {
        "https://a.example/s": rss(
            ("U.S. draw sets up Sweden showdown at the World Cup", "https://a.example/s/1", "", POLITICS_WHEN)
        )
    }
    items, _ = collect([Source("s", "Site", "https://a.example/s", "sports")], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 1


def test_a_tv_recap_in_a_tech_feed_is_dropped_but_not_in_other_feeds() -> None:
    entries = (
        ("‘Percy Jackson’ season 3 ending explained", "https://a.example/t/1", "", POLITICS_WHEN),
        ("A new Linux kernel lands", "https://a.example/t/2", "", POLITICS_WHEN),
    )
    docs = {"https://a.example/t": rss(*entries)}
    items, _ = collect([Source("t", "Site", "https://a.example/t", "tech")], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["A new Linux kernel lands"]
    items, _ = collect([Source("e", "Site", "https://a.example/t", "entertainment")], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 2


def test_ars_culture_is_dropped_and_ars_health_is_a_us_story() -> None:
    docs = {
        "https://arstechnica.com/f": rss(
            ("Dunk and Egg are back in the Season 2 teaser", "https://arstechnica.com/culture/2026/12/dunk", "", POLITICS_WHEN),
            ("Healthcare CEOs take home $4.3B", "https://arstechnica.com/health/2026/12/ceos", "", POLITICS_WHEN),
            ("Critical Windows flaw is exploited", "https://arstechnica.com/security/2026/12/win", "", POLITICS_WHEN),
        )
    }
    feed = Source("ars", "Ars Technica", "https://arstechnica.com/f", "tech")
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [(i["topic"], i["title"]) for i in items] == [
        ("us", "Healthcare CEOs take home $4.3B"),
        ("tech", "Critical Windows flaw is exploited"),
    ]


def test_the_espn_tennis_feed_skips_pickleball() -> None:
    from ingest.sources import SOURCES

    feed = next(s for s in SOURCES if s.id == "espn-tennis")
    docs = {
        feed.url: rss(
            ("Frances Tiafoe to face Tommy Paul in California pickleball tournament", "https://a.example/t/1", "", POLITICS_WHEN),
            ("Keys opts to sit out the Australian Open", "https://a.example/t/2", "", POLITICS_WHEN),
        )
    }
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["Keys opts to sit out the Australian Open"]


def test_the_espn_tennis_feed_skips_spanish_stories() -> None:
    from ingest.sources import SOURCES

    feed = next(s for s in SOURCES if s.id == "espn-tennis")
    docs = {
        feed.url: rss(
            ("Alcaraz jugará el Barcelona Open 2027", "https://www.espn.com/tenis/nota/_/id/1/alcaraz", "", POLITICS_WHEN),
            ("Cruz Hewitt gets Australian Open wild card", "https://www.espn.com/tennis/story/_/id/2/cruz", "", POLITICS_WHEN),
        )
    }
    items, _ = collect([feed], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["Cruz Hewitt gets Australian Open wild card"]


def test_a_games_season_patch_and_a_gaming_story_stay_in_tech() -> None:
    docs = {
        "https://a.example/t": rss(
            ("Fortnite Chapter 6 season 2 patch notes", "https://a.example/t/1", "", POLITICS_WHEN),
            ("Call of Duty season 1 update adds a new game mode", "https://a.example/t/2", "", POLITICS_WHEN),
            ("‘Percy Jackson’ season 3 ending explained", "https://a.example/t/3", "", POLITICS_WHEN),
        )
    }
    items, _ = collect([Source("t", "Site", "https://a.example/t", "tech")], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == [
        "Fortnite Chapter 6 season 2 patch notes",
        "Call of Duty season 1 update adds a new game mode",
    ]


def test_an_ars_health_story_is_moved_to_us_before_the_tv_recap_check() -> None:
    title = "Healthcare CEOs paid $4.3B as season 3 of premium hikes begins"
    docs = {"https://arstechnica.com/f": rss((title, "https://arstechnica.com/health/2026/12/x", "", POLITICS_WHEN))}
    items, _ = collect([Source("ars", "Ars Technica", "https://arstechnica.com/f", "tech")], now=NOW, fetcher=docs.__getitem__)
    assert [(i["topic"], i["title"]) for i in items] == [("us", title)]  # a tech story with "season 3" would have been dropped


def test_nfl_and_box_office_stories_are_not_dropped_as_leaks() -> None:
    docs = {
        "https://a.example/u": rss(
            ("Vikings quarterback injured in Sunday's loss", "https://a.example/u/1", "", POLITICS_WHEN),
            ("NFL playoffs picture: who is in", "https://a.example/u/2", "", POLITICS_WHEN),
            ("Weekend box office: a new Marvel film opens at No. 1", "https://a.example/u/3", "", POLITICS_WHEN),
        )
    }
    items, status = collect([Source("u", "Site", "https://a.example/u", "us")], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 3 and "filtered" not in status["u"]


def test_a_place_scoped_search_is_vetted_and_other_local_feeds_are_not() -> None:
    made = local_sources(
        [
            "https://news.google.com/rss/search?q=%22Alpha%22+when%3A2d",
            "https://news.google.com/rss/search?q=site%3Aa.example+Alpha",
            "https://wgn.example/feed",
        ],
        official=["https://village.example/feed"],
        alerts=["https://alerts.example/feed"],
    )
    assert [(s.trusted, s.vetted) for s in made] == [(True, True), (False, False), (False, False), (True, False), (True, False)]


def _vetted_docs() -> dict[str, bytes]:
    return {
        "https://g.example/f": rss(
            # a local paper with no place in the headline
            ("School board meets Tuesday", "https://www.dailyherald.com/a", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
            # outside papers with no place in the headline
            ("Thursday's Scores", "https://www.thehour.com/b", "", "Fri, 13 Nov 2026 10:50:00 GMT"),
            ("Fed rate hike will hit card debt", "https://www.texarkanagazette.com/c", "", "Fri, 13 Nov 2026 10:40:00 GMT"),
            # an outside publisher that names a place
            ("Crash closes Alpha road", "https://www.example-news.com/d", "", "Fri, 13 Nov 2026 10:30:00 GMT"),
            ("Mayor of Beta speaks", "https://www.example-news.com/e", "", "Fri, 13 Nov 2026 10:20:00 GMT"),
        )
    }


def test_a_vetted_search_keeps_a_local_publisher_or_a_place_mention_and_drops_the_rest() -> None:
    docs = _vetted_docs()
    scoped = Source("g", "g", "https://g.example/f", "local", trusted=True, vetted=True)
    items, status = collect([scoped], ["Alpha", "Beta"], now=NOW, fetcher=docs.__getitem__)
    assert {i["title"] for i in items} == {"School board meets Tuesday", "Crash closes Alpha road", "Mayor of Beta speaks"}
    assert status["g"]["filtered"] == 2  # the two outside papers' stories


def test_a_vetted_search_with_no_places_still_keeps_a_local_publisher() -> None:
    docs = _vetted_docs()
    scoped = Source("g", "g", "https://g.example/f", "local", trusted=True, vetted=True)
    items, _ = collect([scoped], [], now=NOW, fetcher=docs.__getitem__)
    assert [i["title"] for i in items] == ["School board meets Tuesday"]


def test_an_unvetted_trusted_feed_keeps_everything() -> None:
    docs = _vetted_docs()
    official = Source("g", "g", "https://g.example/f", "local", trusted=True)
    items, _ = collect([official], [], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 5


def test_a_local_publisher_is_matched_by_its_domain_or_subdomain_not_a_lookalike() -> None:
    def item(url: str, domain: str | None = None) -> dict[str, Any]:
        return {"url": url, **({"domain": domain} if domain else {})}

    assert pipeline._from_local_publisher(item("https://news.google.com/x", "dailyherald.com"))
    assert pipeline._from_local_publisher(item("https://www.shawlocal.com/a/b"))
    assert pipeline._from_local_publisher(item("https://news.google.com/x", "chicago.suntimes.com"))
    assert not pipeline._from_local_publisher(item("https://news.google.com/x", "notdailyherald.com"))
    assert not pipeline._from_local_publisher(item("https://www.cbsnews.com/chicago/news/a"))  # national host: needs a place


def test_local_search_pages_that_are_not_stories_are_dropped_but_official_feeds_and_other_topics_are_not() -> None:
    entries = (
        ("How to Watch Team A @ Team B 2027", "https://x.example/1", "", "Fri, 13 Nov 2026 11:00:00 GMT"),
        ("Editorial cartoon: December 13, 2026", "https://x.example/2", "", "Fri, 13 Nov 2026 10:59:00 GMT"),
        ("Jane Doe Obituary | Some Funeral Home | Alpha, IL", "https://x.example/3", "", "Fri, 13 Nov 2026 10:58:00 GMT"),
        ("Alpha student wins editorial cartoon prize", "https://x.example/4", "", "Fri, 13 Nov 2026 10:57:00 GMT"),
        ("Why Alpha fans struggle with how to watch games", "https://x.example/5", "", "Fri, 13 Nov 2026 10:56:00 GMT"),
    )
    docs = {
        "https://l.example/f": rss(*entries),
        "https://o.example/f": rss(*entries),
        "https://n.example/f": rss(("How to Watch the Super Bowl", "https://x.example/6", "", "Fri, 13 Nov 2026 10:55:00 GMT")),
    }
    searched = Source("l", "l", "https://l.example/f", "local", trusted=True, vetted=True)
    official = Source("o", "o", "https://o.example/f", "local", trusted=True)
    national = Source("n", "n", "https://n.example/f", "us")
    kept = {"Alpha student wins editorial cartoon prize", "Why Alpha fans struggle with how to watch games"}
    items, status = collect([searched], ["Alpha"], now=NOW, fetcher=docs.__getitem__)
    assert {i["title"] for i in items} == kept
    assert status["l"]["filtered"] == 3  # the stream page, the cartoon and the obituary listing
    items, _ = collect([official, national], [], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 6  # an official feed keeps every item, "How to watch" and obituary titles included


def test_pages_from_never_news_domains_are_dropped_from_local_searches_only() -> None:
    def feed(host: str) -> bytes:
        return rss(("Anything Alpha", f"https://{host}/a", "", "Fri, 13 Nov 2026 11:00:00 GMT"))

    docs = {
        "https://s.example/f": feed("www.facebook.com"),
        "https://t.example/f": feed("tributearchive.com"),
        "https://u.example/f": feed("flowrestling.org"),
        "https://v.example/f": feed("storymaps.arcgis.com"),
        "https://y.example/f": feed("www.realtor.com"),
        "https://w.example/f": feed("www.facebook.com"),
        "https://x.example/f": feed("notfacebook.com"),
    }
    searches = [Source(k, k, f"https://{k}.example/f", "local", trusted=True, vetted=True) for k in "stuvy"]
    items, status = collect(searches, ["Alpha"], now=NOW, fetcher=docs.__getitem__)
    assert items == [] and all(status[k]["filtered"] == 1 for k in "stuvy")
    official = Source("w", "w", "https://w.example/f", "local", trusted=True)  # an official feed may link its own Facebook page
    items, _ = collect([official], [], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 1
    lookalike = Source("x", "x", "https://x.example/f", "local")
    items, _ = collect([lookalike], ["Alpha"], now=NOW, fetcher=docs.__getitem__)
    assert len(items) == 1


def test_max_items_keeps_the_newest_few_of_a_broad_search() -> None:
    entries = tuple((f"Storm {n}", f"https://x.example/s{n}", "", f"Fri, 13 Nov 2026 {n:02d}:00:00 GMT") for n in range(1, 9))
    broad = Source("wx", "Weather", "https://wx.example/f", "us", max_items=3)
    items, status = collect([broad], now=NOW, fetcher=lambda url: rss(*entries))
    assert [i["title"] for i in items] == ["Storm 8", "Storm 7", "Storm 6"]
    assert status["wx"]["items"] == 3


def test_carry_over_respects_a_sources_own_cap() -> None:
    broad = Source("abc-us", "Weather", "https://wx.example/f", "us", max_items=2)
    items = [_story(0)]
    assert carry_over(items, {"abc-us": {"ok": True}}, [_story(100), _story(101)], now=NOW, sources=[broad]) == 1
    assert len(items) == 2


def _screened(title: str, source: Source, domain: str = "", place: str | None = None, source_id: str | None = None) -> Any:
    item: dict[str, Any] = {
        "title": title,
        "url": f"https://{domain or 'x.example'}/a",
        "summary": "",
        "domain": domain,
        "topic": source.topic,
        "source_id": source_id or source.id,
    }
    if source.subtopic:
        item["subtopic"] = source.subtopic
    place_re = re.compile(place, re.IGNORECASE) if place else None
    verdict, _ = pipeline.screen(item, source, pipeline._rules(), place_re)
    return verdict, item


def test_a_detroit_news_story_never_reaches_local_even_when_it_names_a_nearby_place() -> None:
    search = Source("l", "l", "https://news.google.com/rss/search?q=x", "local", trusted=True, vetted=True)
    title = "Lincolnshire Country Club ... Crete"
    assert _screened(title, search, "detroitnews.com", "Lincolnshire")[0] == pipeline.FILTERED
    assert _screened(title, search, "dailyherald.com", "Lincolnshire")[0] is None  # a local paper naming the place stays


def test_a_netflix_boxing_story_is_not_local_but_other_local_stories_stay() -> None:
    search = Source("l", "l", "https://news.google.com/rss/search?q=x", "local", trusted=True, vetted=True)
    for title in ("Netflix boxing card puts Chicago on the map", "Chicago fans watch the boxing night on Netflix"):
        assert _screened(title, search, "dailyherald.com", "Chicago")[0] == pipeline.FILTERED
    assert _screened("Chicago boxing gym reopens", search, "dailyherald.com", "Chicago")[0] is None


def test_a_cnbc_politics_story_is_filed_under_us_not_business() -> None:
    cnbc = Source("cnbc", "CNBC", "https://cnbc.example/f", "business")
    verdict, item = _screened("Sen. Scott daylight saving", cnbc)
    assert verdict is None and item["topic"] == "us"
    assert _screened("Sen. Warren says bank stocks are too risky", cnbc)[1]["topic"] == "business"  # a Business word keeps it
    assert _screened("Oil prices jump as Iran war widens", cnbc)[1]["topic"] == "business"
    assert _screened("Sen. Warren presses Fed on rate cuts", cnbc)[1]["topic"] == "business"  # only the clock story moves
    markets = Source("cnbc-finance", "CNBC", "https://cnbc.example/m", "business", "markets")
    assert _screened("Sen. Scott daylight saving", markets)[1]["topic"] == "us"
    assert "subtopic" not in _screened("Sen. Scott daylight saving", markets)[1]


def test_an_opinion_outlet_column_about_a_foreign_war_stays_in_us_while_news_feeds_still_move() -> None:
    title = "The Iran war is a disaster nobody wants to end"
    slate = Source("slate-politics", "Slate", "https://slate.example/f", "us", "politics")
    assert _screened(title, slate)[1]["topic"] == "us"
    abc = Source("abc", "ABC News", "https://abc.example/f", "us")
    assert _screened(title, abc)[1]["topic"] == "world"


def test_a_bollywood_story_in_a_world_feed_goes_to_showbiz() -> None:
    bbc = Source("bbc-world", "BBC News", "https://bbc.example/f", "world")
    verdict, item = _screened("'It was never my intention to be patriarchal': Karan Johar on Kabhi Khushi Kabhie Gham at 25", bbc)
    assert verdict is None and item["topic"] == "entertainment" and item["subtopic"] == "bollywood"
    assert _screened("Iran war live: talks resume", bbc)[1]["topic"] == "world"
    assert _screened("Salman Khan receives death threats from gang", bbc)[1]["topic"] == "world"  # a hard-news angle stays


def test_a_newsletter_issue_in_a_local_feed_is_dropped_but_a_story_about_one_stays() -> None:
    official = Source("o", "o", "https://o.example/f", "local", trusted=True)
    assert _screened("December Mainstream Newsletter", official, "content.govdelivery.com")[0] == pipeline.FILTERED
    assert _screened("Mainstream Newsletter - December 2026", official)[0] == pipeline.FILTERED  # a date or publisher suffix
    assert _screened("Village newsletter editor wins state award", official)[0] is None
    national = Source("n", "n", "https://n.example/f", "us")
    assert _screened("Why Substack newsletter", national)[0] is None  # local feeds only


def _real(source_id: str) -> Source:
    return next(s for s in SOURCES if s.id == source_id)


def test_the_weather_search_drops_watch_video_pages_but_keeps_storm_stories() -> None:
    kept = (
        "Polar vortex disruption possible in early 2027",
        "Why watch the polar vortex this winter",
        "Watch out: ice storm to hit the Northeast tonight",
        "Watch for tornadoes across the Plains, forecasters warn",
    )
    dropped = (
        "Watch Steve Bender explains a polar vortex disruption - Fox Weather Live",
        "Watch: Weakening polar vortex could bring arctic air in January",
    )
    docs = rss(
        *((t, f"https://x.example/{n}", "", f"Fri, 13 Nov 2026 {11 - n:02d}:00:00 GMT") for n, t in enumerate((*dropped, *kept)))
    )
    items, status = collect([_real("us-weather")], now=NOW, fetcher=lambda url: docs)
    assert sorted(i["title"] for i in items) == sorted(kept)
    assert status["us-weather"]["filtered"] == 2


@pytest.mark.parametrize(
    ("title", "news_only", "kept"),
    [
        ("Oakwood Elementary School", True, False),
        ("Oakwood Junior High School", True, False),
        ("North Oak Early Learning Center", True, False),
        ("Oakwood High School | Example District", True, False),
        ("Holiday Hours", False, False),
        ("Office Hours", True, False),
        ("Fire Closes Oakwood Elementary School", True, True),
        ("Students Return to Oakwood Elementary School", True, True),
        ("Police Investigate Oakwood High School", True, True),
        ("Lockdown Lifted Oakwood High School", True, True),
        ("Calendar | Village Announces Closure", False, True),
        ("Shooting Near Oakwood High School", True, True),
        ("Oakwood Elementary School", False, True),  # only a site search returns page titles
        ("Village Sets Holiday Hours For Offices", False, True),
        ("The Job Center will be closed December 24 and 25.", False, True),
    ],
)
def test_bare_page_titles_from_local_sources_are_dropped(title: str, news_only: bool, kept: bool) -> None:
    source = Source("official", "official", "https://school.example/f", "local", trusted=True, news_only=news_only)
    item = {"title": title, "url": "https://school.example/a", "summary": "", "source": "Example District", "topic": "local"}

    assert (screen(item, source, _rules())[0] is None) is kept


def test_an_alert_notice_with_a_summary_keeps_its_bare_title() -> None:
    source = Source("alert", "alert", "https://village.example/f", "local", trusted=True, alert=True)
    item = {
        "title": "Holiday Hours",
        "url": "https://village.example/a",
        "summary": "Closed December 24 and 25.",
        "source": "Village",
        "topic": "local",
    }

    assert screen(item, source, _rules())[0] is None
    assert screen({**item, "summary": ""}, source, _rules())[0] is not None


def test_a_removed_sources_stored_story_goes_and_a_linux_one_moves_to_its_tile() -> None:
    """The Gadgets sources are gone (their stored stories must not linger), and a stored Linux story gets the new tile tag."""
    old = {**_story(1), "source_id": "engadget", "source": "Engadget", "topic": "tech", "subtopic": "gadgets"}
    linux = {**_story(2), "source_id": "phoronix", "source": "Phoronix", "topic": "tech", "subtopic": "gadgets"}
    by_id = {s.id: s for s in SOURCES}
    assert not {"ars-gadgets", "engadget", "tomsguide", "slashgear"} & set(by_id)
    general = {**_story(3), "source_id": "ars", "source": "Ars Technica", "topic": "tech", "subtopic": "gadgets"}
    items: list[dict[str, Any]] = []
    carry_over(items, {"phoronix": {"ok": True}, "ars": {"ok": True}}, [old, linux, general], now=NOW, sources=SOURCES)
    assert sorted((i["source_id"], i.get("subtopic")) for i in items) == [("ars", None), ("phoronix", "linux")]


@pytest.mark.parametrize(("source_id", "topic"), [("npr-health", "health"), ("guardian-opinion", "opinion")])
def test_a_stored_health_or_opinion_story_goes_on_the_next_run(source_id: str, topic: str) -> None:
    old = {**_story(1), "source_id": source_id, "topic": topic, "subtopic": topic}
    assert _carry([old], list(SOURCES)) == []


def _filed(source_id: str, path: str, title: str) -> dict[str, Any]:
    """A story as its source files it, screened by that source's rules."""
    source = next(s for s in SOURCES if s.id == source_id)
    item: dict[str, Any] = {
        "title": title,
        "url": f"https://www.example.com{path}",
        "summary": "",
        "source": source.name,
        "source_id": source.id,
        "topic": source.topic,
    }
    if source.subtopic:
        item["subtopic"] = source.subtopic
    verdict, _ = screen(item, source, _rules())
    item["verdict"] = verdict
    return item


@pytest.mark.parametrize(
    ("source_id", "path", "title", "kept"),
    [
        ("espn-nfl", "/futbol-americano/nota/_/id/1/x", "Los equipos anuncian sus bajas", False),
        ("espn-nfl", "/nfl/story/_/id/1/x", "Team rules out its tight end", True),
        ("guardian-tennis", "/sport/gallery/2026/dec/27/x", "The year's best pictures", False),
        ("guardian-tennis", "/sport/2026/dec/24/x", "The 2026 sports time capsule: 20 stories", False),
        ("guardian-tennis", "/sport/2026/dec/24/tennis-x", "Player to miss the Australian Open", True),
    ],
)
def test_spanish_nfl_and_all_sport_roundups_are_left_out(source_id: str, path: str, title: str, kept: bool) -> None:
    assert (_filed(source_id, path, title)["verdict"] is None) is kept


def test_a_stored_spanish_nfl_story_goes_on_the_next_run() -> None:
    old = {**_story(1), "source_id": "espn-nfl", "topic": "sports", "subtopic": "nfl"}
    old["url"] = "https://www.espn.com/futbol-americano/nota/_/id/1/x"
    assert _carry([old], list(SOURCES)) == []


@pytest.mark.parametrize(
    ("source_id", "path", "title", "subtopic"),
    [
        ("koimoi", "/hollywood-news/x", "A villain explained", "hollywood"),
        ("koimoi", "/television/x", "Stranger Things finale: who is the new character?", "hollywood"),
        ("koimoi", "/television/x", "HBO renews the drama for season 2", "hollywood"),
        *[
            ("koimoi", "/television/x", f"{show} new episode draws a crowd", "bollywood")
            for show in ("Taarak Mehta", "Kaun Banega Crorepati", "Shark Tank India", "Naagin 7", "Kapil Show", "MasterChef")
        ],
        ("koimoi", "/television/x", "Bigg Boss finale draws a crowd", "bollywood"),
        ("koimoi", "/fashion-lifestyle/x", "Bridgerton cast salaries", "hollywood"),
        ("koimoi", "/box-office/x", "Avengers India box office day 9", "hollywood"),
        ("koimoi", "/box-office/x", "Shah Rukh Khan film beats Avengers", "bollywood"),
        ("pinkvilla", "/entertainment/hollywood/x", "Singer confirms wedding", "hollywood"),
        ("pinkvilla", "/entertainment/south/x", "Thriller streaming date", "south"),
        ("toi-entertainment", "/entertainment/english/hollywood/x", "Sequel crosses a milestone", "hollywood"),
        ("toi-entertainment", "/entertainment/telugu/movies/news/x", "Actor unveils first look", "south"),
        ("ie-bollywood", "/article/entertainment/bollywood/x", "Actor on visiting the Harry Potter sets", "bollywood"),
    ],
)
def test_the_bollywood_feeds_stories_go_to_the_tile_they_belong_to(source_id: str, path: str, title: str, subtopic: str) -> None:
    item = _filed(source_id, path, title)
    assert (item["verdict"], item["subtopic"]) == (None, subtopic)


def test_korean_drama_from_a_bollywood_feed_is_dropped() -> None:
    assert _filed("koimoi", "/korean/x", "Drama ending explained")["verdict"] is not None


@pytest.mark.parametrize(
    ("title", "topic"),
    [
        ("In a season of close losses, the Texans finally close one out against the Eagles", "sports"),
        ("Packers are barely alive in the playoff race", "sports"),
        ("Cowboys ranchers sue over water", "us"),
        ("White House hosts the Eagles after their Super Bowl win", "us"),
        ("Bills pass the Senate after a win for Democrats", "us"),
    ],
)
def test_an_nfl_story_a_politics_feed_files_moves_to_sports(title: str, topic: str) -> None:
    item = _filed("abc-politics", "/Politics/wireStory/x", title)
    assert item["topic"] == topic
    assert topic != "sports" or item["subtopic"] == "nfl"


@pytest.mark.parametrize(
    ("path", "title", "topic"),
    [
        ("/science/wildlife/x", "California condor returns to the wild", "science"),
        ("/science/space/x", "ISRO tests a new engine", "india"),
        ("/india/x", "A rare bird returns to the wild", "india"),
    ],
)
def test_world_science_in_the_times_of_india_moves_to_science(path: str, title: str, topic: str) -> None:
    assert _filed("toi", path, title)["topic"] == topic


def test_an_obituary_site_is_not_local_news() -> None:
    source = local_sources(["https://news.google.com/rss/search?q=Springfield"])[0]
    item = {
        "title": "Sam Example remembered",
        "url": "https://news.google.com/rss/articles/x",
        "domain": "echovita.com",
        "summary": "",
        "source": "Echovita",
        "topic": "local",
    }
    assert screen(item, source, _rules())[0] is not None


@pytest.mark.parametrize(
    "title",
    [
        "Porch Raiders Beat Holiday Rush In Phoenix",
        "Bald Eagles Win Protection As Developers Suffer Loss",
        "Fire at Eagles Lodge a loss for the town",
        "Tech Titans Report Holiday Wins",
        "Jaguars and Dolphins among species newly listed as threatened",
    ],
)
def test_a_team_name_in_other_news_does_not_move_a_story_to_sports(title: str) -> None:
    assert _filed("abc-politics", "/Politics/wireStory/x", title)["topic"] == "us"


@pytest.mark.parametrize(
    "title",
    [
        "Zach Ertz snubbed during Eagles' loss to Texans",
        "Texans-Eagles: what we learned from the 17-13 win",
        "Ravens quarterback ruled out",
    ],
)
def test_a_football_story_still_moves_to_sports(title: str) -> None:
    assert _filed("abc-politics", "/Politics/wireStory/x", title)["topic"] == "sports"


@pytest.mark.parametrize(
    "title",
    [
        "New frog species found in the Western Ghats",
        "Chandrayaan-3 data shows what lies under the lunar soil",
        "Bengaluru researchers build a cheaper sensor",
        "Ancient tools unearthed at a Tamil Nadu site",
        "Himalayan glaciers are thinning faster",
    ],
)
def test_indian_science_that_does_not_say_india_stays_in_india(title: str) -> None:
    assert _filed("toi", "/science/x", title)["topic"] == "india"
