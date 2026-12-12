"""Pictures for stories whose feed names none (NFL.com's sitemap, local feeds, CBS, CNBC, Al Jazeera...): the story page's
own og:image.

Only new stories are looked at, newest first, a few per run; a page that cannot be read, or whose picture is the site's
generic placeholder, simply stays without one. The page and what it names are untrusted."""

import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from ingest.feeds import fetch
from ingest.images import fetch_page_head

logger = logging.getLogger()

SOURCE_ID = "nfl-com"
PICTURE_HOST = "static.www.nfl.com"
PLACEHOLDER_ALT = "fallback-athletic"  # nfl.com's stand-in when a story has no photo of its own
MAX_PAGES_PER_RUN = 8  # NFL.com pages; local stories, and stories from other publishers, get as many again each
WORKERS = 3 * MAX_PAGES_PER_RUN  # one wave: every page at once
RUN_BUDGET_SECONDS = 7
PAGE_DEADLINE_SECONDS = 5
HEAD_BYTES = 200_000  # the meta tags are in the head; the rest of the page is not read
RECENT = timedelta(hours=6)  # a page with no usable picture is looked at again each run, so only stories this new are tried
HEAD_END = re.compile(r"</head\s*>", re.IGNORECASE)
GENERIC = re.compile(
    r"(?<![a-z])(?:logo|default|placeholder|fallback)(?![a-z])|favicon|touch-icon|^(?:icon|avatar|sprite)s?\.[a-z]+$",
    re.IGNORECASE,
)  # a site's stand-in picture, not the story's
MAX_TRIES = 2  # a page read this often without a usable picture is not read again


class _Meta(HTMLParser):
    """Collects the first og:image and og:image:alt (property names in any case)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        meta = dict(attrs)
        name = (meta.get("property") or meta.get("name") or "").lower()
        if name in ("og:image", "og:image:alt") and meta.get("content"):
            self.found.setdefault(name, str(meta["content"]))


def og_image(page: bytes, any_host: bool = False) -> str | None:
    """The story's own picture URL, or None: no og:image, an http one, the placeholder, or (unless `any_host`, used for local
    publishers whose picture host is not known in advance) one not on the NFL.com picture host. The picture itself is
    fetched later with full URL checks (public https host only, JPEG/PNG/WebP, size cap)."""
    head = HEAD_END.split(page[:HEAD_BYTES].decode("utf-8", errors="replace"), maxsplit=1)[0]
    parser = _Meta()
    try:
        parser.feed(head)
    except Exception:  # noqa: BLE001  (a malformed page is just a page without a picture)
        return None
    url = parser.found.get("og:image")
    if not url or parser.found.get("og:image:alt") == PLACEHOLDER_ALT:
        return None
    parts = urlsplit(url)
    if any_host and GENERIC.search(parts.path.rsplit("/", 1)[-1]):
        return None
    return url if parts.scheme == "https" and (any_host or parts.netloc == PICTURE_HOST) else None


def _is_page(item: dict[str, Any]) -> bool:
    """A story that links straight to its publisher. Google News links are redirects, not pages with a picture."""
    return urlsplit(item.get("url", "")).hostname not in (None, "news.google.com")


def _get(url: str) -> bytes:
    return fetch(url, accept="text/html", deadline_seconds=PAGE_DEADLINE_SECONDS, head_bytes=HEAD_BYTES)


def _get_local(url: str) -> bytes:
    return fetch_page_head(url, PAGE_DEADLINE_SECONDS, HEAD_BYTES)  # untrusted host: public https only, redirects checked


def _look(get: Callable[[str], bytes], item: dict[str, Any], local: bool) -> str | None:
    return og_image(get(item["url"]), any_host=local)


def add_page_pictures(
    items: list[dict[str, Any]],
    known: Collection[str] | None = None,
    getter: Callable[[str], bytes] | None = None,
    now: datetime | None = None,
    misses: Mapping[str, int] | None = None,
    only: Collection[str] | None = None,
) -> int:
    """Set the private `_image` of recent stories that have no picture yet: NFL.com's, local ones and other publishers'.
    With `only` (the ids the app shows with a picture), no other story's page is read.
    `known` is the stories that already have a stored one, `misses` how often each story's picture failed before (those
    that failed MAX_TRIES times are not looked at again). A page read without a usable picture gets the private `_nopic`
    flag, which the picture step counts. Fail-soft: any trouble means no picture, never an error."""
    have = known or {}
    failed = misses or {}
    cutoff = (now or datetime.now(UTC)) - RECENT
    fresh = [
        i
        for i in items
        if not i.get("_image")
        and (only is None or i["id"] in only)
        and i["id"] not in have
        and failed.get(i["id"], 0) < MAX_TRIES
        and datetime.fromisoformat(i.get("published", "1970-01-01T00:00:00+00:00")) >= cutoff
    ]
    fresh.sort(key=lambda i: i.get("published", ""), reverse=True)  # newest first
    nfl = [i for i in fresh if i.get("source_id") == SOURCE_ID][:MAX_PAGES_PER_RUN]
    pages = [i for i in fresh if i.get("source_id") != SOURCE_ID and _is_page(i)]
    local = [i for i in pages if i.get("topic") == "local"][:MAX_PAGES_PER_RUN]
    other = [i for i in pages if i.get("topic") != "local"][:MAX_PAGES_PER_RUN]
    wanted = nfl + local + other
    local_ids = {i["id"] for i in local + other}  # any publisher's host: the strict page checks
    if not wanted:
        return 0
    get_nfl = getter or _get
    get_local = getter or _get_local
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = {
        i["id"]: pool.submit(_look, get_local if i["id"] in local_ids else get_nfl, i, i["id"] in local_ids) for i in wanted
    }
    wait(list(futures.values()), timeout=RUN_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)  # a stalled page is abandoned, not waited for
    found: dict[str, str] = {}
    looked: set[str] = set()
    for item in wanted:
        future = futures[item["id"]]
        if not future.done():
            continue  # abandoned, not failed: looked at again next run
        looked.add(item["id"])
        try:
            url = future.result()
        except Exception:  # noqa: BLE001  (one bad page must not cost the others)
            url = None
        if url:
            found[item["id"]] = url
    shared = Counter(u for k, u in found.items() if k in local_ids)
    added = 0
    for item in wanted:
        url = found.get(item["id"])
        if url and not (item["id"] in local_ids and shared[url] > 1):  # one picture on several stories is a site logo
            item["_image"] = url
            item["_page"] = True  # read from a story page: a site icon among them is refused (images.is_icon)
            added += 1
        elif item["id"] in looked:
            item["_nopic"] = True
    logger.info("page pictures (nfl.com, local, others): %d of %d pages gave one", added, len(wanted))
    return added
