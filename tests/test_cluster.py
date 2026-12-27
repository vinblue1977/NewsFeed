from typing import Any

import pytest

from ingest.cluster import MIN_FEED, cluster_items, is_video, soft_lead, tokens


def mk(  # noqa: PLR0913
    id: str,  # noqa: A002
    title: str,
    source: str,
    published: str,
    summary: str = "",
    topic: str = "us",
    url: str = "https://example.com/story",
) -> dict[str, Any]:
    return {"id": id, "title": title, "source": source, "published": published, "summary": summary, "topic": topic, "url": url}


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


def test_a_video_joins_its_article_story_on_a_looser_match_and_does_not_lead_it() -> None:
    items = [
        mk(
            "v",
            "Two men shot inside Elgin medical office building",
            "CBS",
            T.format("12"),
            "x" * 100,
            url="https://cbs.example/video/two-men-shot",
        ),
        mk("a", "2 shot, 1 other injured in incident at medical office building in Elgin, Illinois", "ABC", T.format("11")),
        mk("w", "WATCH: Nicky Hilton's lobster salad comment sparks online etiquette debate", "ABC", T.format("10"), "x" * 100),
        mk("b", "Nicky Hilton apologizes for 'insensitive' comments about nanny's $54 lobster salad", "NBC", T.format("09")),
    ]
    clusters = cluster_items(items)
    assert sorted(sorted(c["items"]) for c in clusters) == [["a", "v"], ["b", "w"]]
    assert {c["lead"] for c in clusters} == {"a", "b"}  # the articles lead, even with a shorter summary


def test_the_looser_match_is_only_for_videos_and_a_video_does_not_bridge_two_stories() -> None:
    articles = [
        mk("a", "Three men shot inside Elgin medical office building", "CBS", T.format("12")),
        mk("b", "2 shot, 1 other injured in incident at medical office building in Elgin, Illinois", "ABC", T.format("11")),
    ]
    assert len(cluster_items(articles)) == 2
    video = (
        "WATCH: Explaining the government funding fight behind closed doors as a looming shutdown nears for millions of workers"
    )
    items = [
        mk("s", "Senate passes government funding bill as looming shutdown nears", "BBC", T.format("12")),
        mk("v", video, "ABC", T.format("11")),
        mk("h", "House Republicans fight behind closed doors over government funding plan details", "NPR", T.format("10")),
    ]
    clusters = cluster_items(items)
    # The video joins the Senate story loosely; the House story matches the video loosely too, but only an article-to-article
    # match could join it to the Senate story, and there is none.
    assert sorted(c["items"] for c in clusters) == [["h"], ["s", "v"]]


@pytest.mark.parametrize(
    ("title", "url", "video"),
    [
        ("WATCH: Fire departments warn of battery dangers", "https://abcnews.com/video/138819538/", True),
        ("Watch: BBC inside court", "https://www.bbc.co.uk/news/videos/ck7v2yj681qdo", True),
        ("Kyiv car bomb attack scene", "https://www.bbc.co.uk/news/videos/cqp86rd69d7ko", True),
        ("Watchdog fines bank", "https://example.com/news/watchdog", False),
        ("Senate votes", "https://example.com/news/senate-votes", False),
    ],
)
def test_is_video(title: str, url: str, video: bool) -> None:
    assert is_video({"title": title, "url": url}) is video
    assert soft_lead({"title": title, "url": url, "published": "2026-12-11T00:00:00+00:00"}) is video


OLD = "2026-11-01T{}:00:00+00:00"  # outside every window: counts toward how common a word is, but joins no story


def stories(*titles: str, context: tuple[str, ...] = ()) -> list[list[str]]:
    """Cluster the titles (published an hour apart, newest first, each from its own outlet) among unrelated headlines, so
    that their words are rare in the feed as they are in a real one, plus `context` headlines that make some words common.
    Return the groups of the titles' own ids."""
    items = [mk(f"t{i}", title, f"Outlet {i}", T.format(f"{22 - i:02d}")) for i, title in enumerate(titles)]
    noise = [mk(f"f{i}", f"zq{i}a zq{i}b zq{i}c zq{i}d zq{i}e", f"S{i}", T.format("08")) for i in range(MIN_FEED)]
    old = [mk(f"o{i}", title, f"Old {i}", OLD.format(f"{i:02d}")) for i, title in enumerate(context)]
    clusters = cluster_items([*items, *noise, *old])
    groups = ([i for i in c["items"] if i.startswith("t")] for c in clusters)
    return sorted(sorted(g) for g in groups if g)


def test_tokens_fold_spelling_names_numbers_death_and_live_suffixes() -> None:
    assert tokens("Two dead at Milwaukee Islamic centre") == tokens("2 killed at Milwaukee Islamic center")
    assert tokens("Zelenskyy and Putin") == tokens("Zelensky and Putin")
    assert tokens("Man City sign winger") == tokens("Manchester City sign winger")
    assert tokens("Storm lashes coast – as it happened") == tokens("Storm lashes coast")
    assert tokens("Fatal crash") == tokens("Deadly crash") == tokens("Crash dies")  # deaths are one word


def test_a_story_worded_differently_is_one_cluster() -> None:
    assert stories(
        "Milwaukee Islamic center shooting: one person killed and shooter also dead after 'targeted attack' – as it happened",
        "Two dead, including gunman, in shooting at Milwaukee Islamic centre",
        "Two people, including suspected shooter, reported dead at Milwaukee Islamic Center",
        "Deadly shooting at Milwaukee Islamic center was 'targeted attack,' police say; suspect dead",
    ) == [["t0", "t1", "t2", "t3"]]


def test_a_ceasefire_story_in_different_words_is_one_cluster() -> None:
    assert stories(
        "Zelensky says proposed holiday ceasefires an opportunity to 'negotiate a lasting peace'",
        "Putin and Zelenskyy support proposal for Russia-Ukraine holiday ceasefire",
        context=tuple(f"Russia and Ukraine trade strikes, talks on a ceasefire stall again, day {i}" for i in range(12)),
    ) == [["t0", "t1"]]


def test_a_count_two_headlines_both_state_joins_them() -> None:
    assert stories(
        "Andy Burnham had 54 meetings with Manchester City officials, records show",
        "PM Burnham details 54 Man City events after criticism",
        "Burnham promises 'profound' change for struggling families in 10-year plan",
        context=(*(f"Manchester City beat rivals in derby number {i}" for i in range(8)), "Burnham visits Leeds", "Burnham tax"),
    ) == [["t0", "t1"], ["t2"]]


def test_the_same_names_in_two_different_stories_stay_apart() -> None:
    # Four shared words, all of them a mayor's name and city, are not evidence of one story.
    assert stories(
        "Deadline for Mayor Brandon Johnson to pick new Chicago police superintendent is Saturday",
        "Chicago Mayor Brandon Johnson abandoning head tax amid stalled budget negotiations",
    ) == [["t0"], ["t1"]]


def test_shootings_in_different_cities_on_one_day_stay_apart() -> None:
    assert stories(
        "Two dead, including gunman, in shooting at Milwaukee Islamic centre",
        "Two dead, including gunman, in Denver synagogue shooting on Saturday",
        context=tuple(f"Two dead, including gunman, in shooting at place{i} nearby" for i in range(20)),
    ) == [["t0"], ["t1"]]


def test_two_different_ceasefire_and_sanctions_stories_stay_apart() -> None:
    assert stories(
        "Putin and Zelenskyy support proposal for Russia-Ukraine holiday ceasefire",
        "Israel and Hamas agree to Gaza ceasefire as hostages freed",
        "EU approves new sanctions on Russia over Ukraine war",
    ) == [["t0"], ["t1"], ["t2"]]


def test_a_second_chance_match_needs_headlines_close_in_time() -> None:
    pair = (
        "Zelensky says proposed holiday ceasefires an opportunity to 'negotiate a lasting peace'",
        "Putin and Zelenskyy support proposal for Russia-Ukraine holiday ceasefire",
    )
    context = tuple(f"Russia and Ukraine trade strikes, talks on a ceasefire stall again, day {i}" for i in range(12))

    def joined(gap_hours: int) -> bool:
        a = mk("t0", pair[0], "A", T.format("23"))
        b = mk(
            "t1", pair[1], "B", f"2026-11-13T{23 - gap_hours:02d}:00:00+00:00" if gap_hours < 23 else "2026-11-12T22:00:00+00:00"
        )
        noise = [mk(f"f{i}", f"zq{i}a zq{i}b zq{i}c zq{i}d zq{i}e", f"S{i}", T.format("08")) for i in range(MIN_FEED)]
        old = [mk(f"o{i}", t, f"Old {i}", OLD.format(f"{i:02d}")) for i, t in enumerate(context)]
        clusters = cluster_items([a, b, *noise, *old])
        return any({"t0", "t1"} <= set(c["items"]) for c in clusters)

    assert joined(1)
    assert not joined(23)


def test_a_phrase_is_replaced_only_as_a_whole_word() -> None:
    assert tokens("Saxon city of Dresden") == {"saxon", "city", "dresden"}


def test_a_headline_that_twins_two_members_of_each_cluster_fuses_them() -> None:
    assert stories(
        "quorra velmex tarnish brolly",
        "quorra velmex tarnish brolly zinfan",
        "plinth garotte mondial yeoman",
        "plinth garotte mondial yeoman sconce",
        "quorra velmex tarnish brolly zinfan plinth garotte mondial yeoman sconce",
    ) == [["t0", "t1", "t2", "t3", "t4"]]


def test_a_headline_that_twins_only_one_member_of_each_cluster_does_not_chain_them() -> None:
    # The last headline is a near-twin of "quorra..." and of "plinth..." but of nothing else in their clusters.
    assert stories(
        "quorra velmex tarnish brolly",
        "quorra velmex tarnish lumen skiff drogue",
        "plinth garotte mondial yeoman",
        "plinth garotte mondial wicket faro nacre",
        "quorra velmex tarnish brolly plinth garotte mondial yeoman",
    ) == [["t0", "t1", "t4"], ["t2", "t3"]]


def test_a_headline_about_two_events_does_not_chain_two_stories() -> None:
    ctx = tuple(f"Russia strikes Ukraine again, day {i}" for i in range(10))
    groups = stories(
        "Russian strike on bus kills 20 in Zaporizhzhia",
        "Russian strike on Zaporizhzhia bus kills at least 25",
        "Kyiv car bomb kills senior general and three others",
        "Car bomb in Kyiv kills senior military commander",
        "Russian strike on Ukraine bus kills 20 as senior general dies in Kyiv car bombing",
        context=ctx,
    )
    assert ["t0", "t1", "t2", "t3"] not in groups and not any({"t0", "t2"} <= set(g) for g in groups)


def test_an_archive_clip_or_video_joins_only_on_a_plain_match() -> None:
    # Different words, same subject: a normal pair would join on rare shared words, an archive piece does not.
    ctx = tuple(f"Singer news, week {i}" for i in range(10))
    assert stories(
        "Don McLean, singer-songwriter behind 'American Pie,' dies at 81",
        "From the archives: Don McLean on writing 'American Pie'",
        context=ctx,
    ) == [["t0"], ["t1"]]


def test_a_second_chance_match_needs_two_members_to_join_a_cluster_of_two() -> None:
    p1 = "quorra velmex tarnish brolly zinfan plinth"
    p2 = "tarnish brolly zinfan plinth garotte"  # a plain match of p1, and shares only two words with the third
    third = "quorra velmex tarnish brolly mondial yeoman sconce wicket faro"  # a second-chance match of p1 alone
    assert stories(p1, third) == [["t0", "t1"]]
    assert stories(p1, p2, third) == [["t0", "t1"], ["t2"]]


def test_story_topic_is_the_majority_topic_not_the_leads() -> None:
    items = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here", topic="chicago"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11"), topic="us"),
        mk("c", "Tanker slams into river cruise ship in New Orleans", "AP", T.format("10"), topic="us"),
    ]
    (story,) = cluster_items(items)
    assert story["lead"] == "a" and story["topic"] == "us"


def test_story_topic_tie_goes_to_the_lead() -> None:
    items = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here", topic="chicago"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11"), topic="us"),
    ]
    (story,) = cluster_items(items)
    assert story["topic"] == "chicago"


def test_story_topic_tie_without_the_lead_goes_to_the_first_alphabetically() -> None:
    items = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here", topic="world"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11"), topic="tech"),
        mk("c", "Tanker slams into river cruise ship in New Orleans", "AP", T.format("10"), topic="business"),
        mk("d", "Tanker hits cruise ship on river in New Orleans, all rescued", "NPR", T.format("09"), topic="business"),
        mk("e", "Cruise ship hit by tanker on New Orleans river", "ABC", T.format("08"), topic="tech"),
    ]
    (story,) = cluster_items(items)
    assert story["lead"] == "a" and story["topic"] == "business"


def test_a_tab_only_lead_keeps_its_topic_and_tab_only_members_do_not_vote() -> None:
    local = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here", topic="local"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11"), topic="us"),
        mk("c", "Tanker slams into river cruise ship in New Orleans", "AP", T.format("10"), topic="us"),
    ]
    assert cluster_items(local)[0]["topic"] == "local"
    national = [
        mk("a", "Tanker hits river cruise ship in New Orleans", "CBS", T.format("12"), "long summary here", topic="us"),
        mk("b", "All rescued after cruise ship hit by tanker in New Orleans", "BBC", T.format("11"), topic="local"),
        mk("c", "Tanker slams into river cruise ship in New Orleans", "AP", T.format("10"), topic="local"),
    ]
    assert cluster_items(national)[0]["topic"] == "us"


def test_a_headline_that_twins_a_lone_headline_and_a_story_fuses_them() -> None:
    # Court-ruling pattern: one outlet's headline stayed alone because the first two of its kind arrived before it; a later
    # headline is a near-twin of it and of the story's members. A cluster of one cannot have two twinned members.
    assert stories(
        "quorra velmex tarnish brolly zinfan plinth",
        "quorra velmex tarnish mondial yeoman sconce",
        "quorra velmex tarnish brolly zinfan garotte",
        "quorra velmex tarnish brolly zinfan plinth garotte mondial yeoman sconce",
    ) == [["t0", "t1", "t2", "t3"]]


def test_a_headline_that_twins_two_lone_headlines_does_not_fuse_them() -> None:
    assert stories(
        "quorra velmex tarnish brolly zinfan plinth",
        "quorra velmex tarnish mondial yeoman sconce",
        "quorra velmex tarnish brolly zinfan plinth mondial yeoman sconce",
    ) == [["t0", "t2"], ["t1"]]


def test_a_nationality_and_its_country_are_one_word() -> None:
    shared = tokens("Huge blast at Serbian explosives factory") & tokens("Blast at Serbia explosives factory")
    assert shared >= {"serbia", "blast"}
    assert "israel" in tokens("Israeli strike hits Gaza") and "russia" in tokens("Russian drones hit Kyiv")


def test_explosion_and_blast_are_one_word_and_number_words_reach_twenty() -> None:
    assert tokens("Explosions rock the capital") & tokens("Blasts rock the capital") >= {"blast"}
    assert "11" in tokens("Eleven dead") and "15" in tokens("Fifteen hurt") and "20" in tokens("Twenty missing")


def test_wire_headlines_in_different_words_for_one_blast_form_one_story() -> None:
    items = [
        mk(
            "a", "Huge blast at Serbian explosives factory kills at least 11", "Guardian", T.format("12"), "long summary", "world"
        ),
        mk("b", "Blast at Serbia explosives factory kills 11, injures 1,700", "BBC", T.format("11"), topic="world"),
        mk("c", "Eleven dead and 1,770 injured after huge explosions at Serbian explosives factory", "ABC", T.format("10")),
        mk("d", "Senate passes spending bill after overnight session", "NPR", T.format("09"), topic="us"),
    ]
    clusters = cluster_items(items)
    assert sorted(len(c["items"]) for c in clusters) == [1, 3]


def test_words_that_are_also_nationalities_in_other_senses_are_left_alone() -> None:
    assert "poland" not in tokens("Apple to polish its Siri image")
    assert "france" not in tokens("French Open: Swiatek wins") and "france" not in tokens("Crispy French fries")
    assert "india" in tokens("Indian army chief visits") and "korea" in tokens("South Korean president visits")


def test_burglary_burglars_and_burglarize_are_one_word() -> None:
    assert tokens("Wife says she fled during burglary") & tokens("Home hit by burglars") == {"burglar"}
    assert "burglar" in tokens("Masked thieves burglarize mansions")
    assert "burglar" in tokens("Thieves burglarizing homes") and "burglar" in tokens("Thief burglarizes home")


def test_a_burglary_told_as_burglary_and_as_burglars_is_one_story() -> None:
    assert stories(
        "Killers guitarist's wife jumped from window with infant during burglary",
        "Burglars hit Killers guitarist's home with wife inside",
        "Masked thieves burglarize LA mansions",
    ) == [["t0", "t1"], ["t2"]]


SALE = "Red Cross headquarters building sale to the library foundation draws scrutiny from lawmakers and watchdog groups"
FIRST = "Red Cross headquarters building heading toward private buyer after quiet weekend negotiations between officials"
SECOND = "Lawmakers vow hearings over Red Cross headquarters building transfer, calling arrangement brazen self-dealing"


def merged(first: dict[str, Any], second: dict[str, Any], *, feed: int = MIN_FEED) -> bool:
    noise = [mk(f"f{i}", f"zq{i}a zq{i}b zq{i}c zq{i}d zq{i}e", f"S{i}", T.format("08")) for i in range(feed)]
    cluster_items([first, second, *noise])
    return first["cluster"] == second["cluster"]


def test_differently_worded_headlines_merge_when_two_publishers_summaries_are_alike() -> None:
    assert merged(mk("a", FIRST, "CBS", T.format("12"), SALE), mk("b", SECOND, "PBS", T.format("11"), SALE))


@pytest.mark.parametrize(
    ("source", "published", "summary", "feed"),
    [
        ("CBS", T.format("11"), SALE, MIN_FEED),  # one publisher's look-alike pieces stay apart
        ("PBS", "2026-11-12T09:00:00+00:00", SALE, MIN_FEED),  # more than a day apart
        ("PBS", T.format("11"), "An unrelated account about weekend volunteers, donated blankets and shelter cots", MIN_FEED),
        ("PBS", T.format("11"), SALE, 10),  # a small feed says nothing about which words are rare
    ],
)
def test_the_text_merge_has_limits(source: str, published: str, summary: str, feed: int) -> None:
    assert not merged(mk("a", FIRST, "CBS", T.format("12"), SALE), mk("b", SECOND, source, published, summary), feed=feed)


def test_two_feeds_of_one_site_are_one_publisher_for_the_text_merge() -> None:
    first = mk("a", FIRST, "CBS News", T.format("12"), SALE) | {"domain": "cbsnews.com"}
    second = mk("b", SECOND, "CBS Chicago", T.format("11"), SALE) | {"domain": "cbsnews.com"}
    assert not merged(first, second)


def test_the_text_merge_gathers_a_story_split_three_ways() -> None:
    third = "Watchdog groups question Red Cross headquarters building price and the timing of any eventual handover"
    items = [mk(f"s{n}", title, f"P{n}", T.format("12"), SALE) for n, title in enumerate((FIRST, SECOND, third))]
    noise = [mk(f"f{i}", f"zq{i}a zq{i}b zq{i}c zq{i}d zq{i}e", f"S{i}", T.format("08")) for i in range(MIN_FEED)]
    clusters = cluster_items([*items, *noise])
    assert sorted(len(c["items"]) for c in clusters)[-1] == 3


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Deerfield Student Named To Belmont University Dean's List", "Deerfield Student Named To Olivet Nazarene Dean’s List"),
        ("Area student named to the Dean's List at Belmont", "Area student named to the Deans' List at Olivet"),
        ("Bollywood Box Office Collection & Verdicts 2026", "Mollywood (Malayalam) Box Office Collection & Verdicts 2026"),
    ],
)
def test_evergreen_look_alikes_never_cluster(first: str, second: str) -> None:
    assert len(cluster_items([mk("a", first, "Patch", T.format("12")), mk("b", second, "Other", T.format("11"))])) == 2


def noise() -> list[dict[str, Any]]:
    return [mk(f"f{i}", f"zq{i}a zq{i}b zq{i}c zq{i}d zq{i}e", f"S{i}", T.format("08")) for i in range(MIN_FEED)]


def test_a_dean_s_list_story_that_names_nobody_still_clusters() -> None:
    title = "Dean's List scandal at state university draws federal inquiry"
    assert len(cluster_items([mk("a", title, "CBS", T.format("12")), mk("b", title, "PBS", T.format("11"))])) == 1


def test_one_look_alike_pair_does_not_fuse_two_events_each_told_by_two_outlets() -> None:
    first = [
        mk("a", FIRST, "CBS", T.format("12"), SALE),
        mk("b", FIRST + " again", "NBC", T.format("12"), "Volunteers donated blankets and shelter cots over the weekend"),
    ]
    second = [
        mk("c", SECOND, "PBS", T.format("11"), SALE),
        mk("d", SECOND + " tonight", "BBC", T.format("11"), "Orchestra musicians rehearsed a symphony before touring abroad"),
    ]
    clusters = cluster_items([*first, *second, *noise()])
    assert first[0]["cluster"] == first[1]["cluster"] != second[0]["cluster"] == second[1]["cluster"]
    assert max(len(c["items"]) for c in clusters) == 2


def test_two_two_item_clusters_that_are_alike_throughout_merge() -> None:
    items = [
        mk(i, title, source, T.format("12"), SALE)
        for i, title, source in (
            ("a", FIRST, "CBS"),
            ("b", FIRST + " again", "NBC"),
            ("c", SECOND, "PBS"),
            ("d", SECOND + " tonight", "BBC"),
        )
    ]
    assert max(len(c["items"]) for c in cluster_items([*items, *noise()])) == 4


@pytest.mark.parametrize(
    "extra",
    [
        {"title": "Opinion: " + SECOND},
        {"title": "Live updates: " + SECOND},
        {"title": "Watch: " + SECOND},
        {"url": "https://example.com/videos/1"},
        {"topic": "local"},
        {"title": "Lawmaker plans to run for Red Cross headquarters building oversight chair after transfer hearings"},
    ],
)
def test_soft_tab_only_and_candidacy_stories_are_not_merged_by_text(extra: dict[str, str]) -> None:
    second = mk("b", SECOND, "PBS", T.format("11"), SALE) | extra
    assert not merged(mk("a", FIRST, "CBS", T.format("12"), SALE), second)


def test_two_stories_of_one_tab_merge_by_text() -> None:
    first = mk("a", FIRST, "CBS", T.format("12"), SALE, topic="sports")
    assert merged(first, mk("b", SECOND, "PBS", T.format("11"), SALE, topic="sports"))


def _many(extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`extra` in a feed big enough for word rarity to count, padded with unrelated stories."""
    filler = [mk(f"f{n}", f"alpha{n} bravo{n} delta{n}", "F", T.format("08")) for n in range(MIN_FEED)]
    return [*extra, *filler]


def test_one_anniversary_told_two_ways_is_one_story() -> None:
    items = _many(
        [
            mk("a", "Millions celebrate the start of the 60th anniversary of Harvestfest", "A", T.format("12"), topic="world"),
            mk("b", "Harvestfest marks 60 years as cities host public celebrations", "B", T.format("11")),
        ]
    )
    cluster_items(items)
    assert items[0]["cluster"] == items[1]["cluster"]


@pytest.mark.parametrize(
    ("first", "second", "gap"),
    [
        (  # only the generic words are shared
            "Grandmother in Oakdale celebrates her 100th birthday with a parade downtown",
            "Retired pilot celebrates 100th birthday by skydiving over Lakeside farmland",
            "11",
        ),
        (  # a shared rare name, but not published close together
            "Millions celebrate the start of the 60th anniversary of Harvestfest",
            "Harvestfest marks 60 years as cities host public celebrations",
            "00",
        ),
    ],
)
def test_unrelated_or_distant_celebrations_stay_apart(first: str, second: str, gap: str) -> None:
    later = "2026-11-13T13:00:00+00:00"
    items = _many([mk("a", first, "A", later, topic="world"), mk("b", second, "B", T.format(gap))])
    cluster_items(items)
    assert items[0]["cluster"] != items[1]["cluster"]
