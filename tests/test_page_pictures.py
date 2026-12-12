import time
from datetime import UTC, datetime

import pytest

from ingest import page_pictures
from ingest.feeds import parse_feed
from ingest.page_pictures import add_page_pictures, og_image
from ingest.sources import Source

SOURCE = Source(
    "nfl-com", "NFL.com", "https://www.nfl.com/sitemap-fast-changing.xml", "sports", "nfl", headline_only=True, sitemap=True
)
IMG = "https://static.www.nfl.com/image/upload/t_editorial_landscape_12_desktop/league/abc"


def entry(
    path: str, title: str = "A headline", date: str = "2026-11-15T11:31:08Z", news: bool = True, host: str = "www.nfl.com"
) -> str:
    block = (
        f"<news:news><news:publication><news:name>NFL.com</news:name></news:publication>"
        f"<news:publication_date>{date}</news:publication_date><news:title>{title}</news:title></news:news>"
        if news
        else ""
    )
    return f"<url><loc>https://{host}{path}</loc><lastmod>{date}</lastmod>{block}</url>"


def sitemap(*entries: str) -> bytes:
    ns = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9"'
    return f"<urlset {ns}>{''.join(entries)}</urlset>".encode()


def test_sitemap_gives_headline_stories_of_the_source_host_only() -> None:
    body = sitemap(
        entry("/news/lions-win", "Lions win &amp; how"),
        entry("/news/no-block", news=False),
        entry("/videos/clip", "A video"),
        entry("/news/other-host", host="evil.example.com"),
        entry("/news/no-date", date="not a date"),
        entry("/news/no-title", title=""),
    )
    got = parse_feed(body, SOURCE)
    assert [(i["url"], i["title"], i["summary"], i["subtopic"], i["source_id"]) for i in got] == [
        ("https://www.nfl.com/news/lions-win", "Lions win & how", "", "nfl", "nfl-com")
    ]
    assert got[0]["published"] == "2026-11-15T11:31:08+00:00"
    assert got[0]["domain"] == "nfl.com"
    apex = parse_feed(sitemap(entry("/news/x", host="NFL.com")), SOURCE)  # the apex domain, any case, is still the source's host
    assert [i["url"] for i in apex] == ["https://NFL.com/news/x"]
    assert "_image" not in got[0]


def page(image: str | None, alt: str | None = None, head_end: bool = True) -> bytes:
    meta = (f'<meta property="og:image" content="{image}"/>' if image else "") + (
        f'<meta property="og:image:alt" content="{alt}"/>' if alt else ""
    )
    end = "</head>" if head_end else ""
    late = f'<body><meta property="og:image" content="{IMG}z"/></body>'  # after the head: only read when the head never ends
    return f"<html><head><title>x</title>{meta}{end}{late}</html>".encode()


def test_og_image_takes_a_real_https_photo_from_the_picture_host() -> None:
    assert og_image(page(IMG, "Baker Mayfield tn")) == IMG
    assert og_image(page(IMG)) == IMG


def test_og_image_reads_tags_in_any_case_and_stops_at_the_head() -> None:
    upper = f'<HTML><HEAD><META PROPERTY="OG:IMAGE" CONTENT="{IMG}"/></HEAD><BODY></BODY></HTML>'.encode()
    assert og_image(upper) == IMG
    assert og_image(page(None, "tn")) is None  # an alt with no picture


def test_og_image_skips_the_placeholder_and_anything_untrusted() -> None:
    assert og_image(page(IMG, "fallback-athletic")) is None
    assert og_image(page(None)) is None
    assert og_image(page("http://static.www.nfl.com/a.jpg")) is None
    assert og_image(page("https://evil.example.com/a.jpg")) is None
    assert og_image(b"\xff\xfe not html at all <meta") is None
    assert og_image(page(None, head_end=False)) == IMG + "z"  # no </head>: the page is read as given


NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
FRESH = "2026-11-15T11:00:00+00:00"


def items() -> list[dict]:
    return [
        {"id": "a", "source_id": "nfl-com", "url": "https://www.nfl.com/news/a", "published": FRESH},
        {"id": "b", "source_id": "nfl-com", "url": "https://www.nfl.com/news/b", "published": FRESH},
        {
            "id": "c",
            "source_id": "nfl-com",
            "url": "https://www.nfl.com/news/c",
            "published": FRESH,
            "_image": "https://x.test/own.jpg",
        },
        {"id": "d", "source_id": "espn-nfl", "url": "https://www.espn.com/nfl/story/_/id/1/x", "published": FRESH},
    ]


def test_add_page_pictures_looks_only_at_new_stories_without_a_picture() -> None:
    seen: list[str] = []

    def get(url: str) -> bytes:
        seen.append(url)
        return page(IMG, "tn") if url.endswith("/a") else page(IMG, "fallback-athletic")

    rows = items()
    assert add_page_pictures(rows, {"b": "b.jpg"}, get, NOW) == 1
    # b is already stored, c already has one; d (another publisher) is read too, and names only the placeholder
    assert sorted(seen) == ["https://www.espn.com/nfl/story/_/id/1/x", "https://www.nfl.com/news/a"]
    assert rows[0]["_image"] == IMG and rows[0]["_page"] is True and "_nopic" not in rows[0]
    assert "_image" not in rows[1]
    assert rows[2]["_image"] == "https://x.test/own.jpg"
    assert "_image" not in rows[3] and rows[3]["_nopic"] is True  # read without a usable picture: counted as a miss


def test_a_story_that_missed_twice_is_not_read_again() -> None:
    def get(url: str) -> bytes:
        raise AssertionError(f"must not read {url}")

    rows = [{"id": "a", "source_id": "cbs", "topic": "us", "url": "https://paper.example/a", "published": FRESH}]
    assert add_page_pictures(rows, None, get, NOW, misses={"a": page_pictures.MAX_TRIES}) == 0
    assert "_nopic" not in rows[0]


def test_a_page_that_cannot_be_read_counts_as_a_miss() -> None:
    def boom(_url: str) -> bytes:
        raise OSError("403")

    rows = [{"id": "a", "source_id": "cbs", "topic": "us", "url": "https://paper.example/a", "published": FRESH}]
    assert add_page_pictures(rows, None, boom, NOW, misses={"a": 1}) == 0
    assert rows[0]["_nopic"] is True


def test_og_image_from_any_host_skips_a_generic_site_picture() -> None:
    for name in ("logo.png", "site-default-1200.jpg", "placeholder.webp", "Fallback.jpg"):
        assert og_image(page(f"https://cdn.paper.example/img/{name}"), any_host=True) is None
    assert og_image(page("https://cdn.paper.example/logo/story.jpg"), any_host=True) == "https://cdn.paper.example/logo/story.jpg"
    real = "https://cdn.paper.example/img/defaulted-loans.jpg"  # a word that merely starts like one
    assert og_image(page(real), any_host=True) == real


def test_add_page_pictures_is_fail_soft_and_capped() -> None:
    def boom(_url: str) -> bytes:
        raise OSError("down")

    rows = items()
    assert add_page_pictures(rows, None, boom, NOW) == 0
    assert add_page_pictures([{"id": "d", "source_id": "espn-nfl", "url": "u"}], None, boom) == 0  # nothing wanted: no request
    many = [{"id": str(n), "source_id": "nfl-com", "url": f"https://www.nfl.com/news/{n}", "published": FRESH} for n in range(20)]
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return page(IMG, "tn")

    assert add_page_pictures(many, None, get, NOW) == 8
    assert len(calls) == 8


def test_add_page_pictures_skips_old_stories_and_gives_up_on_a_stalled_page(monkeypatch) -> None:
    old = {"id": "o", "source_id": "nfl-com", "url": "https://www.nfl.com/news/o", "published": "2026-11-14T11:00:00+00:00"}
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return page(IMG, "tn")

    assert add_page_pictures([old], None, get, NOW) == 0
    assert calls == []  # a day old: not looked at

    monkeypatch.setattr(page_pictures, "RUN_BUDGET_SECONDS", 0.05)

    def slow(_url: str) -> bytes:
        time.sleep(0.5)
        return page(IMG, "tn")

    fresh = {"id": "n", "source_id": "nfl-com", "url": "https://www.nfl.com/news/n", "published": FRESH}
    assert add_page_pictures([fresh], None, slow, NOW) == 0
    assert "_image" not in fresh


def local(item_id: str, url: str, topic: str = "local") -> dict:
    return {"id": item_id, "source_id": "local-0", "topic": topic, "url": url, "published": FRESH}


def test_og_image_any_host_accepts_a_local_publishers_https_picture_only() -> None:
    assert og_image(page("https://cdn.paper.example/a.jpg"), any_host=True) == "https://cdn.paper.example/a.jpg"
    assert og_image(page("http://cdn.paper.example/a.jpg"), any_host=True) is None
    assert og_image(page("https://cdn.paper.example/a.jpg")) is None  # NFL.com stories stay on their own host


def test_add_page_pictures_reaches_local_stories_that_link_to_the_publisher(monkeypatch) -> None:
    seen: list[str] = []

    def get(url: str) -> bytes:
        seen.append(url)
        return page(f"https://cdn.paper.example/{url.rsplit('/', 1)[-1]}.jpg")

    rows = [
        local("l1", "https://paper.example/story-1"),
        local("l2", "https://news.google.com/rss/articles/CBM1"),  # a redirect, not the publisher's page
        local("l3", "https://paper.example/story-3", topic="us"),  # another publisher's story: read the same way
        local("l4", "https://paper.example/story-4"),
    ]
    assert add_page_pictures(rows, {"l4": "l4.jpg"}, get, NOW) == 2
    assert sorted(seen) == ["https://paper.example/story-1", "https://paper.example/story-3"]
    assert rows[0]["_image"] == "https://cdn.paper.example/story-1.jpg"
    assert rows[2]["_image"] == "https://cdn.paper.example/story-3.jpg"
    assert "_image" not in rows[1] and "_image" not in rows[3]


def test_add_page_pictures_drops_a_picture_shared_by_several_local_stories_and_takes_newest_first() -> None:
    logo = "https://cdn.paper.example/logo.png"
    rows = [local(f"s{n}", f"https://paper.example/{n}") for n in range(3)]
    rows[0]["published"] = "2026-11-15T10:00:00+00:00"  # oldest
    rows[2]["published"] = "2026-11-15T11:30:00+00:00"
    seen: list[str] = []

    def get(url: str) -> bytes:
        seen.append(url)
        return page(logo if not url.endswith("/2") else "https://cdn.paper.example/own.jpg")

    assert add_page_pictures(rows, None, get, NOW) == 1  # s0 and s1 share the logo: dropped
    assert seen[0].endswith("/2") or "/2" in "".join(seen)
    assert rows[2]["_image"].endswith("own.jpg")
    assert "_image" not in rows[0]
    assert "_image" not in rows[1]


def test_nfl_story_is_never_fetched_twice_even_if_marked_local() -> None:
    both = {**local("x", "https://www.nfl.com/news/x"), "source_id": "nfl-com"}
    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return page(IMG, "tn")

    assert add_page_pictures([both], None, get, NOW) == 1
    assert len(calls) == 1


def test_a_story_not_on_screen_is_not_read() -> None:
    seen: list[str] = []

    def get(url: str) -> bytes:
        seen.append(url)
        return page(IMG, "tn")

    rows = items()
    assert add_page_pictures(rows, None, get, NOW, only={"a"}) == 1
    assert seen == ["https://www.nfl.com/news/a"] and "_nopic" not in rows[3]


@pytest.mark.parametrize(
    "name",
    [
        "apple-touch-icon.png",
        "site-favicon.png",
        "favicon.ico",
        "icon.png",
        "avatar.jpg",
        "sprite.png",
        "logo.png",
        "default.jpg",
    ],
)
def test_a_sites_stand_in_picture_is_not_the_story_picture(name: str) -> None:
    assert og_image(page(f"https://news.example/assets/{name}"), any_host=True) is None


@pytest.mark.parametrize(
    "name",
    ["iconic-skyline.jpg", "avatar-fire-and-ash-review.jpg", "garfield-animated-icon.jpg", "sprite-recall.jpg", "story-123.jpg"],
)
def test_a_picture_whose_name_only_contains_those_words_is_kept(name: str) -> None:
    url = f"https://news.example/assets/{name}"
    assert og_image(page(url), any_host=True) == url
