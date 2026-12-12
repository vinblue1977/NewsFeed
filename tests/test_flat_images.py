"""is_flat and the imgFlat flag: a logo or a screenshot on white is told apart from a photo, at ingest, so the app never opens
a story with one as a big card. Every picture here is generated in the test."""

import io
import random
import struct
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ingest import images
from ingest.images import attach_images, is_flat, known_flat, share_cluster_pictures


@pytest.fixture(autouse=True)
def cold_container() -> None:
    images._STORED.clear()
    images._FLAT.clear()
    images._FLAT_TRIES.clear()


def encode(picture: Image.Image, fmt: str, **options: Any) -> bytes:
    out = io.BytesIO()
    picture.save(out, fmt, **options)
    return out.getvalue()


def white_page(size: tuple[int, int] = (640, 360)) -> Image.Image:
    """A screenshot: a white page with a few lines of dark text."""
    page = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(page)
    for row in range(5):
        draw.rectangle((20, 20 + row * 30, 20 + 200 + row * 40, 32 + row * 30), fill=(40, 40, 40))
    return page


def noise_photo(size: tuple[int, int] = (320, 180)) -> Image.Image:
    rng = random.Random(7)  # noqa: S311  (a repeatable test picture, nothing to do with security)
    return Image.frombytes("RGB", size, bytes(rng.randrange(256) for _ in range(size[0] * size[1] * 3)))


def light_wall_photo(size: tuple[int, int] = (640, 360)) -> Image.Image:
    """A person in front of a pale wall that shades from grey to white: bright, but spread over several colours."""
    wall = Image.new("RGB", size)
    pixels = wall.load()
    assert pixels is not None
    for x in range(size[0]):
        shade = 170 + int(85 * x / size[0])
        for y in range(size[1]):
            pixels[x, y] = (shade, shade, shade)
    ImageDraw.Draw(wall).ellipse((220, 40, 420, 340), fill=(120, 70, 50))
    return wall


@pytest.mark.parametrize(("fmt", "options"), [("PNG", {}), ("JPEG", {"quality": 85}), ("WEBP", {"quality": 80})])
def test_a_screenshot_or_logo_on_white_is_flat(fmt: str, options: dict[str, Any]) -> None:
    assert is_flat(encode(white_page(), fmt, **options))


@pytest.mark.parametrize(("fmt", "options"), [("PNG", {}), ("JPEG", {"quality": 85}), ("WEBP", {"quality": 80})])
def test_a_photo_is_not_flat(fmt: str, options: dict[str, Any]) -> None:
    assert not is_flat(encode(noise_photo(), fmt, **options))
    assert not is_flat(encode(light_wall_photo(), fmt, **options))  # bright, but not one flat colour


def test_a_dark_flat_picture_is_not_flat() -> None:
    assert not is_flat(encode(Image.new("RGB", (640, 360), (10, 10, 12)), "PNG"))  # the glare is the white ones


def test_an_icon_sized_square_is_flat_but_a_small_wide_thumbnail_is_not() -> None:
    assert is_flat(encode(noise_photo((200, 200)), "PNG"))  # is_icon: a site's logo, whatever it looks like
    assert not is_flat(encode(noise_photo((256, 144)), "PNG"))


def test_anything_unreadable_or_huge_is_not_flat_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not is_flat(b"")
    assert not is_flat(b"\xff\xd8\xff" + b"0" * 2000)
    assert not is_flat(encode(white_page(), "PNG")[:200])  # cut short
    header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 40_000, 40_000) + b"\x08\x02\x00\x00\x00"
    opened: list[int] = []
    monkeypatch.setattr(Image, "open", lambda *a, **k: opened.append(1))
    assert not is_flat(header + b"0" * 2000)
    assert opened == []  # too many pixels: never decoded


def test_known_flat_keeps_only_a_real_flag_on_a_picture_of_our_own_name() -> None:
    a, b, c = "a" * 16, "b" * 16, "c" * 16
    rows = [
        {"id": a, "img": f"{a}.png", "imgFlat": True},
        {"id": b, "img": f"{b}.jpg", "imgFlat": False},
        {"id": c, "img": f"{c}.jpg", "imgFlat": 1},  # not a boolean
        {"id": "d" * 16, "img": "e" * 16 + ".jpg", "imgFlat": True},  # a borrowed picture
        {"id": "x", "img": "../x.jpg", "imgFlat": True},
        {"id": "f" * 16, "imgFlat": True},  # no picture
        {"id": "g" * 16, "img": "g" * 16 + ".jpg"},  # a feed from before the flag
        "junk",
        {"id": 5, "img": "a" * 16 + ".jpg", "imgFlat": True},
    ]
    assert known_flat(rows) == {a: True, b: False}


class Bucket:
    """A bucket that keeps what is put in it and gives it back."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = objects or {}
        self.gets: list[str] = []

    def put_object(self, **kw: Any) -> None:
        self.objects[kw["Key"]] = kw["Body"]

    def get_object(self, **kw: Any) -> dict[str, Any]:
        self.gets.append(kw["Key"])
        if kw["Key"] not in self.objects:
            raise KeyError(kw["Key"])
        return {"Body": io.BytesIO(self.objects[kw["Key"]])}


def row(item_id: str, image: str | None = None) -> dict[str, Any]:
    return {"id": item_id, **({"_image": image} if image else {})}


FLAT = encode(white_page(), "PNG")
PHOTO = encode(noise_photo((320, 180)), "JPEG", quality=70)


def test_a_new_picture_is_classified_as_it_is_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = {"https://i.example/flat": (FLAT, "png"), "https://i.example/photo": (PHOTO, "jpg")}
    monkeypatch.setattr(images, "fetch_image", lambda url, **_: bodies[url])
    rows = [row("a" * 16, "https://i.example/flat"), row("b" * 16, "https://i.example/photo")]
    assert attach_images(Bucket(), "bucket", "data", rows, {}) == 2
    assert rows[0]["imgFlat"] is True and rows[1]["imgFlat"] is False


def test_a_stored_picture_takes_last_feeds_flag_and_is_not_read_back() -> None:
    a, b = "a" * 16, "b" * 16
    bucket = Bucket()
    rows = [row(a), row(b)]
    known = {a: (f"{a}.png", images.time.time() - 60), b: (f"{b}.jpg", images.time.time() - 60)}
    assert attach_images(bucket, "bucket", "data", rows, known, flat={a: True, b: False}) == 0
    assert rows[0]["imgFlat"] is True and rows[1]["imgFlat"] is False
    assert bucket.gets == []


def test_a_stored_picture_with_no_flag_is_read_back_and_classified_the_stories_on_screen_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = [f"{n:016x}" for n in range(4)]
    bucket = Bucket({f"data/img/{ids[0]}.png": FLAT, f"data/img/{ids[1]}.jpg": PHOTO, f"data/img/{ids[2]}.png": FLAT})
    rows = [row(i) for i in ids]
    when = images.time.time() - 60
    known = {ids[0]: (f"{ids[0]}.png", when), ids[1]: (f"{ids[1]}.jpg", when), ids[2]: (f"{ids[2]}.png", when)}
    monkeypatch.setattr(images, "MAX_FLAT_CHECKS", 2)
    monkeypatch.setattr(images, "WORKERS", 1)
    attach_images(bucket, "bucket", "data", rows, known, visible=[ids[2], ids[1], ids[0]])
    assert bucket.gets == [f"data/img/{ids[2]}.png", f"data/img/{ids[1]}.jpg"]  # on screen first, and at most two
    assert rows[2]["imgFlat"] is True and rows[1]["imgFlat"] is False
    assert "imgFlat" not in rows[0] and "imgFlat" not in rows[3]  # not classified yet, and no picture
    attach_images(bucket, "bucket", "data", rows, known, visible=[ids[2], ids[1], ids[0]])  # the next run does the rest
    assert rows[0]["imgFlat"] is True and bucket.gets[-1] == f"data/img/{ids[0]}.png"


def test_a_picture_that_cannot_be_read_back_is_given_up_on_without_a_flag() -> None:
    a = "a" * 16
    bucket = Bucket()  # the object is gone, or the read is denied
    known = {a: (f"{a}.jpg", images.time.time() - 60)}
    for _ in range(images.MAX_TRIES + 2):
        rows = [row(a)]
        attach_images(bucket, "bucket", "data", rows, known)
        assert "imgFlat" not in rows[0]  # never recorded as "not flat": a blip must not stick for the picture's life
    assert len(bucket.gets) == images.MAX_TRIES  # and not asked again after that


def test_a_picture_over_the_size_cap_is_not_decoded() -> None:
    a = "a" * 16
    bucket = Bucket({f"data/img/{a}.png": b"0" * (images.MAX_BYTES + 1)})
    rows = [row(a)]
    attach_images(bucket, "bucket", "data", rows, {a: (f"{a}.png", images.time.time() - 60)})
    assert rows[0]["imgFlat"] is False


def test_a_slow_read_is_abandoned_and_counts_as_a_try(monkeypatch: pytest.MonkeyPatch) -> None:
    a = "a" * 16

    class Slow(Bucket):
        def get_object(self, **kw: Any) -> dict[str, Any]:
            images.time.sleep(0.3)
            return super().get_object(**kw)

    monkeypatch.setattr(images, "FLAT_BUDGET_SECONDS", 0.02)
    bucket = Slow({f"data/img/{a}.png": FLAT})
    known = {a: (f"{a}.png", images.time.time() - 60)}
    for _ in range(images.MAX_TRIES + 1):
        rows = [row(a)]
        attach_images(bucket, "bucket", "data", rows, known)
        assert "imgFlat" not in rows[0]
    assert images._FLAT_TRIES[f"{a}.png"] == images.MAX_TRIES  # a picture that is always slow stops taking a slot each run


def test_a_story_without_a_picture_carries_no_flag() -> None:
    rows = [{"id": "a" * 16, "imgFlat": True}]  # a stale flag from a feed read back
    attach_images(Bucket(), "bucket", "data", rows, {})
    assert "imgFlat" not in rows[0]


def test_a_lead_that_borrows_its_storys_picture_takes_its_flag_too() -> None:
    rows = [
        {"id": "lead", "published": "3"},
        {"id": "m", "published": "2", "img": "m.png", "imgFlat": True},
        {"id": "lead2", "published": "3"},
        {"id": "n", "published": "2", "img": "n.png", "imgFlat": "yes"},  # not a boolean: not copied
    ]
    clusters = [{"lead": "lead", "items": ["lead", "m"]}, {"lead": "lead2", "items": ["lead2", "n"]}]
    assert share_cluster_pictures(rows, clusters) == 2
    assert rows[0]["img"] == "m.png" and rows[0]["imgFlat"] is True
    assert rows[2]["img"] == "n.png" and "imgFlat" not in rows[2]


def test_a_transparent_logo_is_judged_over_the_dark_card_not_over_what_the_file_hides() -> None:
    def logo(hidden: tuple[int, int, int]) -> bytes:
        picture = Image.new("RGBA", (400, 200), (*hidden, 0))  # fully transparent, with `hidden` stored under it
        ImageDraw.Draw(picture).rectangle((150, 60, 250, 140), fill=(200, 30, 30, 255))
        return encode(picture, "PNG")

    assert not is_flat(logo((255, 255, 255)))  # the user sees a red box on the dark card, not a white one
    assert not is_flat(logo((0, 0, 0)))
    opaque = Image.new("RGBA", (400, 200), (255, 255, 255, 255))
    assert is_flat(encode(opaque, "PNG"))  # a white background that is really there still counts


def test_a_lead_prefers_a_real_photo_to_a_newer_flat_logo_and_takes_a_flat_one_only_when_it_must() -> None:
    rows = [
        {"id": "lead", "published": "1"},
        {"id": "logo", "published": "3", "img": "logo.png", "imgFlat": True},
        {"id": "photo", "published": "2", "img": "photo.jpg", "imgFlat": False},
        {"id": "lead2", "published": "1"},
        {"id": "logo2", "published": "3", "img": "logo2.png", "imgFlat": True},
    ]
    clusters = [{"lead": "lead", "items": ["lead", "logo", "photo"]}, {"lead": "lead2", "items": ["lead2", "logo2"]}]
    assert share_cluster_pictures(rows, clusters) == 2
    assert rows[0]["img"] == "photo.jpg" and rows[0]["imgFlat"] is False
    assert rows[3]["img"] == "logo2.png" and rows[3]["imgFlat"] is True  # nothing better: the lead keeps it, and the flag


def test_a_lead_with_a_flat_picture_takes_a_photo_from_its_story_but_never_another_flat_one() -> None:
    rows = [
        {"id": "a", "published": "1", "img": "a.png", "imgFlat": True},
        {"id": "b", "published": "2", "img": "b.jpg", "imgFlat": False},
        {"id": "c", "published": "1", "img": "c.png", "imgFlat": True},
        {"id": "d", "published": "2", "img": "d.png", "imgFlat": True},
    ]
    clusters = [{"lead": "a", "items": ["a", "b"]}, {"lead": "c", "items": ["c", "d"]}]
    assert share_cluster_pictures(rows, clusters) == 1
    assert rows[0]["img"] == "b.jpg" and rows[0]["imgFlat"] is False
    assert rows[2]["img"] == "c.png"  # nothing better in the story: unchanged


def test_reads_that_never_started_do_not_spend_a_try(monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"{c * 16}.png" for c in "abcd"]

    class Slow(Bucket):
        def get_object(self, **kw: Any) -> dict[str, Any]:
            images.time.sleep(0.3)
            return super().get_object(**kw)

    monkeypatch.setattr(images, "FLAT_BUDGET_SECONDS", 0.02)
    monkeypatch.setattr(images, "WORKERS", 1)
    images._classify_stored(Slow({f"data/img/{n}": FLAT for n in names}), "bucket", "data", [(n, n) for n in names])
    assert images._FLAT_TRIES == {names[0]: 1}  # only the one that ran and ran out of time; the queued three were cancelled
