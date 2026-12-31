"""Which stories the app shows with a picture: only those get one fetched and stored (each new picture is an S3 PUT).

A cheap, slightly generous copy of the app's own choices (frontend/src/feed.ts and App.tsx): the top story, the For you
sections, the first page of each topic tab, Local, and the Sports, Entertainment and other sub-topics. A story outside
these is reached only by scrolling past a page or two, and is shown without a picture. A story whose picture is already
stored keeps it wherever it shows."""

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

# feed.ts TAB_ONLY_TOPICS: not in For you
TAB_ONLY = frozenset({"local", "sports", "entertainment", "science"})
NEWS_TABS = ("us", "world", "india", "tech", "business", "science")  # feed.ts TOPICS: the topic chips on the home screen
PAGE = 30  # App.tsx PAGE: rows of a topic tab and of Local before "Show more"; every row shows a thumbnail
SECTION_ROWS = 6  # feed.ts PER_SECTION (3) per For you, Sports or Entertainment section, with spares for passed-over duplicates
SUB_ROWS = 6  # the top of a sub-topic list (Sports, Entertainment, Chicago, a followed topic), opened from a section or a tile
RECENT = timedelta(hours=24)  # feed.ts topStory and "Just in": stories from the last day
# For you's sections (feed.ts SECTION_TOPICS): (topic, sub-topic or None for the topic, sub-topic the section leaves out).
SECTIONS: tuple[tuple[str, str | None, str | None], ...] = (
    ("us", None, "politics"),
    ("us", "politics", None),
    ("chicago", None, None),
    ("world", None, None),
    ("india", None, None),
    ("tech", None, "linux"),
    ("business", None, None),
)

# feed.ts AI_CASED and AI_WORDS: a headline about AI (the AI view lists these; the Technology section leaves them out)
_AI_CASED = re.compile(r"\b(?:AI|A\.I\.|LLMs?|GPT-?\d[\w.]*|xAI|AGI|Claude|Gemini|Grok|Copilot|Perplexity)\b")
_AI_WORDS = re.compile(
    r"\b(?:artificial intelligence|machine learning|deep learning|neural net(?:work)?s?|generative|agentic|chatbots?|chatgpt"
    r"|openai|anthropic|deepmind|nano banana|hugging ?face)\b",
    re.IGNORECASE,
)


def _is_ai(item: dict[str, Any]) -> bool:
    title = str(item.get("title", ""))
    return bool(_AI_CASED.search(title) or _AI_WORDS.search(title))


Story = tuple[dict[str, Any], int]  # (the item that stands for the story, how many sources cover it)


def _when(item: dict[str, Any]) -> datetime:
    try:
        at = datetime.fromisoformat(item.get("published", ""))
    except TypeError, ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _stories(
    items: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    wanted: Callable[[dict[str, Any]], bool],
    cluster_ok: Callable[[dict[str, Any]], bool],
) -> list[Story]:
    """feed.ts stories(): one story per cluster (its lead, else its newest wanted member), loose items alone, newest first."""
    members: dict[str, list[dict[str, Any]]] = {}
    out: list[Story] = []
    for item in items:
        if not wanted(item):
            continue
        if item.get("cluster"):
            members.setdefault(item["cluster"], []).append(item)
        else:
            out.append((item, 1))
    known: set[str] = set()
    for c in clusters:
        known.add(c.get("id", ""))
        here = members.get(c.get("id", ""), [])
        if not here or not cluster_ok(c):
            continue
        lead = next((i for i in here if i["id"] == c.get("lead")), None) or max(here, key=_when)
        sources = c.get("sources")
        out.append((lead, sources if isinstance(sources, int) else 1))
    out.extend((max(here, key=_when), 1) for cid, here in members.items() if cid not in known)
    return sorted(out, key=lambda s: _when(s[0]), reverse=True)


def _topic(items: list[dict[str, Any]], clusters: list[dict[str, Any]], topic: str) -> list[Story]:
    """A topic tab's stories: a news tab lists only the clusters of its own topic."""
    return _stories(items, clusters, lambda i: i.get("topic") == topic, lambda c: topic in TAB_ONLY or c.get("topic") == topic)


def _sub(item: dict[str, Any]) -> str | None:
    """feed.ts subtopicOf(): the item's sub-topic, or "world" for any world story."""
    return item.get("subtopic") or ("world" if item.get("topic") == "world" else None)


def _newest(stories: Iterable[Story], test: Callable[[dict[str, Any]], bool], n: int) -> list[dict[str, Any]]:
    return [item for item, _ in stories if test(item)][:n]


def _interleave(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The first of every group, then the second of every group...: a busy group cannot crowd out a quiet one."""
    return [g[rank] for rank in range(max((len(g) for g in groups), default=0)) for g in groups if rank < len(g)]


def on_screen(items: list[dict[str, Any]], clusters: list[dict[str, Any]], now: datetime | None = None) -> list[str]:
    """The ids of the items the app shows with a picture, most important first: the leads of stories several sources cover
    from the last day (the top story), then the leads of sections and tabs (shared out between
    them), then the rest of each tab's first page and sub-topic list, newest first. Each id once."""
    now = now or datetime.now(UTC)
    every = _stories(items, clusters, lambda i: i.get("topic") not in TAB_ONLY, lambda c: c.get("topic") not in TAB_ONLY)
    tabs = {t: _topic(items, clusters, t) for t in dict.fromkeys((*NEWS_TABS, *sorted(TAB_ONLY)))}
    # As in the app, a story counts as AI when any headline in its cluster is about AI, not only the lead's (which rotates)
    ai_clusters = {i["cluster"] for i in items if i.get("topic") == "tech" and i.get("cluster") and _is_ai(i)}

    def is_ai(item: dict[str, Any]) -> bool:
        return _is_ai(item) or bool(item.get("cluster") and item["cluster"] in ai_clusters)

    widely = sorted(
        (
            item
            for item, sources in [*every, *(s for t in sorted(TAB_ONLY) for s in tabs[t])]
            if sources > 1 and now - _when(item) < RECENT
        ),
        key=_when,
        reverse=True,
    )
    sections = [
        _newest(
            every,
            lambda i, t=t, s=s, x=x: (
                i.get("topic") == t
                and (s is None or i.get("subtopic") == s)
                and (x is None or i.get("subtopic") != x)
                and not (t == "tech" and is_ai(i))  # AI stories are in the AI chip, not the Technology section
            ),
            SECTION_ROWS,
        )
        for t, s, x in SECTIONS
    ]
    for tab in ("sports", "entertainment"):  # a section per sub-topic
        subs = dict.fromkeys(i.get("subtopic") for i, _ in tabs[tab] if i.get("subtopic"))
        sections += [_newest(tabs[tab], lambda i, s=s: i.get("subtopic") == s, SECTION_ROWS) for s in subs]
    linux = [s for s in tabs["tech"] if s[0].get("subtopic") == "linux"]  # the Linux view under the Tech chip
    # what each chip really lists: Tech is its whole topic, US is split from Politics, and the AI view has its own first page
    shown = {
        **tabs,
        # the US chip's General view: politics has its own view (and its own page, below)
        "us": [s for s in tabs["us"] if s[0].get("subtopic") != "politics"],
        "ai": [s for s in tabs["tech"] if is_ai(s[0])],
        # feed.ts viewStories: the Science chip has every story tagged science, not only the science feeds'
        "science": sorted(
            (s for s in [*every, *tabs["science"]] if _sub(s[0]) == "science"), key=lambda s: _when(s[0]), reverse=True
        ),
    }
    tops = [
        stories[0][0] for stories in shown.values() if stories
    ]  # each tab opens with its newest story (or a widely covered one)
    # sub-topic lists: every For you story plus Science
    browse = [*every, *tabs["science"]]
    lists = [
        *(item for t in (*NEWS_TABS, "ai", "local") for item, _ in shown[t][:PAGE]),
        # the Politics and Linux views: a page of each
        *_newest(tabs["us"], lambda i: i.get("subtopic") == "politics", PAGE),
        *(item for item, _ in linux[:PAGE]),
        *(
            item
            for sub in dict.fromkeys(_sub(i) for i, _ in browse if _sub(i))
            for item in _newest(browse, lambda i, s=sub: _sub(i) == s, SUB_ROWS)
        ),
    ]
    out: dict[str, None] = {}
    for item in [*widely, *tops, *_interleave(sections), *sorted(lists, key=_when, reverse=True)]:
        out.setdefault(item["id"], None)
    return list(out)
