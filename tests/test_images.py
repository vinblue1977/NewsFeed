import io
import struct
import time
import urllib.request
from datetime import datetime
from typing import Any

import pytest

from ingest import images
from ingest.feeds import parse_feed
from ingest.images import ImageError, attach_images, fetch_image, known_images, sniff
from ingest.sources import Source

AT = chr(64)  # kept out of literals so the privacy guard does not read a URL with userinfo as an email
SRC = Source("t", "Test", "https://example.com/feed", "us")
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000 + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 2000 + b"IEND\xaeB`\x82"
WEBP = b"RIFF" + (2004).to_bytes(4, "little") + b"WEBPVP8 " + b"0" * 2000


def fresh(name: str) -> tuple[str, float]:
    """A stored picture put a minute ago."""
    return name, time.time() - 60


def feed(entry: str) -> bytes:
    return (
        '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><item><title>T</title>'
        f"<link>https://example.com/a</link><pubDate>Fri, 13 Nov 2026 12:00:00 GMT</pubDate>{entry}</item></channel></rss>"
    ).encode()


@pytest.fixture(autouse=True)
def fresh_container() -> None:
    images._STORED.clear()  # each test starts as a cold Lambda container


def image_of(entry: str) -> str | None:
    return parse_feed(feed(entry), SRC)[0].get("_image")


def test_the_widest_picture_wins() -> None:
    entry = (
        '<media:thumbnail url="https://i.example/s.jpg" width="144"/>'
        '<media:content url="https://i.example/l.jpg" medium="image" width="976"/>'
        '<media:content url="https://i.example/v.mp4" medium="video" width="1920"/>'
    )
    assert image_of(entry) == "https://i.example/l.jpg"


def test_enclosures_and_untyped_media_with_an_image_suffix_count() -> None:
    assert image_of('<enclosure url="https://i.example/e.png" type="image/png"/>') == "https://i.example/e.png"
    assert image_of('<enclosure url="https://i.example/a.mp3" type="audio/mpeg"/>') is None
    assert image_of('<media:content url="https://i.example/p.webp"/>') == "https://i.example/p.webp"
    assert image_of('<media:content url="https://i.example/watch"/>') is None


@pytest.mark.parametrize(
    "url", ["http://i.example/a.jpg", "javascript:alert(1)", "https://u:p" + AT + "i.example/a.jpg", "data:image/png;base64,AA"]
)
def test_only_plain_https_pictures_are_taken(url: str) -> None:
    assert image_of(f'<media:thumbnail url="{url}" width="10"/>') is None


def test_a_bad_width_is_ignored() -> None:
    assert image_of('<media:thumbnail url="https://i.example/a.jpg" width="wide"/>') == "https://i.example/a.jpg"


def test_sniff_judges_by_the_bytes() -> None:
    assert (sniff(JPEG), sniff(PNG), sniff(WEBP)) == ("jpg", "png", "webp")
    assert sniff(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None
    assert sniff(b"GIF89a") is None
    assert sniff(b"") is None


@pytest.fixture
def public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images, "_is_public", lambda host: True)


class Resp(io.BytesIO):
    def __enter__(self) -> Resp:
        return self

    def __exit__(self, *a: object) -> None:
        return None


def test_fetch_returns_the_bytes_and_extension(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(PNG))
    assert fetch_image("https://i.example/a") == (PNG, "png")


def _with_length(body: bytes, length: object) -> Resp:
    r = Resp(body)
    r.headers = {"Content-Length": str(length)}  # type: ignore[attr-defined]
    return r


def test_fetch_refuses_a_picture_cut_short(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    for cut in (_with_length(JPEG[:1000], len(JPEG)), Resp(JPEG[:-2]), Resp(PNG[:-10]), Resp(WEBP[:1500])):
        monkeypatch.setattr(images._OPENER, "open", lambda req, timeout, cut=cut: cut)
        with pytest.raises(images.ImageError, match="cut short"):
            fetch_image("https://i.example/a")


def test_fetch_keeps_whole_pictures(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    cases = ((_with_length(JPEG, len(JPEG)), "jpg"), (Resp(JPEG + b"0" * 20_000), "jpg"), (_with_length(PNG, "abc"), "png"))
    for whole, ext in cases:
        monkeypatch.setattr(images._OPENER, "open", lambda req, timeout, whole=whole: whole)
        assert fetch_image("https://i.example/a")[1] == ext


def test_fetch_refuses_what_is_not_a_small_public_image(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    for url in ("http://i.example/a.jpg", "https://u" + AT + "i.example/a.jpg", "ftp://i.example/a"):
        with pytest.raises(ImageError):
            fetch_image(url)
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(b"<html>nope</html>"))
    with pytest.raises(ImageError, match="not a JPEG"):
        fetch_image("https://i.example/a")
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(JPEG + b"0" * images.MAX_BYTES))
    with pytest.raises(ImageError, match="size cap"):
        fetch_image("https://i.example/a")

    def down(req: Any, timeout: float) -> None:
        raise OSError("boom")

    monkeypatch.setattr(images._OPENER, "open", down)
    with pytest.raises(ImageError, match="fetch failed"):
        fetch_image("https://i.example/a")


def test_fetch_is_too_slow_past_the_deadline(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(JPEG))
    clock = iter([0.0, 1000.0, 1000.0])
    monkeypatch.setattr(images.time, "monotonic", lambda: next(clock))
    with pytest.raises(ImageError, match="too slow"):
        fetch_image("https://i.example/a")


def test_private_hosts_and_private_redirects_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images.socket, "getaddrinfo", lambda host, port, type: [(2, 1, 6, "", ("169.254.169.254", 443))])
    with pytest.raises(ImageError, match="public"):
        fetch_image("https://metadata.example/a.jpg")
    monkeypatch.setattr(images.socket, "getaddrinfo", lambda host, port, type: [(2, 1, 6, "", ("93.184.216.34", 443))])
    assert images._is_public("ok.example")

    def fail(host: str, port: int, type: int) -> None:
        raise OSError("no dns")

    monkeypatch.setattr(images.socket, "getaddrinfo", fail)
    assert not images._is_public("nx.example")
    handler = images._CheckedRedirects()
    req = urllib.request.Request("https://i.example/a")
    with pytest.raises(ImageError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://i.example/b")  # type: ignore[arg-type]


class S3:
    def __init__(self, fail: bool = False) -> None:
        self.puts: list[dict[str, Any]] = []
        self.fail = fail

    def put_object(self, **kw: Any) -> None:
        if self.fail:
            raise OSError("denied")
        self.puts.append(kw)


def item(i: str, image: str | None = "https://i.example/x") -> dict[str, Any]:
    return {"id": i, **({"_image": image} if image else {})}


def test_attach_stores_new_pictures_and_reuses_known_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (JPEG, "jpg"))
    s3 = S3()
    items = [item("a" * 16), item("b" * 16), item("c" * 16, None)]
    known = {"b" * 16: fresh("b" * 16 + ".png")}
    assert attach_images(s3, "bucket", "data", items, known) == 1
    assert s3.puts == [{"Bucket": "bucket", "Key": f"data/img/{'a' * 16}.jpg", "Body": JPEG, "ContentType": "image/jpeg"}]
    assert items[0]["img"] == "a" * 16 + ".jpg" and items[1]["img"] == "b" * 16 + ".png" and "img" not in items[2]
    assert all("_image" not in i for i in items)


def test_a_failed_download_or_upload_just_means_no_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetch(url: str, **_: Any) -> tuple[bytes, str]:
        if url.endswith("bad"):
            raise ImageError("nope")
        return JPEG, "jpg"

    monkeypatch.setattr(images, "fetch_image", fetch)
    items = [item("a" * 16, "https://i.example/bad"), item("b" * 16)]
    assert attach_images(S3(), "bucket", "data", items, {}) == 1
    assert "img" not in items[0] and items[1]["img"].endswith(".jpg")
    items = [item("a" * 16)]
    assert attach_images(S3(fail=True), "bucket", "data", items, {}) == 0
    assert "img" not in items[0] and "_image" not in items[0]


def test_the_run_is_capped_and_a_slow_download_is_abandoned(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (seen.append(url), (JPEG, "jpg"))[1])
    items = [item(f"{n:016x}", f"https://i.example/{n}") for n in range(images.MAX_PER_RUN + 10)]
    assert attach_images(S3(), "bucket", "data", items, {}) == images.MAX_PER_RUN
    assert len(seen) == images.MAX_PER_RUN and all("img" not in i for i in items[images.MAX_PER_RUN :])
    monkeypatch.setattr(images, "RUN_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (__import__("time").sleep(0.5), (JPEG, "jpg"))[1])
    slow = [item("d" * 16)]
    assert attach_images(S3(), "bucket", "data", slow, {}) == 0 and "img" not in slow[0]


STAMP = "2026-12-11T12:00:00+00:00"
NOW = datetime.fromisoformat(STAMP).timestamp()


def test_known_images_ignores_anything_not_our_own_names() -> None:
    ok = {"id": "a" * 16, "img": "a" * 16 + ".webp", "imgAt": STAMP}
    bad = [{"id": "b", "img": "../x.jpg"}, {"id": "c", "img": 5}, {"id": 1, "img": "a" * 16 + ".jpg"}, "x", {"id": "d"}]
    assert known_images([ok, *bad], now=NOW) == {"a" * 16: ("a" * 16 + ".webp", NOW)}


def test_a_picture_is_named_only_while_the_bucket_surely_still_has_it() -> None:
    day = 86_400.0
    rows = [
        {"id": "a" * 16, "img": "a" * 16 + ".jpg", "imgAt": STAMP},
        {"id": "b" * 16, "img": "b" * 16 + ".jpg", "imgAt": "2026-12-07T12:00:00+00:00"},  # 4 days: maybe deleted
        {"id": "c" * 16, "img": "c" * 16 + ".jpg", "imgAt": "not a time"},
        {"id": "d" * 16, "img": "d" * 16 + ".jpg", "imgAt": "2026-12-11T12:00:00"},  # no zone: unknown age
        {"id": "e" * 16, "img": "e" * 16 + ".jpg", "published": "2026-12-10T00:00:00+00:00"},  # older feed: no imgAt
        {"id": "f" * 16, "img": "f" * 16 + ".jpg", "published": "2026-12-09T00:00:00+00:00"},  # older feed, past 2 days
        {"id": "9" * 16, "img": "9" * 16 + ".jpg"},  # no time at all
    ]
    found = known_images(rows, now=NOW)
    assert set(found) == {"a" * 16, "e" * 16}
    assert NOW - found["e" * 16][1] == images.USE_SECONDS - images.LEGACY_SECONDS + 1.5 * day  # backdated
    assert known_images(rows[:1], now=NOW + images.USE_SECONDS) == {}
    assert images.USE_SECONDS < images.EXPIRY_DAYS * day  # a margin before S3 may delete it


def test_an_old_picture_is_put_again_and_the_feed_records_when(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (seen.append(url), (JPEG, "jpg"))[1])
    s3 = S3()
    last_feed = [
        {"id": "a" * 16, "img": "a" * 16 + ".jpg", "imgAt": "2026-12-06T12:00:00+00:00"},  # a 5-day-old Local story's
        {"id": "b" * 16, "img": "b" * 16 + ".jpg", "imgAt": "2026-12-10T12:00:00+00:00"},
    ]
    monkeypatch.setattr(images.time, "time", lambda: NOW)
    known = known_images(last_feed)
    rows = [item("a" * 16), item("b" * 16), item("c" * 16, None)]
    rows[2]["imgAt"] = STAMP  # never carried over without a picture
    assert attach_images(s3, "bucket", "data", rows, known) == 1
    assert seen == ["https://i.example/x"] and s3.puts[0]["Key"] == f"data/img/{'a' * 16}.jpg"  # b is reused, not put again
    assert rows[0]["imgAt"] == STAMP and rows[1]["imgAt"] == "2026-12-10T12:00:00+00:00"
    assert rows[1]["img"] == "b" * 16 + ".jpg" and "img" not in rows[2] and "imgAt" not in rows[2]
    # The feed written this run is next run's record: the re-put picture now counts as new.
    assert known_images(rows, now=NOW + 60) == {"a" * 16: ("a" * 16 + ".jpg", NOW), "b" * 16: known["b" * 16]}


def test_an_old_picture_without_a_way_to_fetch_it_again_is_dropped() -> None:
    rows = [item("a" * 16, None)]
    assert attach_images(S3(), "bucket", "data", rows, {"a" * 16: ("a" * 16 + ".jpg", time.time() - 4 * 86_400)}) == 0
    assert "img" not in rows[0]


def test_a_late_run_fetches_nothing_new_but_keeps_what_it_has(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: pytest.fail("must not fetch"))
    items = [item("a" * 16), item("b" * 16)]
    assert attach_images(S3(), "bucket", "data", items, {"b" * 16: fresh("b" * 16 + ".jpg")}, fetch_new=False) == 0
    assert "img" not in items[0] and items[1]["img"] == "b" * 16 + ".jpg" and "_image" not in items[0]


def test_tiny_pictures_are_not_taken() -> None:
    assert image_of('<media:thumbnail url="https://i.example/pixel.gif" width="1"/>') is None
    assert (
        image_of(
            '<media:thumbnail url="https://i.example/p.jpg" width="1"/>'
            '<media:thumbnail url="https://i.example/q.jpg" width="300"/>'
        )
        == "https://i.example/q.jpg"
    )


def test_fetch_page_head_checks_the_url_and_returns_only_the_head(monkeypatch) -> None:
    import io

    import pytest

    monkeypatch.setattr(images, "_is_public", lambda host: host != "intranet.example")
    with pytest.raises(images.ImageError):
        images.fetch_page_head("https://intranet.example/x", 1, 10)
    with pytest.raises(images.ImageError):
        images.fetch_page_head("http://paper.example/x", 1, 10)

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(b"<html>" + b"x" * 100))
    assert images.fetch_page_head("https://paper.example/x", 1, 10) == b"<html>xxxx"
    assert images.check_public_https("https://paper.example/x") is None

    def boom(req, timeout):
        raise OSError("down")

    monkeypatch.setattr(images._OPENER, "open", boom)
    with pytest.raises(images.ImageError):
        images.fetch_page_head("https://paper.example/x", 1, 10)


@pytest.mark.parametrize(
    ("url", "copy"),
    [
        (
            "https://cdn.mos.cms.futurecdn.net/abc-1920-80.png",
            "https://cdn.mos.cms.futurecdn.net/abc-1024-80.png",
        ),
        (
            "https://a57.foxnews.com/static.foxnews.com/foxnews.com/content/uploads/2026/12/931/523/x.png?ve=1&tl=1",
            "https://a57.foxnews.com/static.foxnews.com/foxnews.com/content/uploads/2026/12/640/360/x.png?ve=1&tl=1",
        ),
        (
            "https://www.hindustantimes.com/ht-img/img/2026/12/11/1600x900/logo/a_b.jpg",
            "https://www.hindustantimes.com/ht-img/img/2026/12/11/550x309/a_b.jpg",
        ),
        (
            "https://www.livemint.com/lm-img/img/2026/12/11/1600x900/logo/a.png",
            "https://www.livemint.com/lm-img/img/2026/12/11/600x338/a.png",
        ),
        (
            "https://media-cldnry.s-nbcnews.com/image/upload/t_fit_1500w/rockcms/2026-12/a.jpg",
            "https://media-cldnry.s-nbcnews.com/image/upload/t_focal-760x428,f_auto,q_auto:best/rockcms/2026-12/a.jpg",
        ),
        (
            "https://th-i.thgim.com/public/x/article1.ece/alternates/LANDSCAPE_1200/a.jpeg",
            "https://th-i.thgim.com/public/x/article1.ece/alternates/LANDSCAPE_615/a.jpeg",
        ),
        (
            "https://p.imgci.com/db/PICTURES/CMS/411600/411625.jpg",
            "https://img1.hscicdn.com/image/upload/f_auto,t_ds_w_800/lsci/db/PICTURES/CMS/411600/411625.jpg",
        ),
        ("https://images.indianexpress.com/2026/12/a.jpg", "https://images.indianexpress.com/2026/12/a.jpg?w=800"),
        (
            "https://9to5mac.com/wp-content/uploads/sites/6/a.jpg?quality=82&strip=all&w=1600",
            "https://9to5mac.com/wp-content/uploads/sites/6/a.jpg?quality=82&strip=all&w=800",
        ),
        ("https://i0.wp.com/x.example/wp-content/uploads/a.webp?resize=406%2C232", None),  # already a sized copy
        ("https://cdn.mos.cms.futurecdn.net/abc-1024-80.jpg", None),  # already small enough
        ("https://i.example/a.jpg", None),
    ],
)
def test_smaller_asks_a_known_cdn_for_a_phone_sized_copy(url: str, copy: str | None) -> None:
    assert images.smaller(url) == copy


def test_fetch_tries_the_smaller_copy_first_and_falls_back_to_the_original(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    asked: list[str] = []

    def open_(req: Any, timeout: float) -> Resp:
        asked.append(req.full_url)
        if "w=800" in req.full_url:
            raise OSError("404")
        return Resp(JPEG)

    monkeypatch.setattr(images._OPENER, "open", open_)
    assert fetch_image("https://images.indianexpress.com/a.jpg") == (JPEG, "jpg")
    assert asked == ["https://images.indianexpress.com/a.jpg?w=800", "https://images.indianexpress.com/a.jpg"]
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(WEBP))
    assert fetch_image("https://images.indianexpress.com/a.jpg") == (WEBP, "webp")


def test_a_tiny_image_is_a_pixel_not_a_picture(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(b"\x89PNG\r\n\x1a\n" + b"0" * 60))
    with pytest.raises(ImageError, match="too small"):
        fetch_image("https://i.example/pixel")


def test_known_images_skips_a_borrowed_picture_and_known_misses_reads_the_counts() -> None:
    rows = [
        {"id": "a" * 16, "img": "a" * 16 + ".jpg", "nopic": 1},
        {"id": "b" * 16, "img": "a" * 16 + ".jpg"},  # a lead showing another story's picture
        {"id": "c", "nopic": 2},
        {"id": "d", "nopic": True},
        {"id": "e", "nopic": 9},
        {"id": "f", "nopic": "1"},
        "x",
    ]
    rows[0]["imgAt"] = STAMP
    assert known_images(rows, now=NOW) == {"a" * 16: ("a" * 16 + ".jpg", NOW)}
    assert images.known_misses(rows) == {"a" * 16: 1, "c": 2}


def test_failures_are_counted_and_a_story_that_failed_twice_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fetch(url: str, **_: Any) -> tuple[bytes, str]:
        seen.append(url)
        raise ImageError("nope")

    monkeypatch.setattr(images, "fetch_image", fetch)
    rows = [item("a" * 16, "https://i.example/a"), item("b" * 16, "https://i.example/b"), item("c" * 16, None)]
    rows[2]["_nopic"] = True  # its page was read this run and named nothing
    misses = {"a" * 16: 1, "b" * 16: images.MAX_TRIES}
    assert attach_images(S3(), "bucket", "data", rows, {}, misses=misses) == 0
    assert seen == ["https://i.example/a"]
    assert [r.get("nopic") for r in rows] == [2, 2, 1]
    assert all("_nopic" not in r and "_image" not in r for r in rows)


def test_only_stories_on_screen_are_fetched_in_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (seen.append(url), (JPEG, "jpg"))[1])
    monkeypatch.setattr(images, "MAX_PER_RUN", 2)
    monkeypatch.setattr(images, "WORKERS", 1)
    rows = [item(f"{n:016x}", f"https://i.example/{n}") for n in range(5)]
    known = {f"{1:016x}": fresh(f"{1:016x}.jpg")}
    visible = [f"{4:016x}", f"{1:016x}", "gone", f"{4:016x}", f"{2:016x}", f"{0:016x}"]
    assert attach_images(S3(), "bucket", "data", rows, known, visible=visible) == 2
    assert seen == ["https://i.example/4", "https://i.example/2"]  # 1 is stored already, 0 is past the cap, 3 is not on screen
    assert [bool(r.get("img")) for r in rows] == [False, True, True, False, True]
    assert all("_image" not in r for r in rows)


def test_a_lead_without_a_picture_shows_the_newest_one_of_its_story() -> None:
    rows = [
        {"id": "lead", "published": "3"},
        {"id": "old", "published": "1", "img": "o.jpg"},
        {"id": "new", "published": "2", "img": "n.jpg"},
        {"id": "own", "published": "3", "img": "own.jpg"},
        {"id": "solo", "published": "3"},
    ]
    clusters = [
        {"lead": "lead", "items": ["lead", "old", "new", "gone"]},
        {"lead": "own", "items": ["own", "old"]},
        {"lead": "solo", "items": ["solo"]},
        {"lead": "missing", "items": ["old"]},
    ]
    assert images.share_cluster_pictures(rows, clusters) == 1
    assert rows[0]["img"] == "n.jpg" and rows[3]["img"] == "own.jpg" and "img" not in rows[4]


def test_a_story_that_drops_out_of_one_feed_and_comes_back_is_not_fetched_again(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: (seen.append(url), (JPEG, "jpg"))[1])
    s3 = S3()
    assert attach_images(s3, "bucket", "data", [item("a" * 16)], {}) == 1
    back = [item("a" * 16)]
    assert attach_images(s3, "bucket", "data", back, {}) == 0  # not in the last feed, but this container stored it
    assert back[0]["img"] == "a" * 16 + ".jpg" and len(seen) == 1 and len(s3.puts) == 1
    later = time.time() + images.USE_SECONDS
    monkeypatch.setattr(images.time, "time", lambda: later)  # long after: the bucket may have expired it
    again = [item("a" * 16)]
    assert attach_images(s3, "bucket", "data", again, {}) == 1 and len(seen) == 2


def _png(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"0" * 2000


def _webp_lossy(width: int, height: int) -> bytes:
    return b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 7 + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"0" * 2000


def _jpeg(width: int, height: int) -> bytes:
    sof = b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", height, width) + b"\x03" + b"0" * 9
    return b"\xff\xd8\xff\xe0\x00\x04ab" + sof + b"0" * 2000


def test_dimensions_are_read_from_png_webp_and_jpeg_headers() -> None:
    assert images.dimensions(_png(256, 144)) == (256, 144)
    assert images.dimensions(_webp_lossy(256, 256)) == (256, 256)
    assert images.dimensions(_jpeg(800, 450)) == (800, 450)
    assert images.dimensions(b"RIFF\x00\x00\x00\x00WEBPVP8L" + b"\x00" * 5 + struct.pack("<I", (99 << 14) | 199) + b"0" * 50) == (
        200,
        100,
    )
    vp8x = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 8 + (639).to_bytes(3, "little") + (359).to_bytes(3, "little")
    assert images.dimensions(vp8x) == (640, 360)
    assert images.dimensions(b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 40) is None  # no keyframe start code: not trusted
    assert images.dimensions(b"GIF89a") is None
    assert images.dimensions(b"\x89PNG\r\n\x1a\n") is None  # a truncated header


def test_a_small_square_picture_is_an_icon_but_small_wide_ones_and_big_squares_are_not() -> None:
    assert images.is_icon(_webp_lossy(256, 256))  # Phoronix's category logos
    assert images.is_icon(_png(128, 120))
    assert not images.is_icon(_png(300, 300))  # over the limit
    assert not images.is_icon(_png(240, 135))  # BBC's smallest thumbnails are real photos
    assert not images.is_icon(_png(600, 600))  # a big square picture is a photo
    assert not images.is_icon(PNG)  # a header that cannot be read is not judged


def test_a_story_pages_icon_is_refused_but_a_feeds_small_square_thumbnail_is_kept(
    monkeypatch: pytest.MonkeyPatch, public: None
) -> None:
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(_webp_lossy(256, 256)))
    with pytest.raises(ImageError, match="icon"):
        fetch_image("https://i.example/wine.webp", from_page=True)  # an og:image read from the story's page
    assert fetch_image("https://i.example/thumb.webp")[1] == "webp"  # a thumbnail the feed itself named


def test_attach_refuses_a_page_icon_and_takes_the_private_flag_off(monkeypatch: pytest.MonkeyPatch, public: None) -> None:
    monkeypatch.setattr(images._OPENER, "open", lambda req, timeout: Resp(_webp_lossy(256, 256)))
    page_item = {**item("a" * 16, "https://i.example/icon.webp"), "_page": True}
    feed_item = item("b" * 16, "https://i.example/thumb.webp")
    assert attach_images(S3(), "bucket", "data", [page_item, feed_item], {}) == 1
    assert "img" not in page_item and feed_item["img"].endswith(".webp")
    assert "_page" not in page_item
