import re
from urllib.parse import urlsplit

from ingest.sources import SOURCES

ET = "https://economictimes.indiatimes.com"


def _skipped(url: str) -> bool:
    pattern = next(s.skip_path for s in SOURCES if s.id == "et")
    assert pattern is not None
    return re.search(pattern, urlsplit(url).path, re.IGNORECASE) is not None


def test_economic_times_drops_general_news_sections() -> None:
    for path in (
        "/news/sports/joshua-beats-fury/articleshow/1.cms",
        "/news/politics-and-nation/x/articleshow/2.cms",
        "/news/international/serbia-blast/articleshow/3.cms",
        "/news/india/nipah/articleshow/4.cms",
        "/news/science/x/articleshow/5.cms",
        "/magazines/panache/x/articleshow/6.cms",
        "/etimes/x/articleshow/7.cms",
    ):
        assert _skipped(ET + path + "?from=mdr"), path


def test_economic_times_keeps_its_business_sections() -> None:
    for path in (
        "/news/economy/india-canada-deal/articleshow/8.cms",
        "/news/company/x/articleshow/9.cms",
        "/markets/ipos/x/articleshow/10.cms",
        "/industry/telecom/x/articleshow/11.cms",
        "/wealth/invest/x/articleshow/12.cms",
        "/budget-2026/budget-faqs/articleshow/13.cms",
        "/small-biz/startups/x/articleshow/14.cms",
    ):
        assert not _skipped(ET + path), path


def test_pinkvilla_south_stories_are_filed_before_the_bollywood_copy_of_the_feed() -> None:
    order = [s.id for s in SOURCES]
    south, rest = order.index("pinkvilla-south"), order.index("pinkvilla")
    assert south < rest  # a story listed twice is kept once, under the first source


def test_weather_sources_are_filed_and_named_apart_from_the_trusted_outlets() -> None:
    from ingest.push import TRUSTED

    by_id = {s.id: s for s in SOURCES}
    assert "cbs-weather" not in by_id  # years-old evergreen stories: kept 0 items
    for sid in ("cbs-chicago-weather", "wgn-weather"):
        assert (by_id[sid].topic, by_id[sid].subtopic) == ("chicago", "chicago")
    national = by_id["us-weather"]
    assert (national.topic, national.max_items) == ("us", 6) and national.only_matching
    assert urlsplit(national.url).hostname == "news.google.com" and "gl=US" in national.url and "when:1d" in national.url
    # a weather headline must never be a trusted-outlet breaking push
    assert not {by_id[s].name for s in ("cbs-chicago-weather", "wgn-weather", "us-weather")} & TRUSTED


def test_national_weather_search_keeps_only_headlines_that_name_a_storm() -> None:
    pattern = next(s.only_matching for s in SOURCES if s.id == "us-weather")
    assert pattern
    for title in (
        "Polar vortex disruptions could soon send freezing air to US",
        "Blizzard warning issued for the Dakotas",
        "Tornadoes rip through Mississippi",
        "Hurricane watch for the Gulf Coast",
        "Nor\u2019easter and snowstorms bury New England",
    ):
        assert re.search(pattern, title, re.IGNORECASE), title
    for title in (
        "Hurricanes edge Panthers in overtime",  # the team
        "A Staten Island woman thought her diamond bracelet was gone forever",
        "Frigid Temperatures to Settle Into Southern Colorado",
    ):
        assert not re.search(pattern, title, re.IGNORECASE), title


def _guardian_skipped(path: str) -> bool:
    pattern = next(s.skip_path for s in SOURCES if s.id == "guardian-business")
    assert pattern is not None
    return re.search(pattern, path, re.IGNORECASE) is not None


def test_guardian_business_drops_other_sections() -> None:
    for path in (
        "/football/2026/dec/12/manchester-city-tax",
        "/politics/2026/dec/12/burnham-key-questions",
        "/world/2026/dec/12/windmills-of-shame",
        "/us-news/2026/dec/12/trump-g20",
        "/books/2026/dec/12/indie-trailblazers",
        "/technology/2026/dec/12/ai-inequality",
        "/food/2026/dec/12/the-mackerel-mystery",
    ):
        assert _guardian_skipped(path), path


def test_guardian_business_keeps_business_and_money() -> None:
    for path in (
        "/business/2026/dec/12/ftse-100-closes-higher",
        "/money/2026/dec/12/energy-bills",
        "/business/live/2026/dec/12/markets-live",
    ):
        assert not _guardian_skipped(path), path


def test_health_and_opinion_are_browse_only_topics_with_matching_subtopics() -> None:
    for topic, minimum in (("health", 3), ("opinion", 4)):
        found = [s for s in SOURCES if s.topic == topic]
        assert len(found) >= minimum and {s.subtopic for s in found} == {topic}
