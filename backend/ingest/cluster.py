"""Group items about the same story ("Full coverage"). Headline similarity only: no model, no network, cheap to run.

Two items are the same story when their headlines share enough distinctive words (Jaccard overlap, or one headline is
mostly contained in the other) and they were published close together. A new item joins the best-matching cluster, and must
also share words with that cluster's first item, so one bridging headline cannot chain two stories together.

Cluster ids are stable across runs: a cluster inherits the id its members had in the previous feed (so a story whose oldest
item ages out keeps its id, which push-notification de-duplication needs); a brand-new story gets a hash of its oldest item,
re-hashed if that id is already in use (a story that split between runs: its oldest item's hash may be the other half's id).

Headlines are normalised first (British/American spelling, a name spelled two ways, number words, the verbs for a death, a
live blog's "as it happened"). In a feed of MIN_FEED+ items every word also gets a rarity weight, used three ways: a plain match
must share enough of the pair's weight (so "2 dead in a shooting at X" does not join two cities); two headlines in different
words still match when they share enough rare words within W_WINDOW; and an item that is a near-twin of a member of each of
two clusters fuses them (the greedy pass otherwise leaves a story split by the order its items arrived in).

A big story still splits into clusters worded too differently for headlines alone, so a last pass over a large feed merges
two clusters whose headline-and-summary text is alike on average across publishers (see MERGE_). Evergreen pages whose
headlines differ by one name ("... Dean's List", a box-office table per language) never cluster.

A video (a "Watch:" headline or a /video/ page) is matched more loosely: its headline is a caption that shares fewer words
with the article it goes with, and without the looser match it would show as a story of its own next to that article.

The lead (whose headline the cluster shows) is a straight-news item: archive clips, videos, live blogs, opinion and
explainers lead only when nothing else is there. Among the rest, the newest item with a decent summary leads.
"""

import hashlib
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from ingest.filters import VIDEO_PATH
from ingest.onscreen import TAB_ONLY

WINDOW = timedelta(hours=36)
MIN_SHARED = 3  # distinctive words two headlines must share
ANCHOR_SHARED = 2  # words a joining item must share with the cluster's first item (guards against chaining)
JACCARD = 0.4
CONTAINMENT = 0.7  # share of the shorter headline's words found in the longer
VIDEO_SHARED = 4  # a video joins on more shared words but a lower share: measured on a day's feed, it folds a dozen
VIDEO_CONTAINMENT = 0.5  # captions into their articles and pairs no unrelated ones (3 shared words did)
# Word rarity (0..1: a word in few headlines weighs near 1) catches what the plain overlap cannot, in a feed of MIN_FEED+ items.
MIN_FEED = 200  # items needed before rarity means anything; a smaller batch is matched by plain overlap only
W_FLOOR = 0.3  # a plain match also needs this share of the pair's combined weight in common: a template ("2 dead in a
# shooting at X") shares many common words while the rare ones, the place, differ
W_SHARED = 2.7  # second chance for headlines in different words: the shared words must weigh this much (about four rare ones),
W_CONTAINMENT = 0.45  # and make up this share of the lighter headline's weight,
W_CONTAINMENT_SHORT = 0.5  # the share needed instead with one shared word fewer
W_EVIDENCE = 5  # with this many shared words (a rare number counts twice), or one fewer and half of the lighter headline's weight
W_RARE_NUMBER = 0.8  # a number this rare in the feed (a count, a score) is as good as two shared words
W_RARE_NAME = 0.75  # a word this rare in the feed names the occasion ("Kwanzaa")
# Words any celebration headline may use: however rare in a feed, they do not say which occasion it is.
_OCCASION_WORDS = frozenset("celebrate birthday anniversary year day week holiday season start beginning".split())
W_WINDOW = timedelta(hours=12)  # the second chance only applies to headlines published this close together
SUPPORT = 2  # members of a cluster that must match an item before a second-chance match lets it join
FUSE_TWINS = 2  # members of each cluster the item must be a near-twin of (a cluster of one: that one), so one headline
# alone cannot join two stories of two or more
FUSE_SCORE = 0.6  # a headline this close to a member of each of two clusters means they are one story: fuse them
# The last pass (feeds of MIN_FEED+ items). Its evidence is the straight-news items only (no live blog, opinion, video or
# archive clip: see soft_lead), compared within MERGE_WINDOW. One pair of different publishers must share a headline (one
# publisher's look-alikes, two Senate votes or a recap and an inactives list, usually differ) and most pairs must be alike.
MERGE_SIMILARITY = 0.32  # average cosine of headline + summary words (rare words weigh more) needed to merge two clusters;
MERGE_PAIR = 0.2  # and more than half of the cross pairs must reach this on their own
MERGE_SHARED = 4  # and one pair of their headlines must share this many words. 0.30 joined two different budget speeches.
MERGE_WINDOW = timedelta(hours=24)
MERGE_TITLE_WEIGHT = 2  # a headline word counts this many times a summary-only word
# Announcing a run for a seat is a new event, not more coverage of how the seat came free.
_CANDIDACY = re.compile(r"\b(?:plans? to run|to run for|announces? (?:a )?(?:run|bid|campaign|candidacy))\b", re.IGNORECASE)
_STANDALONE = re.compile(
    r"\bnamed to\b.*\bdean(?:'|’)?s(?:'|’)? list\b|\bbox office collections? (?:&|and) verdicts?\b", re.IGNORECASE
)

_STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its "
    "may more new not of on one or our out over says say said she so than that the their them then there these they this "
    "to up us was we were what when where which who why will with would you your after about amid just now also latest "
    "live update updates watch video photos report reports happened".split()  # "- as it happened": a live blog's suffix
)
_WORD = re.compile(r"[a-z0-9]+")
_ORDINAL = re.compile(r"^(\d+)(?:st|nd|rd|th)$")
_PHRASES = (("man city", "manchester city"),)  # a short name and its long form
# Spelling and wording variants of one word, folded to a single token: British/American spelling, a name spelled two ways,
# number words, and the verbs that report a death.
_CANON: dict[str, str] = {
    "centre": "center",
    "centres": "center",
    "defence": "defense",
    "offence": "offense",
    "theatre": "theater",
    "programme": "program",
    "zelenskyy": "zelensky",
    "zelenskiy": "zelensky",
    "gunman": "shooter",
    "proposed": "proposal",
    **{w: str(n) for n, w in enumerate("two three four five six seven eight nine ten".split(), 2)},
    **{w: "dead" for w in "killed kill kills killing dies died die death deaths deadly fatal".split()},
    **{
        w: str(n)
        for n, w in enumerate("eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(), 11)
    },
    # A nationality and its country are one word to a reader ("Serbian explosives factory", "Serbia explosives factory"), and a
    # blast is an explosion.
    **{
        demonym: country
        for demonym, country in (
            ("serbian", "serbia"),
            ("israeli", "israel"),
            ("russian", "russia"),
            ("ukrainian", "ukraine"),
            ("iranian", "iran"),
            ("chinese", "china"),
            ("syrian", "syria"),
            ("venezuelan", "venezuela"),
            ("japanese", "japan"),
            ("pakistani", "pakistan"),
            ("afghan", "afghanistan"),
            ("lebanese", "lebanon"),
            ("egyptian", "egypt"),
            ("iraqi", "iraq"),
            ("yemeni", "yemen"),
            ("sudanese", "sudan"),
            ("nigerian", "nigeria"),
            ("kenyan", "kenya"),
            ("brazilian", "brazil"),
            ("canadian", "canada"),
            ("cuban", "cuba"),
            ("haitian", "haiti"),
            ("german", "germany"),
            ("taiwanese", "taiwan"),
            ("italian", "italy"),
            ("british", "britain"),
            ("palestinian", "palestine"),
            ("belgian", "belgium"),
            ("catalan", "catalonia"),
            ("indian", "india"),
            ("korean", "korea"),
        )
    },
    **{w: "celebrate" for w in "celebrates celebrated celebrating celebration celebrations".split()},
    "explosion": "blast",
    "explosions": "blast",
    # One crime, several forms of the word: "burglary", "burglars", "burglarize" (a plural 's' is folded later, so "burglars" is
    # already "burglar").
    "burglary": "burglar",
    "burglaries": "burglar",
    "burglarize": "burglar",
    "burglarized": "burglar",
    "burglarizes": "burglar",
    "burglarizing": "burglar",
}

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
    text = re.sub(r"'s\b", "", title.lower().replace("’", "'"))
    for short, long in _PHRASES:
        text = re.sub(rf"\b{short}\b", long, text)
    out = set()
    for word in _WORD.findall(text):
        word = _CANON.get(word) or _ORDINAL.sub(r"\1", word)  # "60th anniversary" and "marks 60 years"
        if word in _STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if len(word) >= 3 or word.isdigit():
            out.add(word)
    return frozenset(out)


def _score(
    a: frozenset[str], b: frozenset[str], video: bool = False, weight: Mapping[str, float] | None = None, close: bool = False
) -> float:
    """0 if the headlines are not the same story, otherwise a similarity to rank matches by. `video`: one of the two is a
    video, matched by the looser VIDEO_ rule as well. `weight` (word -> rarity) and `close` (published within W_WINDOW): a
    second chance by rare words, for headlines that tell one story in different words."""
    shared = len(a & b)
    if shared < MIN_SHARED:
        return 0.0
    jaccard = shared / len(a | b)
    contained = shared / min(len(a), len(b))
    if jaccard >= JACCARD or contained >= CONTAINMENT:
        if weight is not None and sum(weight[t] for t in a & b) / sum(weight[t] for t in a | b) < W_FLOOR:
            return 0.0
        return max(jaccard, contained)
    # One anniversary or festival told two ways: both say "celebrate", and share the number and a rare name. Just under
    # JACCARD, so joining a story of two or more still takes two members that agree.
    if (
        weight is not None
        and close
        and "celebrate" in a & b
        and any(t.isdigit() for t in a & b)
        and any(not t.isdigit() and t not in _OCCASION_WORDS and weight[t] >= W_RARE_NAME for t in a & b)
    ):
        return JACCARD - 0.001
    if weight is not None and close:
        w_shared = sum(weight[t] for t in a & b)
        w_contained = w_shared / min(sum(weight[t] for t in a), sum(weight[t] for t in b))
        evidence = sum(1 if not t.isdigit() else 2 * (weight[t] >= W_RARE_NUMBER) for t in a & b)
        if w_shared >= W_SHARED and (
            (evidence >= W_EVIDENCE and w_contained >= W_CONTAINMENT)
            or (evidence >= W_EVIDENCE - 1 and w_contained >= W_CONTAINMENT_SHORT)
        ):
            return w_contained * (JACCARD - 0.01)  # ranks below an unweighted match
    return contained if video and shared >= VIDEO_SHARED and contained >= VIDEO_CONTAINMENT else 0.0


def _publisher(item: dict[str, Any]) -> str:
    """Who published the item: its site, so two feeds of one outlet are one publisher."""
    return item.get("domain") or item["source"]


def _text_vectors(items: list[dict[str, Any]], toks: list[frozenset[str]]) -> list[dict[str, float]]:
    """A unit vector of each item's headline and summary words, rare words weighing more."""
    words = [t | tokens(i["summary"]) if t else t for i, t in zip(items, toks, strict=True)]
    df = Counter(word for w in words for word in w)
    vectors = []
    for title, every in zip(toks, words, strict=True):
        vector = {w: math.log(len(items) / df[w]) * (MERGE_TITLE_WEIGHT if w in title else 1) for w in every}
        norm = math.hypot(*vector.values()) or 1.0
        vectors.append({w: x / norm for w, x in vector.items()})
    return vectors


def _merge_alike(
    items: list[dict[str, Any]], toks: list[frozenset[str]], stamps: list[datetime], members: list[list[int]]
) -> None:
    """Merge (in place) clusters that tell one story, most alike first, until no two are alike enough."""
    vectors = _text_vectors(items, toks)
    publishers = [_publisher(i) for i in items]
    soft = [soft_lead(i) for i in items]
    candidacy = [bool(_CANDIDACY.search(i["title"])) for i in items]
    cluster_of = {n: c for c, idxs in enumerate(members) for n in idxs}

    def tab(c: int) -> str:
        """The tab-only topic the cluster shows under, or "" for a news story."""
        group = [items[n] for n in members[c]]
        topic = _majority_topic(group, pick_lead(group))
        return topic if topic in TAB_ONLY else ""

    def near(m: int, n: int) -> bool:
        return abs(stamps[m] - stamps[n]) <= MERGE_WINDOW

    def cosine(m: int, n: int) -> float:
        return sum(x * vectors[n].get(w, 0.0) for w, x in vectors[m].items())

    def similarity(a: int, b: int) -> float:
        """The average cosine between two clusters, or 0 if they are not to be merged."""
        # A merge across tabs could take a story out of For you, so only clusters of one kind merge.
        if tab(a) != tab(b) or any(candidacy[m] for m in members[a]) != any(candidacy[n] for n in members[b]):
            return 0.0
        pairs = [(m, n) for m in members[a] for n in members[b] if not (soft[m] or soft[n])]
        if not any(
            publishers[m] != publishers[n]
            and near(m, n)
            and len(toks[m] & toks[n]) >= MERGE_SHARED
            and (items[m]["summary"] or items[n]["summary"])  # headlines alone are what the first pass judged
            for m, n in pairs
        ):
            return 0.0
        # Most of all the cross pairs, not one bridging pair: two events each told by two outlets share few look-alikes.
        scores = {(m, n): cosine(m, n) for m, n in pairs if near(m, n)}
        if 2 * sum(x >= MERGE_PAIR for x in scores.values()) <= len(pairs):
            return 0.0
        across = [x for (m, n), x in scores.items() if publishers[m] != publishers[n]]
        average = sum(across) / len(across)
        return average if average >= MERGE_SIMILARITY else 0.0

    by_word: dict[str, list[int]] = defaultdict(list)
    links: dict[tuple[int, int], float] = {}  # (cluster, cluster) -> similarity
    for n, words in enumerate(toks):
        for m, shared in Counter(m for word in words for m in by_word[word]).items():
            a, b = sorted((cluster_of[m], cluster_of[n]))
            if shared >= MERGE_SHARED and a != b and (a, b) not in links:
                links[a, b] = similarity(a, b)
        for word in words:
            by_word[word].append(n)

    while links:
        keep, gone = max(links, key=lambda k: (links[k], -k[0], -k[1]))
        if not links[keep, gone]:
            return
        members[keep].extend(members[gone])
        members[gone] = []
        # Whatever was linked to either half is measured again against the whole.
        others = {c for pair in links if keep in pair or gone in pair for c in pair} - {keep, gone}
        links = {pair: score for pair, score in links.items() if keep not in pair and gone not in pair}
        for other in others:
            a, b = sorted((keep, other))
            links[a, b] = similarity(a, b)


def cluster_items(items: list[dict[str, Any]], previous: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Set `cluster` on every item and return the clusters, newest activity first.

    Items must be sorted newest first. `previous` maps item id -> cluster id from the last feed, for stable ids.
    """
    toks = [tokens(i["title"]) for i in items]
    videos = [is_video(i) for i in items]
    soft = [soft_lead(i) for i in items]  # an archive clip, live blog or opinion piece joins a story only on a plain match
    stamps = [datetime.fromisoformat(i["published"]) for i in items]
    docs = Counter(word for t in toks for word in t)  # in how many headlines each word appears
    # 0..1, rare words weigh more; a small batch says nothing about which words are rare, so it has no weights.
    scale = math.log(max(len(items), 2))
    weight = (
        {word: math.log(len(items) / count) / scale + 0.02 for word, count in docs.items()} if len(items) >= MIN_FEED else None
    )
    toks = [frozenset() if _STANDALONE.search(i["title"]) else t for i, t in zip(items, toks, strict=True)]
    members: list[list[int]] = []  # cluster -> item indexes
    anchors: list[list[int]] = []  # cluster -> its first item (and that of each cluster fused into it)
    index: dict[str, set[int]] = defaultdict(set)  # word -> clusters whose members use it

    for n in range(len(items)):
        overlap = Counter(c for word in toks[n] for c in index[word])
        scores: dict[int, float] = {}
        twins: dict[int, int] = {}  # cluster -> members this item is a near-twin of
        needed: dict[int, int] = {}  # cluster -> twins it takes to fuse it
        for c, count in overlap.items():
            if count < MIN_SHARED:
                continue  # cheap necessary condition first
            # Loosely only between a video and an article: a video already in a story must not bridge it to another one.
            loose = videos[n] or all(videos[m] for m in members[c])
            member_scores = [
                _score(toks[n], toks[m], loose, None if soft[n] or soft[m] else weight, abs(stamps[m] - stamps[n]) <= W_WINDOW)
                for m in members[c]
                if abs(stamps[m] - stamps[n]) <= WINDOW
            ]
            score = max(member_scores, default=0.0)
            twins[c] = sum(s >= FUSE_SCORE for s in member_scores)
            needed[c] = min(FUSE_TWINS, len(member_scores))  # a cluster of one (in the window) can have only one twin
            if score < JACCARD and sum(s > 0 for s in member_scores) < min(SUPPORT, len(member_scores)):
                continue  # a second-chance match alone is not enough to join a story of two or more: two members must agree
            # Unless it is a near-twin of a member, the item must also share words with the cluster's first item.
            if (score >= FUSE_SCORE and not videos[n]) or (
                score > 0 and any(len(toks[n] & toks[a]) >= ANCHOR_SHARED for a in anchors[c])
            ):
                scores[c] = score
        if scores:
            best = max(scores, key=lambda c: (scores[c], -c))
            # A near-twin of a member in each of two clusters: they were split only by the order the items arrived in.
            fuse = not videos[n] and twins[best] >= needed[best]
            # Two lone headlines are never fused by one more: the bridge would join stories that never matched each other.
            for other in sorted(
                c
                for c, score in scores.items()
                if fuse and c != best and twins[c] >= needed[c] and max(needed[best], needed[c]) > 1
            ):
                for m in members[other]:
                    for word in toks[m]:
                        index[word].discard(other)
                        index[word].add(best)
                members[best].extend(members[other])
                anchors[best].extend(anchors[other])
                members[other] = []
        else:
            best = len(members)
            members.append([])
            anchors.append([n])
        members[best].append(n)
        for word in toks[n]:
            index[word].add(best)

    if weight is not None:
        _merge_alike(items, toks, stamps, members)

    previous = previous or {}
    groups = [[items[m] for m in sorted(idxs)] for idxs in sorted((m for m in members if m), key=len, reverse=True)]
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
                "topic": _majority_topic(group, lead),
                "lead": lead["id"],
                "published": max(i["published"] for i in group),
                "sources": len({i["source"] for i in group}),
                "items": [i["id"] for i in group],
            }
        )
    return sorted(clusters, key=lambda c: c["published"], reverse=True)


def _majority_topic(group: list[dict], lead: dict) -> str:
    """The topic most items carry, so a lone outlier lead does not mislabel the story. A lead in a tab-only topic (local,
    sports...) keeps it, and tab-only members do not vote: the story must stay in its tab. A tie goes to the lead's topic,
    else to the alphabetically first."""
    if lead["topic"] in TAB_ONLY:
        return lead["topic"]
    counts = Counter(t for i in group if (t := i.get("topic")) and t not in TAB_ONLY)
    if not counts:
        return lead["topic"]
    top = max(counts.values())
    return lead["topic"] if counts[lead["topic"]] == top else min(t for t, n in counts.items() if n == top)
