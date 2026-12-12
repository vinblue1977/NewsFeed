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
