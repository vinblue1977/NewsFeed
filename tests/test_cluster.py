from typing import Any

import pytest

from ingest.cluster import cluster_items, soft_lead, tokens


def mk(id: str, title: str, source: str, published: str, summary: str = "", topic: str = "us") -> dict[str, Any]:  # noqa: A002
    return {"id": id, "title": title, "source": source, "published": published, "summary": summary, "topic": topic}


T = "2026-11-13T{}:00:00+00:00"


def test_tokens_drop_stopwords_fold_plurals_and_keep_numbers() -> None:
    assert tokens("The Rescues Are Underway in New Orleans, Mayor's office says") == {
        "rescue",
        "underway",
        "orlean",
        "mayor",
        "office",
    }
    assert tokens("Flight 15 launches") == {"flight", "15", "launche"}
    assert tokens("") == frozenset()


def test_same_story_across_sources_forms_one_cluster() -> None:
    items = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11")),
        mk("c", "Tanker slams into river cruise ship in New Orleans", "AP", T.format("10")),
        mk("d", "Senate passes spending bill after overnight session", "NPR", T.format("09")),
    ]
    clusters = cluster_items(items)
    assert len(clusters) == 2
    story = next(c for c in clusters if len(c["items"]) == 3)
    assert story["sources"] == 3 and story["lead"] == "a"  # the longest summary leads
    assert {i["cluster"] for i in items[:3]} == {story["id"]}
    assert items[3]["cluster"] != story["id"]
    assert [c["published"] for c in clusters] == sorted((c["published"] for c in clusters), reverse=True)


def test_two_feeds_of_one_outlet_count_as_one_source() -> None:
    items = [
        mk("a", "Storm batters coast with record winds tonight", "BBC News", T.format("12")),
        mk("b", "Storm batters coast with record winds tonight again", "BBC News", T.format("11")),
    ]
    (cluster,) = cluster_items(items)
    assert cluster["sources"] == 1 and len(cluster["items"]) == 2


def test_similar_headlines_far_apart_in_time_are_different_stories() -> None:
    items = [
        mk("a", "Fire destroys warehouse near the harbor downtown", "X", "2026-11-13T12:00:00+00:00"),
        mk("b", "Fire destroys warehouse near the harbor downtown", "Y", "2026-11-10T12:00:00+00:00"),
    ]
    assert len(cluster_items(items)) == 2


def test_a_couple_of_shared_words_is_not_enough() -> None:
    items = [
        mk("a", "Trump signs trade deal with Japan", "X", T.format("12")),
        mk("b", "Trump visits school in Ohio", "Y", T.format("11")),
    ]
    assert len(cluster_items(items)) == 2


def test_cluster_id_is_stable_when_a_newer_item_joins() -> None:
    old = [mk("a", "Fire destroys warehouse near the harbor downtown", "X", T.format("10"))]
    first = cluster_items(old)[0]["id"]
    both = [mk("b", "Fire destroys harbor warehouse downtown, officials say", "Y", T.format("12")), *old]
    (cluster,) = cluster_items(both)
    assert cluster["id"] == first and len(cluster["items"]) == 2


def test_no_items_no_clusters() -> None:
    assert cluster_items([]) == []


def test_a_story_keeps_its_id_when_its_oldest_item_ages_out() -> None:
    first = [
        mk("a", "Fire destroys warehouse near the harbor downtown", "X", T.format("10")),
        mk("b", "Fire destroys harbor warehouse downtown, officials say", "Y", T.format("11")),
    ]
    run1 = cluster_items(list(reversed(first)))
    previous = {i["id"]: i["cluster"] for i in first}
    later = [  # "a" is gone; "c" is new
        mk("c", "Harbor warehouse fire downtown: officials name cause", "Z", T.format("14")),
        first[1],
    ]
    (run2,) = cluster_items(later, previous)
    assert run2["id"] == run1[0]["id"]


def test_a_split_story_gives_each_half_its_own_id() -> None:
    a = mk("a", "Fire destroys warehouse near the harbor downtown", "X", T.format("10"))
    b = mk("b", "Mayor announces new transit budget for next year", "Y", T.format("11"))
    cluster_items([b, a])
    same = {"a": "shared", "b": "shared"}  # both used to be one cluster
    ids = {c["id"] for c in cluster_items([b, a], same)}
    assert len(ids) == 2 and "shared" in ids


def test_a_bridging_headline_does_not_chain_two_stories() -> None:
    items = [
        mk("a", "Trump tariffs China trade deal Japan steel", "X", T.format("12")),
        mk("b", "Beijing delegation arrives Geneva talks Chinese envoy", "Y", T.format("11")),
        mk("bridge", "China trade deal talks Beijing delegation Geneva", "Z", T.format("10")),
    ]
    clusters = cluster_items(items)
    sizes = sorted(len(c["items"]) for c in clusters)
    assert max(sizes) <= 2  # the bridge joins at most one side, never fuses both


def test_an_item_joins_the_best_matching_cluster_not_the_first() -> None:
    items = [
        mk("a", "Senate passes budget bill after long overnight session", "X", T.format("12")),
        mk("b", "Senate rejects tax bill after heated floor debate Tuesday", "Y", T.format("11")),
        mk("c", "Senate passes budget bill overnight, vote tally 52-48", "Z", T.format("10")),
    ]
    clusters = cluster_items(items)
    together = next(c for c in clusters if "c" in c["items"])
    assert set(together["items"]) == {"a", "c"}


def test_possessives_and_apostrophes_tokenize_alike() -> None:
    assert tokens("Biden's plan") == tokens("Biden plan") == tokens("Biden’s plan")


def test_words_spread_across_members_do_not_add_up_to_a_match() -> None:
    items = [
        mk("a", "alpha bravo golf hotel india", "X", T.format("12")),
        mk("b", "alpha golf hotel india juliet kilo", "Y", T.format("11")),
        mk("n", "alpha bravo kilo xray yankee", "Z", T.format("10")),  # 3 words across the cluster, only 2 with any member
    ]
    clusters = cluster_items(items)
    assert sorted(len(c["items"]) for c in clusters) == [1, 2]


def test_a_split_story_never_reuses_an_id_its_other_half_inherits() -> None:
    # Run 1: one story, whose id is the hash of its oldest item "a".
    a = mk("a", "Fire destroys warehouse near the harbor downtown", "X", T.format("10"))
    b = mk("b", "Fire destroys harbor warehouse downtown, officials say", "Y", T.format("11"))
    (run1,) = cluster_items([b, a])
    previous = {"a": run1["id"], "b": run1["id"]}
    # Run 2: the group splits. "b" plus a newcomer inherit the old id (the bigger half claims it first); "a" alone falls back
    # to the hash of its own id, which is that same old id, so it must get another one.
    c = mk("c", "Officials say harbor warehouse fire destroys downtown block", "Z", T.format("12"))
    a2 = {**a, "title": "Mayor announces new transit budget for next year"}
    clusters = cluster_items([c, b, a2], previous)
    ids = [x["id"] for x in clusters]
    assert len(ids) == len(set(ids)) == 2
    assert run1["id"] in ids
    assert a2["cluster"] != run1["id"]
    assert cluster_items([c, b, a2], previous) == clusters  # deterministic


def test_a_fresh_id_avoids_an_id_inherited_by_a_later_cluster() -> None:
    # The smaller cluster keeps the id it had; the bigger, brand-new cluster's fallback hash is that same id, so it gets another.
    import hashlib

    big = [
        mk("n1", "Storm batters coast with record winds tonight", "X", T.format("12")),
        mk("n2", "Storm batters coast with record winds tonight again", "Y", T.format("11")),
    ]
    clash = hashlib.sha256(b"n2").hexdigest()[:12]
    small = mk("s", "Mayor announces new transit budget for next year", "Z", T.format("10"))
    ids = [c["id"] for c in cluster_items([*big, small], {"s": clash})]
    assert len(ids) == len(set(ids)) == 2
    assert small["cluster"] == clash  # inherited ids are claimed before fresh ones are made


def test_the_lead_is_a_straight_news_headline() -> None:
    long = "x" * 300
    items = [  # newest first
        mk("c", "Watch: Don McLean American Pie singer dies at 81", "BBC", T.format("14"), long),
        mk("b", "From the archives: Don McLean, singer behind 'American Pie' (2017)", "CBS", T.format("13"), long),
        mk("a", "Don McLean, singer behind 'American Pie,' dies at 81", "NPR", T.format("12"), "y" * 100),
        mk("d", "Don McLean American Pie singer dies at 81, family says", "AP", T.format("11"), "short"),
    ]
    (cluster,) = cluster_items(items)
    assert cluster["lead"] == "a"  # not the archive clip or the video; newest with a decent summary
    assert cluster["title"].startswith("Don McLean, singer")


def test_a_soft_headline_leads_only_when_there_is_nothing_else() -> None:
    items = [
        mk("b", "WATCH: Senate meets for vote to avoid shutdown", "PBS", T.format("13")),
        mk("a", "Live updates: Senate meets for vote to avoid shutdown", "The Hill", T.format("12"), "z" * 200),
    ]
    (cluster,) = cluster_items(items)
    assert cluster["lead"] == "a"


@pytest.mark.parametrize(
    ("title", "published", "soft"),
    [
        ("From the archives: a 1999 interview", "2026-12-11T00:00:00+00:00", True),
        ("Opinion | Why the shutdown matters", "2026-12-11T00:00:00+00:00", True),
        ("Kyiv blast kills four – live", "2026-12-11T00:00:00+00:00", True),
        ("Who's who in the new Israeli cabinet", "2026-12-11T00:00:00+00:00", True),
        ("Vikings-Patriots: What We Learned from Minnesota's win", "2026-12-11T00:00:00+00:00", True),
        ("Don McLean on 'American Pie' (2017)", "2026-12-11T00:00:00+00:00", True),
        ("The best films of the year [2026]", "2026-12-11T00:00:00+00:00", False),
        ("Don McLean dies at 81", "2026-12-11T00:00:00+00:00", False),
        ("Liverpool beat Arsenal in a lively match", "2026-12-11T00:00:00+00:00", False),
    ],
)
def test_soft_lead(title: str, published: str, soft: bool) -> None:
    assert soft_lead({"title": title, "published": published}) is soft
