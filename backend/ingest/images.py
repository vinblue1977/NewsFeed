"""Story pictures: download the image a feed names, check it really is one, and store it in our own bucket.

The app never loads an image from a publisher (its CSP allows only its own origin); it shows these copies instead.
Everything here treats the feed's image URL, and what it points at, as untrusted."""

import http.client
import ipaddress
import logging
import re
import socket
import time
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

logger = logging.getLogger()

USER_AGENT = "Mozilla/5.0 (compatible; NewsPWA/1.0; personal reader)"
TIMEOUT_SECONDS = 6
DEADLINE_SECONDS = 8  # per image, the socket timeout alone resets on every byte
MAX_BYTES = 300_000  # bigger pictures are skipped: they cost phone data, and a phone screen needs far less
MIN_BYTES = 1_000  # smaller is a tracking pixel or an icon, not a story picture
MAX_PER_RUN = 30  # new pictures fetched in one run; a failing URL cannot use up the run
MAX_TRIES = 2  # a story whose picture failed this often is not tried again (it would hold up newer stories every run)
RUN_BUDGET_SECONDS = 12  # all downloads of one run together
WORKERS = 6
IMG_DIR = "img"  # under the data prefix, which CloudFront already serves
NAME = re.compile(r"^[0-9a-f]{16}\.(jpg|png|webp)$")
REMEMBER_SECONDS = 2 * 86_400  # well inside the bucket's 3-day expiry of story pictures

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


def fetch_image(url: str) -> tuple[bytes, str]:
    """The image bytes and extension: a smaller copy where the CDN offers one, else the original.
    Raises ImageError for anything unusual; nothing else escapes."""
    variant = smaller(url)
    if variant and variant != url:
        try:
            return _fetch_one(variant)
        except ImageError:
            pass  # no such copy: the original may still be small enough
    return _fetch_one(url)


def _fetch_one(url: str) -> tuple[bytes, str]:
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/jpeg,image/png,image/webp"})  # noqa: S310  (https checked above)
    deadline = time.monotonic() + DEADLINE_SECONDS
    body = bytearray()
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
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
    return bytes(body), ext


def known_images(items: Iterable[Any]) -> dict[str, str]:
    """item id -> image file name from the feed written last time. Anything not shaped like our own names is ignored, and
    so is a picture a cluster lead borrowed from another story (its own may still be fetched)."""
    out: dict[str, str] = {}
    for i in items:
        if isinstance(i, dict) and isinstance(i.get("id"), str) and isinstance(i.get("img"), str) and NAME.match(i["img"]):
            if i["img"].startswith(f"{i['id']}."):
                out[i["id"]] = i["img"]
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


def _fair_share(wanted: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Up to `limit` items, newest first within each group (topic and sub-topic), one from every group in turn.
    A busy group (Hollywood, with several feeds posting every few minutes) cannot use up the run and leave South Cinema bare."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in wanted:  # `items` arrive newest first, and so does each group
        groups.setdefault(f"{item.get('topic', '')}/{item.get('subtopic', '')}", []).append(
            item
        )  # a sub-topic id may equal a topic id
    out: list[dict[str, Any]] = []
    for rank in range(max((len(g) for g in groups.values()), default=0)):
        out.extend(g[rank] for g in groups.values() if rank < len(g))
        if len(out) >= limit:
            break
    return out[:limit]


def attach_images(
    s3: Any,
    bucket: str,
    prefix: str,
    items: list[dict[str, Any]],
    known: dict[str, str],
    *,
    fetch_new: bool = True,
    misses: dict[str, int] | None = None,
    first: Iterable[str] = (),
) -> int:
    """Give each item its `img` file name: reuse last run's, or fetch and store new ones.
    At most MAX_PER_RUN are fetched: the `first` ids (the leads of multi-source stories) ahead of the rest, then shared
    out fairly between sub-topics and topics, newest first in each. A story whose picture failed MAX_TRIES times
    (`misses`, counted on in the item's `nopic`) is not tried again, so it cannot hold up newer ones run after run.
    `fetch_new=False` (the run is already late) only reuses what exists. Removes the private `_image` URL and `_nopic`
    flag from every item. Fail-soft: a story without a picture is simply shown without one."""
    failed_before = misses or {}
    now = time.time()
    for item_id, (_name, at) in list(_STORED.items()):
        if now - at > REMEMBER_SECONDS:
            del _STORED[item_id]
    known = {**{item_id: name for item_id, (name, _at) in _STORED.items()}, **known}
    candidates = [i for i in items if i["id"] not in known and i.get("_image") and failed_before.get(i["id"], 0) < MAX_TRIES]
    leads = set(first)
    ahead = [i for i in candidates if i["id"] in leads]
    rest = [i for i in candidates if i["id"] not in leads]
    wanted = (ahead + _fair_share(rest, MAX_PER_RUN))[:MAX_PER_RUN] if fetch_new else []
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = {i["id"]: pool.submit(fetch_image, i["_image"]) for i in wanted}
    wait(list(futures.values()), timeout=RUN_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)  # stragglers are abandoned, not waited for
    stored = 0
    new: dict[str, str] = {}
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
            new[item_id] = name
            _STORED[item_id] = (name, now)
            stored += 1
        except Exception as exc:  # noqa: BLE001  (one bad picture must not cost the others or the feed)
            failed.add(item_id)
            logger.info("no picture for %s: %s", item_id, type(exc).__name__)
    for item in items:
        item.pop("_image", None)
        looked = item.pop("_nopic", False)  # its page was read this run and named no usable picture
        name = known.get(item["id"]) or new.get(item["id"])
        if name:
            item["img"] = name
            continue
        tries = failed_before.get(item["id"], 0) + (looked or item["id"] in failed)
        if tries:
            item["nopic"] = min(tries, MAX_TRIES)
    return stored


def share_cluster_pictures(items: list[dict[str, Any]], clusters: list[dict[str, Any]]) -> int:
    """A story covered by several sources is shown with its lead item: when the lead has no picture of its own, it takes
    the newest one another item of the same story has. Nothing is downloaded or stored. Returns how many leads gained one."""
    by_id = {i["id"]: i for i in items}
    shared = 0
    for cluster in clusters:
        lead = by_id.get(cluster.get("lead", ""))
        if lead is None or lead.get("img"):
            continue
        members = [by_id[m] for m in cluster.get("items", []) if m in by_id and by_id[m].get("img")]
        if members:
            lead["img"] = max(members, key=lambda m: m.get("published", ""))["img"]
            shared += 1
    return shared
