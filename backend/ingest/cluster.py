"""Group items about the same story ("Full coverage"). Headline similarity only: no model, no network, cheap to run.

Two items are the same story when their headlines share enough distinctive words (Jaccard overlap, or one headline is
mostly contained in the other) and they were published close together. A new item joins the best-matching cluster, and must
also share words with that cluster's first item, so one bridging headline cannot chain two stories together.

Cluster ids are stable across runs: a cluster inherits the id its members had in the previous feed (so a story whose oldest
item ages out keeps its id, which push-notification de-duplication needs); a brand-new story gets a hash of its oldest item,
re-hashed if that id is already in use (a story that split between runs: its oldest item's hash may be the other half's id).

A video (a "Watch:" headline or a /video/ page) is matched more loosely: its headline is a caption that shares fewer words
with the article it goes with, and without the looser match it would show as a story of its own next to that article.

The lead (whose headline the cluster shows) is a straight-news item: archive clips, videos, live blogs, opinion and
explainers lead only when nothing else is there. Among the rest, the newest item with a decent summary leads.
"""

import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from ingest.filters import VIDEO_PATH

WINDOW = timedelta(hours=36)
MIN_SHARED = 3  # distinctive words two headlines must share
ANCHOR_SHARED = 2  # words a joining item must share with the cluster's first item (guards against chaining)
JACCARD = 0.4
CONTAINMENT = 0.7  # share of the shorter headline's words found in the longer
VIDEO_SHARED = 4  # a video joins on more shared words but a lower share: measured on a day's feed, it folds a dozen
VIDEO_CONTAINMENT = 0.5  # captions into their articles and pairs no unrelated ones (3 shared words did)

_STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its "
    "may more new not of on one or our out over says say said she so than that the their them then there these they this "
    "to up us was we were what when where which who why will with would you your after about amid just now also latest "
    "live update updates watch video photos report reports".split()
)
_WORD = re.compile(r"[a-z0-9]+")

# Headlines that make a poor lead for a story: an archive clip, a video, a live blog, opinion, a who's-who or a recap.
SOFT_LEAD = re.compile(
    r"^(?:from the archives?|watch\b|live\b|opinion\b)|\blive updates\b|\s[-–—] live\b|\bopinion\s*[:|]"
    r"|\bwho(?:'|’)s who\b|\bwhat we learned\b",
    re.IGNORECASE,
)
_BRACKET_YEAR = re.compile(r"[(\[](\d{4})[)\]]\s*$")  # "... behind the song (2017)": an old clip
DECENT_SUMMARY = 80  # characters; a lead with less shows a near-empty card


WATCH_TITLE = re.compile(r"^\s*watch\b", re.IGNORECASE)  # "WATCH: ..." (PBS, ABC), "Watch: ..." (BBC)


def is_video(item: dict[str, Any]) -> bool:
    """Whether the item is a video: a "Watch:" headline or a page under a /video/ or /videos/ path."""
    return bool(WATCH_TITLE.search(item["title"]) or VIDEO_PATH.search(urlsplit(item.get("url", "")).path))


def soft_lead(item: dict[str, Any]) -> bool:
    """Whether the item's headline is a poor lead: see SOFT_LEAD, a video page, or it ends in a bracketed year before its
    own."""
    title = item["title"].strip()
    year = _BRACKET_YEAR.search(title)
    return (
        bool(SOFT_LEAD.search(title)) or is_video(item) or (year is not None and int(year.group(1)) < int(item["published"][:4]))
    )


def pick_lead(group: list[dict[str, Any]]) -> dict[str, Any]:
    """The item whose headline a cluster shows: a straight-news one if there is any, then one with a decent summary, then the
    newest, then the longest summary; the id breaks a tie, so the choice is deterministic."""
    return max(
        group,
        key=lambda i: (not soft_lead(i), len(i["summary"]) >= DECENT_SUMMARY, i["published"], len(i["summary"]), i["id"]),
    )


def _unique_id(seed: str, taken: set[str]) -> str:
    """A 12-character hash of `seed`, re-hashed with a counter until it is not in `taken`."""
    cid = hashlib.sha256(seed.encode()).hexdigest()[:12]
    n = 0
    while cid in taken:
        n += 1
        cid = hashlib.sha256(f"{seed}#{n}".encode()).hexdigest()[:12]
    return cid


def tokens(title: str) -> frozenset[str]:
    """Distinctive lowercase words of a headline: no stopwords, plural 's' folded, short non-numbers dropped."""
    words = _WORD.findall(re.sub(r"'s\b", "", title.lower().replace("’", "'")))
    out = set()
    for word in words:
        if word in _STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if len(word) >= 3 or word.isdigit():
            out.add(word)
    return frozenset(out)


def _score(a: frozenset[str], b: frozenset[str], video: bool = False) -> float:
    """0 if the headlines are not the same story, otherwise a similarity to rank matches by. `video`: one of the two is a
    video, matched by the looser VIDEO_ rule as well."""
    shared = len(a & b)
    if shared < MIN_SHARED:
        return 0.0
    jaccard = shared / len(a | b)
    contained = shared / min(len(a), len(b))
    if jaccard >= JACCARD or contained >= CONTAINMENT:
        return max(jaccard, contained)
    return contained if video and shared >= VIDEO_SHARED and contained >= VIDEO_CONTAINMENT else 0.0


def cluster_items(items: list[dict[str, Any]], previous: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Set `cluster` on every item and return the clusters, newest activity first.

    Items must be sorted newest first. `previous` maps item id -> cluster id from the last feed, for stable ids.
    """
    toks = [tokens(i["title"]) for i in items]
    videos = [is_video(i) for i in items]
    stamps = [datetime.fromisoformat(i["published"]) for i in items]
    members: list[list[int]] = []  # cluster -> item indexes
    index: dict[str, set[int]] = defaultdict(set)  # word -> clusters whose members use it

    for n in range(len(items)):
        overlap = Counter(c for word in toks[n] for c in index[word])
        best, best_score = -1, 0.0
        for c, count in overlap.items():
            if count < MIN_SHARED or len(toks[n] & toks[members[c][0]]) < ANCHOR_SHARED:
                continue  # cheap necessary conditions first
            # Loosely only between a video and an article: a video already in a story must not bridge it to another one.
            loose = videos[n] or all(videos[m] for m in members[c])
            score = max(
                (_score(toks[n], toks[m], loose) for m in members[c] if abs(stamps[m] - stamps[n]) <= WINDOW),
                default=0.0,
            )
            if score > best_score:
                best, best_score = c, score
        if best < 0:
            best = len(members)
            members.append([])
        members[best].append(n)
        for word in toks[n]:
            index[word].add(best)

    previous = previous or {}
    groups = [[items[m] for m in idxs] for idxs in sorted(members, key=len, reverse=True)]
    # Inherited ids first, the biggest cluster getting first claim; then fresh ids, which must not repeat any of them.
    ids: list[str | None] = []
    taken: set[str] = set()
    for group in groups:
        inherited = [
            c for c, _ in Counter(previous[i["id"]] for i in group if i["id"] in previous).most_common() if c not in taken
        ]
        ids.append(inherited[0] if inherited else None)
        if inherited:
            taken.add(inherited[0])
    clusters = []
    for group, cid in zip(groups, ids, strict=True):
        if cid is None:
            oldest = min(group, key=lambda i: (i["published"], i["id"]))
            cid = _unique_id(oldest["id"], taken)
            taken.add(cid)
        lead = pick_lead(group)
        for item in group:
            item["cluster"] = cid
        clusters.append(
            {
                "id": cid,
                "title": lead["title"],
                "topic": lead["topic"],
                "lead": lead["id"],
                "published": max(i["published"] for i in group),
                "sources": len({i["source"] for i in group}),
                "items": [i["id"] for i in group],
            }
        )
    return sorted(clusters, key=lambda c: c["published"], reverse=True)
