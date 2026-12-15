"""Story pictures: download the image a feed names, check it really is one, and store it in our own bucket.

The app never loads an image from a publisher (its CSP allows only its own origin); it shows these copies instead.
Everything here treats the feed's image URL, and what it points at, as untrusted."""

import http.client
import io
import ipaddress
import logging
import re
import socket
import struct
import time
import urllib.request
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

logger = logging.getLogger()

USER_AGENT = "Mozilla/5.0 (compatible; NewsPWA/1.0; personal reader)"
TIMEOUT_SECONDS = 6
DEADLINE_SECONDS = 8  # per image, the socket timeout alone resets on every byte
MAX_BYTES = 300_000  # bigger pictures are skipped: they cost phone data, and a phone screen needs far less
MIN_BYTES = 1_000  # smaller is a tracking pixel or an icon, not a story picture
ICON_MAX_SIDE = 256  # a square picture this small, named by a story page, is an icon (see is_icon)
FLAT_SHARE = 0.5  # a picture is "flat" when one near-white colour fills at least this share of it (see is_flat)
MAX_DECODE_PIXELS = 4_000_000  # a picture with more pixels is never decoded: a small file can hold a huge image
MAX_FLAT_CHECKS = 100  # stored pictures read back from the bucket and classified in one run, at most (the backfill)
FLAT_BUDGET_SECONDS = 12  # all those reads together (40 feeds + 7 page pictures + 12 downloads + this < the 90 s timeout)
CARD_RGBA = (26, 28, 31, 255)  # --chip in styles.css: what shows through a transparent picture, which is judged over it
MAX_PER_RUN = 12  # new pictures fetched (and S3 PUTs) in one run, at most; only for stories on screen (onscreen.py)
MAX_TRIES = 2  # a story whose picture failed this often is not tried again (it would hold up newer stories every run)
RUN_BUDGET_SECONDS = 12  # all downloads of one run together
WORKERS = 6
IMG_DIR = "img"  # under the data prefix, which CloudFront already serves
NAME = re.compile(r"^[0-9a-f]{16}\.(jpg|png|webp)$")
EXPIRY_DAYS = 4  # the bucket deletes story pictures this many days after they were put (infra/stack.py IMAGE_DAYS)
# A stored picture is named in the feed only while it is younger than this: S3 deletes an object no sooner than EXPIRY_DAYS
# after it was put (rounded up to the next midnight UTC), and half a day more covers a phone showing a feed a few hours old.
# A Local story stays up to 7 days, longer than this: past it, its picture is fetched and put again (a fresh object) if
# the story is on screen, else it is shown without one. Never a link to a deleted picture.
USE_SECONDS = (EXPIRY_DAYS - 0.5) * 86_400
LEGACY_SECONDS = 2 * 86_400  # a picture listed without `imgAt` was put under the old 3-day expiry: trusted this long

# image file name -> whether it is flat (see is_flat), for pictures this container has classified or was told about by the feed
# written last time. A name appears once per picture: it is the item id plus the extension.
_FLAT: dict[str, bool] = {}
_FLAT_TRIES: dict[str, int] = {}  # image file name -> failed or timed-out reads; MAX_TRIES and it is left alone (no flag)

# item id -> (file name, when stored) for pictures this Lambda container put in the bucket. The feed written last time is
# the main record of stored pictures, but a story can drop out of one feed and come back in the next (a feed that
# reorders its items, a duplicate that wins once): without this, its picture would be downloaded and put again.
_STORED: dict[str, tuple[str, float]] = {}


class ImageError(Exception):
    """An image could not be fetched or is not acceptable."""


def _is_public(host: str) -> bool:
    """True if every address the host resolves to is a public one (no loopback, private, link-local or metadata address)."""
    try:
        found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(f[4][0]).is_global for f in found)


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        raise ImageError("only plain https image URLs are fetched")
    if not _is_public(parts.hostname):
        raise ImageError("the image host is not a public address")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _check_url(newurl)  # every hop gets the same checks as the first URL
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirects)


def check_public_https(url: str) -> None:
    """Raises ImageError unless the URL is plain https on a public host."""
    _check_url(url)


def fetch_page_head(url: str, deadline_seconds: float, head_bytes: int) -> bytes:
    """The first `head_bytes` of an untrusted page. Same URL checks as pictures, on every redirect hop too. Raises ImageError."""
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})  # noqa: S310  (https checked above)
    deadline = time.monotonic() + deadline_seconds
    body = bytearray()
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            while chunk := response.read(8192):
                body += chunk
                if len(body) >= head_bytes:
                    return bytes(body[:head_bytes])
                if time.monotonic() > deadline:
                    raise ImageError("page is too slow")
    except (OSError, http.client.HTTPException) as exc:
        raise ImageError(f"fetch failed: {type(exc).__name__}") from exc
    return bytes(body)


def sniff(body: bytes) -> str | None:
    """The file extension for a JPEG, PNG or WebP (judged by the bytes, never by what the server says), else None."""
    if body.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "webp"
    return None


def dimensions(body: bytes) -> tuple[int, int] | None:
    """(width, height) read from a JPEG, PNG or WebP header, or None when it cannot be read."""
    try:
        if body.startswith(b"\x89PNG\r\n\x1a\n"):
            return struct.unpack(">II", body[16:24])
        if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
            kind = body[12:16]
            if kind == b"VP8 " and body[23:26] == b"\x9d\x01\x2a":  # a keyframe: the only one that carries the size
                return struct.unpack("<H", body[26:28])[0] & 0x3FFF, struct.unpack("<H", body[28:30])[0] & 0x3FFF
            if kind == b"VP8L":
                bits = struct.unpack("<I", body[21:25])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8X":
                return 1 + int.from_bytes(body[24:27], "little"), 1 + int.from_bytes(body[27:30], "little")
        if body.startswith(b"\xff\xd8\xff"):
            at = 2
            while at + 9 < len(body):
                if body[at] != 0xFF:
                    at += 1
                    continue
                marker = body[at + 1]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # a frame header (SOF0..SOF15)
                    return struct.unpack(">H", body[at + 7 : at + 9])[0], struct.unpack(">H", body[at + 5 : at + 7])[0]
                if marker == 0xFF:  # fill byte before a marker
                    at += 1
                elif marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    at += 2
                else:
                    at += 2 + struct.unpack(">H", body[at + 2 : at + 4])[0]
    except struct.error:
        return None
    return None


def is_icon(body: bytes) -> bool:
    """A small, near-square picture: a site's category or app icon (Phoronix names a 256 px square logo for each topic), not a
    story photo. Photos are wide, and even the smallest feed thumbnails (BBC's 240 x 135) are not square."""
    size = dimensions(body)
    return size is not None and max(size) <= ICON_MAX_SIDE and 0.9 <= size[0] / max(size[1], 1) <= 1.1


def is_flat(body: bytes) -> bool:
    """A flat picture: a logo, a screenshot or a product shot on white, where one near-white colour fills at least FLAT_SHARE of
    it (a photo, even with a white wall in it, spreads over many colours), or an icon-sized square. The app does not open a
    story with one as a big card: on its dark background it reads as an empty white box. Decodes a small copy of the picture
    (Pillow, about 3 ms) and never raises: anything it cannot read, or that is too large to decode safely, is not flat."""
    if is_icon(body):
        return True
    size = dimensions(body)
    if size is None or size[0] * size[1] > MAX_DECODE_PIXELS:
        return False
    try:
        from PIL import Image  # noqa: PLC0415  (imported on first use: only runs that classify pay for it)

        with Image.open(io.BytesIO(body)) as picture:
            picture.draft("RGB", (128, 128))  # a JPEG is decoded at a fraction of its size
            transparent = picture.mode in ("RGBA", "LA", "PA") or "transparency" in picture.info
            small = picture.convert("RGBA" if transparent else "RGB")
        small.thumbnail((64, 64))
        if transparent:  # judged as the user sees it: laid over the app's dark card, not over whatever the file hides
            small = Image.alpha_composite(Image.new("RGBA", small.size, CARD_RGBA), small).convert("RGB")
        data = small.tobytes()
        counts = Counter(zip(data[0::3], data[1::3], data[2::3], strict=True))
        pixels = len(data) // 3  # at least one: a decoded picture is never empty
        # 5 bits per channel absorbs JPEG noise; the busiest bucket must be near-white (every channel 232 or more)
        buckets = Counter()
        for (r, g, b), n in counts.items():
            buckets[(r >> 3, g >> 3, b >> 3)] += n
        ((bucket, count),) = buckets.most_common(1)
        return min(bucket) >= 29 and count / pixels >= FLAT_SHARE
    except Exception:  # noqa: BLE001  (Pillow raises many kinds for a broken or hostile file: not flat, and the feed goes on)
        return False


# Picture CDNs that serve a smaller copy when the URL asks for one: (host, path pattern, replacement). Many feeds name a
# 1600-2000 px original, well over the size cap; the copy is plenty for a phone. Each was checked against the live CDN.
_DIMENSIONS = re.compile(r"/\d{3,4}x\d{3,4}/(?:logo/)?(?=[^/]+$)")
_SMALLER: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("cdn.mos.cms.futurecdn.net", re.compile(r"-(?:1[1-9]\d\d|[2-9]\d{3})-80\.(jpg|png|webp)$"), r"-1024-80.\1"),
    ("a57.foxnews.com", re.compile(r"/\d{3,4}/\d{3,4}/(?=[^/]+$)"), "/640/360/"),
    ("www.hindustantimes.com", _DIMENSIONS, "/550x309/"),
    ("www.livemint.com", _DIMENSIONS, "/600x338/"),
    (
        "media-cldnry.s-nbcnews.com",
        re.compile(r"^/image/upload/t_fit_\d+w/"),
        "/image/upload/t_focal-760x428,f_auto,q_auto:best/",
    ),
    ("th-i.thgim.com", re.compile(r"/alternates/LANDSCAPE_1200/"), "/alternates/LANDSCAPE_615/"),
)
_WORDPRESS_HOSTS = frozenset({"images.indianexpress.com"})  # WordPress (Photon) resizing behind a host of its own
WORDPRESS_WIDTH = "800"


def smaller(url: str) -> str | None:
    """A URL for a smaller copy of the same picture on a CDN known to resize, or None. Untrusted like the original: the
    copy is fetched with the same checks."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host == "p.imgci.com" and parts.path.startswith("/db/PICTURES/"):  # ESPNcricinfo's originals; its CDN resizes them
        return f"https://img1.hscicdn.com/image/upload/f_auto,t_ds_w_800/lsci{parts.path}"
    for rule_host, pattern, replacement in _SMALLER:
        if host == rule_host and pattern.search(parts.path):
            return urlunsplit(parts._replace(path=pattern.sub(replacement, parts.path, count=1)))
    if host in _WORDPRESS_HOSTS or "/wp-content/uploads/" in parts.path:
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "w"]
        if any(k in ("resize", "fit") for k, _ in query):
            return None  # already a sized copy
        return urlunsplit(parts._replace(query=urlencode([*query, ("w", WORDPRESS_WIDTH)])))
    return None


def fetch_image(url: str, *, from_page: bool = False) -> tuple[bytes, str]:
    """The image bytes and extension: a smaller copy where the CDN offers one, else the original. `from_page`: the URL is a
    story page's og:image, where a site's small square icon stands in for a picture; one is refused. Raises ImageError for
    anything unusual; nothing else escapes."""
    variant = smaller(url)
    body, ext = b"", ""
    if variant and variant != url:
        try:
            body, ext = _fetch_one(variant)
        except ImageError:
            pass  # no such copy: the original may still be small enough
    if not body:
        body, ext = _fetch_one(url)
    if from_page and is_icon(body):
        raise ImageError("image is an icon, not a story picture")
    return body, ext


def _complete(body: bytes, ext: str) -> bool:
    """False when the bytes end before the picture does: a cut-off one shows its top strip and a blank rest. Tail checks only
    (a JPEG may carry trailers after its end marker)."""
    if ext == "jpg":
        return b"\xff\xd9" in body[-65536:]
    if ext == "png":
        return b"IEND" in body[-32:]
    return len(body) >= struct.unpack("<I", body[4:8])[0] + 8  # WebP: the RIFF size field says how long the file is


def _fetch_one(url: str) -> tuple[bytes, str]:
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/jpeg,image/png,image/webp"})  # noqa: S310  (https checked above)
    deadline = time.monotonic() + DEADLINE_SECONDS
    body = bytearray()
    expected: object = None
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            expected = getattr(response, "headers", None) and response.headers.get("Content-Length")
            while chunk := response.read(8192):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ImageError("image is larger than the size cap")
                if time.monotonic() > deadline:
                    raise ImageError("image is too slow")
    except (OSError, http.client.HTTPException) as exc:
        raise ImageError(f"fetch failed: {type(exc).__name__}") from exc
    ext = sniff(bytes(body))
    if ext is None:
        raise ImageError("not a JPEG, PNG or WebP image")
    if len(body) < MIN_BYTES:
        raise ImageError("image is too small to be a story picture")
    if (isinstance(expected, str) and expected.isdigit() and len(body) < int(expected)) or not _complete(bytes(body), ext):
        raise ImageError("image download was cut short")  # http.client can end a fixed-length body early without an error
    return bytes(body), ext


def _stored_at(item: dict[str, Any]) -> float | None:
    """When the item's picture was put, from its `imgAt`. A feed written before `imgAt` existed gives none: the item's
    publication time is then the earliest it can have been put, and it is backdated so the picture is trusted only for
    LEGACY_SECONDS (the old expiry's safe window). None if neither is usable."""
    for key, backdate in (("imgAt", 0.0), ("published", USE_SECONDS - LEGACY_SECONDS)):
        value = item.get(key)
        if isinstance(value, str):
            try:
                when = datetime.fromisoformat(value)
            except ValueError:
                return None
            return when.timestamp() - backdate if when.tzinfo else None
    return None


def known_images(items: Iterable[Any], now: float | None = None) -> dict[str, tuple[str, float]]:
    """item id -> (image file name, when it was put) from the feed written last time. Anything not shaped like our own
    names, of unknown age or too old to name (USE_SECONDS) is ignored, and so is a picture a cluster lead borrowed from
    another story (its own may still be fetched; an old one is looked up again like a new story's)."""
    now = time.time() if now is None else now
    out: dict[str, tuple[str, float]] = {}
    for i in items:
        if isinstance(i, dict) and isinstance(i.get("id"), str) and isinstance(i.get("img"), str) and NAME.match(i["img"]):
            at = _stored_at(i)
            if i["img"].startswith(f"{i['id']}.") and at is not None and now - at < USE_SECONDS:
                out[i["id"]] = (i["img"], at)
    return out


def known_flat(items: Iterable[Any]) -> dict[str, bool]:
    """item id -> whether its picture is flat (`imgFlat`), from the feed written last time. Only a boolean next to a picture
    named like our own is kept; a feed from before the flag, or any other value, gives nothing and the picture is classified
    again (see attach_images)."""
    out: dict[str, bool] = {}
    for i in items:
        if isinstance(i, dict) and isinstance(i.get("id"), str) and isinstance(i.get("imgFlat"), bool):
            if isinstance(i.get("img"), str) and NAME.match(i["img"]) and i["img"].startswith(f"{i['id']}."):
                out[i["id"]] = i["imgFlat"]
    return out


def known_misses(items: Iterable[Any]) -> dict[str, int]:
    """item id -> how often its picture has failed, from the feed written last time (`nopic`). Bad values are ignored."""
    out: dict[str, int] = {}
    for i in items:
        if isinstance(i, dict) and isinstance(i.get("id"), str):
            n = i.get("nopic")
            if isinstance(n, int) and not isinstance(n, bool) and 0 < n <= MAX_TRIES:
                out[i["id"]] = n
    return out


def attach_images(
    s3: Any,
    bucket: str,
    prefix: str,
    items: list[dict[str, Any]],
    known: dict[str, tuple[str, float]],
    *,
    fetch_new: bool = True,
    misses: dict[str, int] | None = None,
    visible: Iterable[str] | None = None,
    flat: dict[str, bool] | None = None,
) -> int:
    """Give each item its `img` file name and `imgAt` (when the picture was put): reuse last run's while it is younger
    than USE_SECONDS, or fetch and store new ones (an old picture is put again, which restarts its expiry).
    Only the `visible` ids (onscreen.on_screen: the stories the app shows with a picture, most important first) are
    fetched, in that order, at most MAX_PER_RUN; None means every item, in feed order. A story whose picture failed
    MAX_TRIES times (`misses`, counted on in the item's `nopic`) is not tried again, so it cannot hold up newer ones.
    `fetch_new=False` (the run is already late) only reuses what exists. Removes the private `_image` URL and `_nopic`
    flag from every item. Each picture also gets `imgFlat` (see is_flat): worked out as it is stored, taken from `flat` (the
    last feed's flags, known_flat) for one stored earlier, and for a stored picture with no flag yet it is read back from the
    bucket and classified, at most MAX_FLAT_CHECKS a run, the stories on screen first. Fail-soft: a story without a
    picture is simply shown without one, and a picture not classified yet simply has no flag."""
    failed_before = misses or {}
    now = time.time()
    for item_id, (_name, at) in list(_STORED.items()):
        if now - at > USE_SECONDS:
            del _STORED[item_id]
    # The newer record wins: this container may have put a picture again after the last feed listed the old one.
    merged = {**known}
    for item_id, (name, at) in _STORED.items():
        if item_id not in merged or merged[item_id][1] < at:
            merged[item_id] = (name, at)
    known = {item_id: (name, at) for item_id, (name, at) in merged.items() if now - at < USE_SECONDS}
    for item_id, is_it in (flat or {}).items():
        if item_id in known:
            _FLAT[known[item_id][0]] = is_it
    by_id = {i["id"]: i for i in items}
    order = [by_id[i] for i in dict.fromkeys(visible) if i in by_id] if visible is not None else items
    candidates = [i for i in order if i["id"] not in known and i.get("_image") and failed_before.get(i["id"], 0) < MAX_TRIES]
    wanted = candidates[:MAX_PER_RUN] if fetch_new else []
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = {i["id"]: pool.submit(fetch_image, i["_image"], from_page=bool(i.get("_page"))) for i in wanted}
    wait(list(futures.values()), timeout=RUN_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)  # stragglers are abandoned, not waited for
    stored = 0
    new: dict[str, tuple[str, float]] = {}
    failed: set[str] = set()
    for item_id, future in futures.items():
        if not future.done():
            continue  # abandoned, not failed: tried again next run
        try:
            body, ext = future.result()
            name = f"{item_id}.{ext}"
            s3.put_object(
                Bucket=bucket,
                Key=f"{prefix}/{IMG_DIR}/{name}",
                Body=body,
                ContentType={"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[ext],
            )
            new[item_id] = (name, now)
            _STORED[item_id] = (name, now)
            _FLAT[name] = is_flat(body)
            stored += 1
        except Exception as exc:  # noqa: BLE001  (one bad picture must not cost the others or the feed)
            failed.add(item_id)
            logger.info("no picture for %s: %s", item_id, type(exc).__name__)
    _classify_stored(s3, bucket, prefix, [(i["id"], known[i["id"]][0]) for i in order if i["id"] in known and i["id"] not in new])
    for item in items:
        item.pop("_image", None)
        item.pop("_page", None)
        looked = item.pop("_nopic", False)  # its page was read this run and named no usable picture
        item.pop("imgAt", None)
        item.pop("imgFlat", None)
        picture = new.get(item["id"]) or known.get(item["id"])
        if picture:
            item["img"] = picture[0]
            item["imgAt"] = datetime.fromtimestamp(picture[1], UTC).isoformat(timespec="seconds")
            if picture[0] in _FLAT:
                item["imgFlat"] = _FLAT[picture[0]]
            continue
        tries = failed_before.get(item["id"], 0) + (looked or item["id"] in failed)
        if tries:
            item["nopic"] = min(tries, MAX_TRIES)
    return stored


def _classify_stored(s3: Any, bucket: str, prefix: str, wanted: list[tuple[str, str]]) -> None:
    """Classify (is_flat) stored pictures that have no flag yet, reading each back from the bucket: at most MAX_FLAT_CHECKS,
    in the order given (the stories on screen first), within FLAT_BUDGET_SECONDS. `wanted` is (item id, file name). A read that
    fails or runs out of time counts as a try; after MAX_TRIES the picture is left alone (it gets no flag, which the app reads
    as not flat, and is not recorded as such: a blip, or a policy not live yet, must not stick for the picture's life)."""
    todo = [name for _id, name in wanted if name not in _FLAT and _FLAT_TRIES.get(name, 0) < MAX_TRIES][:MAX_FLAT_CHECKS]
    if not todo:
        return

    def read(name: str) -> bool:
        body = s3.get_object(Bucket=bucket, Key=f"{prefix}/{IMG_DIR}/{name}")["Body"].read(MAX_BYTES + 1)
        return len(body) <= MAX_BYTES and is_flat(body)

    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = {name: pool.submit(read, name) for name in todo}
    wait(list(futures.values()), timeout=FLAT_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)
    for name, future in futures.items():
        if future.cancelled():
            continue  # never started (the budget ran out first): not its fault, so no try is spent
        try:
            if not future.done():
                raise TimeoutError("read ran out of the run's budget")  # abandoned: counts as a try, so it cannot starve the rest
            _FLAT[name] = future.result()
        except Exception as exc:  # noqa: BLE001  (a picture that cannot be read back is not worth a failed run)
            _FLAT_TRIES[name] = _FLAT_TRIES.get(name, 0) + 1
            logger.info("could not classify %s: %s", name, type(exc).__name__)


def share_cluster_pictures(items: list[dict[str, Any]], clusters: list[dict[str, Any]]) -> int:
    """A story covered by several sources is shown with its lead item: when the lead has no picture of its own, it takes
    the newest one another item of the same story has; a lead whose own picture is flat takes a real photo from the story
    when there is one (never a flat one in its place). Nothing is downloaded or stored. Returns how many leads gained one."""
    by_id = {i["id"]: i for i in items}
    shared = 0
    for cluster in clusters:
        lead = by_id.get(cluster.get("lead", ""))
        if lead is None or (lead.get("img") and lead.get("imgFlat") is not True):
            continue
        members = [by_id[m] for m in cluster.get("items", []) if m in by_id and by_id[m].get("img")]
        if lead.get("img"):
            members = [m for m in members if m.get("imgFlat") is not True]  # swap a flat picture only for a better one
        if members:
            # the newest picture that is not flat: a real photo beats a newer logo; a flat one only when nothing else exists
            usable = [m for m in members if m.get("imgFlat") is not True] or members
            donor = max(usable, key=lambda m: m.get("published", ""))
            lead["img"] = donor["img"]
            if isinstance(donor.get("imgFlat"), bool):
                lead["imgFlat"] = donor["imgFlat"]  # the flag belongs to the picture, which moved
            shared += 1
    return shared
