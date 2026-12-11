"""Fetch and parse RSS 2.0 and Atom feeds into normalised items. Everything here treats feed content as untrusted."""

import hashlib
import html
import http.client
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET  # noqa: S405  (DOCTYPE/ENTITY declarations are rejected first; see parse_xml)
from collections import Counter
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit
from xml.parsers import expat

from ingest.articles import MAX_INPUT_CHARS, MIN_CHARS
from ingest.sources import Source

USER_AGENT = "Mozilla/5.0 (compatible; NewsPWA/1.0; personal reader)"
TIMEOUT_SECONDS = 8
ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml"
DEADLINE_SECONDS = 20  # total wall-clock budget per feed (the socket timeout alone resets on every byte)
MAX_BYTES = 4_000_000  # Tom's Guide's feed is about 3 MB (full article text), Tom's Hardware's 2 MB
SUMMARY_CHARS = 400
MAX_TITLE_CHARS = 300
MAX_URL_CHARS = 2000
ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
MEDIA = "{http://search.yahoo.com/mrss/}"
SITEMAP = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
SITEMAP_NEWS = "{http://www.google.com/schemas/sitemap-news/0.9}"
MIN_IMAGE_WIDTH = 100
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


class FeedError(Exception):
    """A feed could not be fetched or parsed. `status` is the HTTP status when the server answered with an error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if urlsplit(newurl).scheme != "https":
            raise FeedError("redirected to a non-https URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_HttpsOnlyRedirects)


def fetch(
    url: str,
    *,
    accept: str = ACCEPT,
    deadline_seconds: float | None = None,
    user_agent: str = USER_AGENT,
    head_bytes: int | None = None,
    headers: dict[str, str] | None = None,
) -> bytes:
    """GET a feed over HTTPS (redirects too), with a socket timeout, a total deadline and a size cap.
    `head_bytes` reads only that many bytes and returns them (a page whose head is all that is wanted), not failing on size.
    `headers` are extra request headers, such as an API token (never put a token in the URL)."""
    if urlsplit(url).scheme != "https":
        raise FeedError("only https feeds are fetched")
    sent = {**(headers or {}), "User-Agent": user_agent, "Accept": accept}
    request = urllib.request.Request(url, headers=sent)  # noqa: S310  (https scheme checked above)
    deadline = time.monotonic() + (DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds)
    body = bytearray()
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            while chunk := response.read(8192):
                body += chunk
                if head_bytes is not None and len(body) >= head_bytes:
                    return bytes(body[:head_bytes])
                if len(body) > MAX_BYTES:
                    raise FeedError("feed is larger than the size cap")
                if time.monotonic() > deadline:
                    raise FeedError("feed is too slow")
    except (OSError, http.client.HTTPException) as exc:  # URLError, HTTPError, timeouts, IncompleteRead
        status = None
        if isinstance(exc, urllib.error.HTTPError):
            status = exc.code
            exc.close()  # the error holds the open response: release the socket now, not at garbage collection
        raise FeedError(f"fetch failed: {type(exc).__name__}" + (f" {status}" if status else ""), status) from exc
    return bytes(body)


_CODE_TAGS = frozenset({"script", "style"})


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0  # depth inside <script>/<style>, whose contents are code, not text

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.skip += tag in _CODE_TAGS

    def handle_endtag(self, tag: str) -> None:
        self.skip = max(0, self.skip - (tag in _CODE_TAGS))

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def clean_text(raw: str | None, limit: int | None = None) -> str:
    """Strip tags, decode entities, collapse whitespace, truncate on a word boundary."""
    if not raw:
        return ""
    stripper = _Text()
    stripper.feed(raw)
    stripper.close()
    text = re.sub(r"\s+", " ", "".join(stripper.parts)).strip()  # entities are already decoded
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return text


def _safe_url(url: str | None) -> str | None:
    """Only http(s) links with a host are kept (a feed could carry a javascript: or data: URL)."""
    if not url:
        return None
    url = url.strip()
    parts = urlsplit(url)
    # No userinfo (a "user:pw@host" authority can make a link read as another site) and a sane length.
    ok = parts.scheme in ("http", "https") and parts.netloc and "@" not in parts.netloc and len(url) <= MAX_URL_CHARS
    return url if ok else None


def _image_url(node: ET.Element) -> str | None:
    """The widest picture the entry names (media:content, media:thumbnail or an image enclosure), as an https URL.
    An http one is upgraded: pictures are only ever fetched over https."""
    best: tuple[int, str] | None = None
    for el in node.iter():
        kind = el.get("type") or ""
        url = el.get("url")
        if el.tag == f"{MEDIA}thumbnail":
            ok = True
        elif el.tag == f"{MEDIA}content":
            ok = (
                el.get("medium") == "image"
                or kind.startswith("image/")
                or bool(url and urlsplit(url).path.lower().endswith(IMAGE_SUFFIXES))
            )
        elif el.tag == "enclosure":
            ok = kind.startswith("image/")
        else:
            continue
        safe = _https(_safe_url(url)) if ok else None  # ESPNcricinfo names its pictures over http
        if not safe:
            continue
        width = int(el.get("width", "0")) if el.get("width", "").isdigit() else 0
        if 0 < width < MIN_IMAGE_WIDTH:
            continue  # a tracking pixel or a logo, not a story picture
        if best is None or width > best[0]:
            best = (width, safe)
    return best[1] if best else None


_NOT_A_PICTURE = re.compile(r"pixel|tracking|spacer|blank\.|1x1|/emoji/|feedburner", re.IGNORECASE)


class _FirstImg(HTMLParser):
    """The src of the first <img> in a piece of article HTML that could be a story picture (entities decoded)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img" or self.found:
            return
        attr = dict(attrs)
        sizes = [attr.get("width") or "", attr.get("height") or ""]
        if any(v.isdigit() and int(v) < MIN_IMAGE_WIDTH for v in sizes):
            return  # a tracking pixel, an icon or an emoji
        url = _https(_safe_url(attr.get("src")))
        if url and not _NOT_A_PICTURE.search(url):
            self.found = url


def _https(url: str | None) -> str | None:
    """An http URL upgraded to https (pictures are only ever fetched over https); anything else that is not https: None."""
    if url and url.startswith("http://"):
        url = "https://" + url.removeprefix("http://")
    return url if url and url.startswith("https://") else None


def _inline_image(node: ET.Element, atom: bool) -> str | None:
    """The first picture inside the entry's article HTML, for feeds that name no media element (The Verge, NPR, 9to5Mac)."""
    for name in (f"{ATOM}content", f"{ATOM}summary") if atom else (CONTENT, "description"):
        text = _element_html(node.find(name))
        if "<img" not in text.lower():
            continue
        finder = _FirstImg()
        try:
            finder.feed(text[:MAX_INPUT_CHARS])
            finder.close()
        except Exception:  # noqa: BLE001, S112  (malformed markup is just markup without a picture)
            continue
        if finder.found:
            return finder.found
    return None


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        try:
            parsed = parsedate_to_datetime(raw)  # RSS: RFC 822
        except TypeError, ValueError:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))  # Atom: ISO 8601
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except TypeError, ValueError, OverflowError:
        return None


def _child(node: ET.Element, *names: str) -> str | None:
    """The text of the first matching child, including text inside child elements (Atom XHTML summaries)."""
    for name in names:
        found = node.find(name)
        if found is not None:
            text = "".join(found.itertext()).strip()
            if text:
                return text
    return None


def _atom_link(entry: ET.Element) -> str | None:
    links = entry.findall(f"{ATOM}link")
    for link in links:
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return link.get("href")
    return links[0].get("href") if links else None


# ASCII-compatible encodings only, so the byte-level scan below sees every declaration.
_SAFE_ENCODING = re.compile(r"^(utf-?8|us-ascii|ascii|latin-?1|iso-8859-\d{1,2}|windows-125\d)$", re.IGNORECASE)
_XML_DECL = re.compile(rb"""^\s*<\?xml[^>]*encoding\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_CDATA_OR_COMMENT = re.compile(rb"<!\[CDATA\[.*?\]\]>|<!--.*?-->", re.DOTALL)


def check_safe_xml(body: bytes) -> None:
    """Refuse documents the byte-level DOCTYPE/ENTITY scan could not see through (UTF-16/32, odd encodings)."""
    start = body[3:] if body[:3] == b"\xef\xbb\xbf" else body  # a UTF-8 BOM is fine
    if b"\x00" in start[:512] or start[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise FeedError("feed is not an ASCII-compatible encoding")
    declared = _XML_DECL.match(start[:1024])
    if declared and not _SAFE_ENCODING.match(declared.group(1).decode("ascii", "replace")):
        raise FeedError("feed declares an unsupported encoding")
    # Article HTML inside CDATA or comments may legitimately contain "<!DOCTYPE html>"; only real markup counts.
    markup = _CDATA_OR_COMMENT.sub(b"", start).lower()
    if b"<!doctype" in markup or b"<!entity" in markup:
        raise FeedError("feed declares a DOCTYPE or entities; refusing to parse it")


def _inner_html(element: ET.Element) -> str:
    """Markup for an element's children, for Atom xhtml content (itertext alone would fuse its paragraphs into one run)."""
    parts = [html.escape(element.text or "", quote=False)]
    for child in element:
        tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else "span"
        parts.append(f"<{tag}>{_inner_html(child)}</{tag}>{html.escape(child.tail or '', quote=False)}")
    return "".join(parts)


def _element_html(found: ET.Element | None) -> str:
    """The text of an entry's body element: escaped HTML arrives as text; xhtml arrives as child elements."""
    if found is None:
        return ""
    if len(found) == 0:
        return (found.text or "").strip()
    try:
        return _inner_html(found).strip()
    except RecursionError:  # an absurdly deep document: fall back to the bare text
        return "".join(found.itertext()).strip()


def _body_html(node: ET.Element, atom: bool) -> str | None:
    """The longest article HTML the entry carries (content:encoded, Atom content or summary, a long description)."""
    names = (f"{ATOM}content", f"{ATOM}summary") if atom else (CONTENT, "description")
    best = ""
    for name in names:
        text = _element_html(node.find(name))
        best = text if len(text) > len(best) else best
    return best[:MAX_INPUT_CHARS] if len(best) >= MIN_CHARS else None


def _refuse_doctype(*_args: Any) -> None:
    raise FeedError("feed declares a DOCTYPE or entities; refusing to parse it")


def parse_xml(body: bytes) -> ET.Element:
    """Parse after a pass where expat itself refuses any DOCTYPE or entity declaration (the byte scan is a first filter)."""
    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = _refuse_doctype
    guard.EntityDeclHandler = _refuse_doctype
    try:
        guard.Parse(body, True)
    except expat.ExpatError as exc:
        raise ET.ParseError(str(exc)) from exc
    return ET.fromstring(body)  # noqa: S314  (no DOCTYPE or entity survived the guard pass)


def _parse_news_sitemap(root: ET.Element, source: Source) -> list[dict[str, Any]]:
    """A Google News sitemap (nfl.com has no RSS): each <url> with a <news:news> block is a story: link, headline, time.
    Only links on the source's own host are kept. There is no summary and no picture here."""
    host = (urlsplit(source.url).hostname or "").removeprefix("www.")
    items: list[dict[str, Any]] = []
    for node in root.iter(f"{SITEMAP}url"):
        news = node.find(f"{SITEMAP_NEWS}news")
        link = _safe_url(_child(node, f"{SITEMAP}loc"))
        if (
            news is None
            or not link
            or (urlsplit(link).hostname or "").lower().removeprefix("www.") != host
            or not urlsplit(link).path.startswith("/news/")
        ):
            continue
        title = clean_text(_child(news, f"{SITEMAP_NEWS}title"), MAX_TITLE_CHARS)
        published = _parse_date(_child(news, f"{SITEMAP_NEWS}publication_date"))
        if not (title and published):
            continue
        item: dict[str, Any] = {
            "id": hashlib.sha256(link.encode()).hexdigest()[:16],
            "title": title,
            "url": link,
            "summary": "",
            "published": published.isoformat(timespec="seconds"),
            "source": source.name,
            "domain": host,
            "source_id": source.id,
            "topic": source.topic,
        }
        if source.subtopic:
            item["subtopic"] = source.subtopic
        items.append(item)
    return items


# Publishers that give a story a new URL when they edit it: France 24 moves a wire story from /live-news/ into its section
# under a new slug, ABC News re-slugs an AP story when its headline changes. An id taken from the URL then made one story a
# new item at each edit: it dropped out of the feed and came back without its picture, its cluster or its read state.
# Their stories keep an id from what does not change: France 24's guid (a UUID), ABC's numeric story id.
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_ABC_PATH_ID = re.compile(r"-(\d{6,})/?$")  # "/US/wireStory/<slug>-138843007"
_ABC_QUERY_ID = re.compile(r"(?:^|&)id=(\d{6,})(?:&|$)")  # "/Politics/<slug>/story?id=138836823"


def story_key(link: str, guid: str | None = None) -> str:
    """What identifies a story across edits: see above; the link itself for every other publisher."""
    parts = urlsplit(link)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host == "france24.com" and guid and _UUID.match(guid.strip()):
        return f"france24:{guid.strip().lower()}"
    if host in ("abcnews.com", "abcnews.go.com"):
        found = _ABC_QUERY_ID.search(parts.query) or _ABC_PATH_ID.search(parts.path)
        if found:
            return f"abcnews:{found.group(1)}"
    return link


def story_id(link: str, guid: str | None = None) -> str:
    """The item id: a hash of story_key."""
    return hashlib.sha256(story_key(link, guid).encode()).hexdigest()[:16]


def parse_feed(body: bytes, source: Source) -> list[dict[str, Any]]:
    """Parse an RSS 2.0 or Atom document into items. Entries without a title, a safe link or a date are dropped."""
    check_safe_xml(body)
    try:
        root = parse_xml(body)
    except ET.ParseError as exc:
        raise FeedError(f"not valid XML: {exc}") from exc
    if source.sitemap:
        return _parse_news_sitemap(root, source)
    items: list[dict[str, Any]] = []
    for node in [*root.iter("item"), *root.iter(f"{ATOM}entry")]:
        atom = node.tag == f"{ATOM}entry"
        title = clean_text(_child(node, f"{ATOM}title") if atom else _child(node, "title"), MAX_TITLE_CHARS)
        link = _safe_url(_atom_link(node) if atom else (_child(node, "link") or _child(node, "guid")))
        published = _parse_date(
            _child(node, f"{ATOM}published", f"{ATOM}updated")
            if atom
            else _child(node, "pubDate", "{http://purl.org/dc/elements/1.1/}date")
        )
        if not (title and link and published):
            continue
        domain = (urlsplit(link).hostname or "").lower()
        source_name = source.name
        if domain == "news.google.com":  # Google News names the real publisher in <source> (and the title's " - Name" tail)
            domain = source.site or domain  # a `site:` query already says which publisher it is
            origin = node.find("source")
            if origin is not None and origin.text:
                source_name = clean_text(origin.text) or source_name
                domain = (urlsplit(origin.get("url", "")).hostname or domain).lower()
                title = title.removesuffix(f" - {source_name}")
        summary = clean_text(
            _child(node, f"{ATOM}summary", f"{ATOM}content") if atom else _child(node, "description"), SUMMARY_CHARS
        )
        item: dict[str, Any] = {
            "id": story_id(link, None if atom else _child(node, "guid")),
            "title": title,
            "url": link,
            "summary": "" if source.headline_only or summary == title else summary,
            "published": published.isoformat(timespec="seconds"),
            "source": source_name,
            "domain": domain.removeprefix("www."),
            "source_id": source.id,
            "topic": source.topic,
        }
        image = _image_url(node)
        if image:
            item["_image"] = image  # private: the ingest swaps it for `img`, a copy in our own bucket
        else:
            inline = _inline_image(node, atom)
            if inline:
                item["_image"] = item["_inline"] = inline
        if source.subtopic:
            item["subtopic"] = source.subtopic
        if source.metered:
            item["metered"] = True
        elif not source.headline_only and urlsplit(link).hostname != "news.google.com":  # Google News carries only link lists
            html_body = _body_html(node, atom)
            if html_body:
                item["_html"] = html_body  # private: the ingest turns it into articles.json and removes it from the feed
        items.append(item)
    return _drop_repeated_inline(items)


INLINE_REPEAT = 3  # an inline picture on this many entries of one feed is a banner or a logo, not a story's own


def _drop_repeated_inline(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = Counter(i["_inline"] for i in items if "_inline" in i)
    for item in items:
        inline = item.pop("_inline", None)
        if inline and seen[inline] >= INLINE_REPEAT:
            item.pop("_image", None)
    return items
