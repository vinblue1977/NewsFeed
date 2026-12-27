"""Item filters: paywalled publishers, low-value noise, promotional posts, and known paid-content URL patterns.

Free articles only (see PLAN.md). Paywall status cannot be detected from a feed, so this is a block list plus a few
URL patterns, extended by hand when a source turns out to be gated. Metered sources are kept and flagged instead.
"""

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

# Hard paywalls: never shown, whichever feed (or Google News result) carries them.
PAYWALLED_DOMAINS = frozenset(
    {
        "nytimes.com",
        "wsj.com",
        "washingtonpost.com",
        "ft.com",
        "bloomberg.com",
        "economist.com",
        "barrons.com",
        "chicagotribune.com",
        "theathletic.com",
        "newyorker.com",
        "thetimes.co.uk",
        "telegraph.co.uk",
        "theinformation.com",
        "businessinsider.com",
    }
)

# Not paywalled, but never worth a card: obituaries, school-sports score boxes, wire press releases, English Lincolnshire papers.
NOISE_DOMAINS = frozenset(
    {
        "legacy.com",
        "maxpreps.com",
        "financialcontent.com",
        "prnewswire.com",
        "businesswire.com",
        "globenewswire.com",
        "einpresswire.com",
        "openpr.com",
        "dignitymemorial.com",
        # England, not the Illinois village: the place name "Lincolnshire" also matches the county's papers
        "lincolnshireworld.com",
        "lincolnshirelive.co.uk",
        "lincolnshirereporter.co.uk",
        "thelincolnite.co.uk",
        "bostonstandard.co.uk",
        "granthamjournal.co.uk",
    }
)

# (domain, path regex) for paid sections inside an otherwise free site. Best effort: the patterns are the sites' own
# URL conventions for subscriber content, and none appeared in the feeds when this was written.
PAID_PATHS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("economictimes.indiatimes.com", re.compile(r"/prime/|/et-prime/", re.IGNORECASE)),
    ("espn.com", re.compile(r"/insider/|/espn-plus/|/espnplus/", re.IGNORECASE)),
    ("politico.com", re.compile(r"/pro/", re.IGNORECASE)),
)


# (domain, path regex) for sections of a news site that are not news: shopping and deal posts, a stock-picking club's own trades,
# fantasy-sports advice and evergreen teaching pages.
NOISE_PATHS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cnbc.com", re.compile(r"^/investingclub/", re.IGNORECASE)),  # CNBC Investing Club: "We're trimming our position in..."
    ("nbcnews.com", re.compile(r"^/select/", re.IGNORECASE)),  # NBC Select: shopping
    ("cnn.com", re.compile(r"/cnn-underscored/", re.IGNORECASE)),  # CNN Underscored: shopping
    ("espn.com", re.compile(r"^/fantasy/", re.IGNORECASE)),
    ("nfl.com", re.compile(r"^/news/nfl-fantasy-", re.IGNORECASE)),
    (
        "nasa.gov",
        re.compile(r"/(?:[a-z]+-)*stem/", re.IGNORECASE),
    ),  # "1900 Aircraft Interactive", "Unpowered Aircraft (1900-1902)"
    ("thehindu.com", re.compile(r"^/newsletter/", re.IGNORECASE)),  # a newsletter digest: "Here are the big stories from..."
)

# Any site's shopping sections: a whole path segment, so "/news/best-deal-for-farmers" is not one.
PROMO_PATH = re.compile(r"/(?:deals|coupons?|shopping|sponsored|partner-content|paid-content)/", re.IGNORECASE)

# Titles of deal, sale and gift-guide posts. Narrow on purpose: "deal" and "sale" alone are news words ("trade deal", "arms
# sale"); these need a price cut, a "Deals:" label or a gift list.
PROMO_TITLE = re.compile(
    r"^deals?:"
    r"|\b\d{1,2}% off\b(?! (?:its|their|the|record|all-time|highs?|peaks?|lows?|levels?)\b)"  # not "shares 5% off their high"
    r"|[$£€]\d[\d,.]* off\b|[$£€]\d[\d,.]* discount\b|\bsave up to \d{1,2}%|^save \d{1,2}% on\b"
    r"|\bprices from [$£€]\d"
    r"|\bBOGO\b|\bpromo codes?\b|\bcoupon codes?\b|\bgift guide\b|^sponsored:|\(sponsored\)"
    r"|\bon sale (?:from|for|now|right now|ahead|at)\b"
    r"|\bBlack Friday price\b|\bstocking stuffers\b|\bgifts under [$£€]\d|\bdiscounts? on Amazon\b"
    r"|\bbest (?!time\b).{0,60}\bto buy\b"  # not "the best time to buy a house"
    r"|^\d+\+ .{0,40}\bgifts\b|^(?:the )?best .{0,60}\bgifts\b|\blast-minute gifts\b"
    # "Save $750 on the Asus V16 at Best Buy": a shop or a product, so "Save $35 on insulin" stays
    r"|^save [$£€]\d[\d,]*(?:\.\d\d)? on\b(?=.*(?:\bat (?:Amazon|Best Buy|Walmart|Target|Costco|Newegg|Home Depot|B&H)\b"
    r"|\b(?:laptops?|gaming PCs?|TVs?|monitors?|headphones|earbuds|tablets?|iPads?|MacBooks?|SSDs?)\b))"
    # "Score a $300 saving on...": deal wording, not just a dollar figure
    r"|^score (?:a|an|this|these|\d+[GT]B)\b(?=.*[$£€]\d)(?=.*\b(?:saving|discount|deal|cheaper|bundle|off)\b)"
    # "knocking 80 percent off select..." (not "knocking 8% off its market value")
    r"|\bknocking (?:more than |up to |over )?\d{1,2}(?:%| percent) off (?:select|these|this|a range of)\b"
    r"|\bstocks? to buy\b.{0,30}\bcheck (?:the )?(?:full )?list\b",  # "Top stock to buy - check list"
    re.IGNORECASE,
)
# CNBC Investing Club's own trades, also when the link is a Google News one (the URL path check then cannot see them).
CLUB_TITLE = re.compile(r"\bwe(?:'|’)re (?:buying|trimming|selling|adding to|exiting)\b|\bour position\b", re.IGNORECASE)

_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"

# Titles that are never a story: a site's daily roundup, an obituary listing, a game's schedule page, a live-stream page.
NOISE_TITLE = re.compile(
    r"^[\w .'’&-]{2,30} Daily: " + _MONTH + r" \d{1,2}, \d{4}\b"  # "9to5Mac Daily: December 11, 2026 – ..."
    r"|\bObituary(?: \(\d{4} ?- ?\d{4}\))? [-|] [^-|]+, [A-Z]{2}$"  # "Lois Starkey Obituary - Arlington Heights, IL" (or "|")
    r"|\svs\.? .+ - " + _MONTH + r" \d{1,2}, \d{4}$"  # "Grayslake Central vs Buffalo Grove Girls Basketball - Nov 21, 2026"
    r"|^LIVE: [\w ]+ Live$"  # "LIVE: ABC News Live", the channel's stream
    # clickbait openers that say nothing about the story: "You'll Never Guess Why ...", "You Won't Believe ..." (any case, with or
    # without a leading quote). A quoted headline that opens this way is dropped too, an accepted trade-off.
    r"|(?i:^[\s\"'“‘]*you(?:['’](?:ll|d)| will| would)? (?:never|not) (?:guess|believe)\b"
    r"|^[\s\"'“‘]*you (?:won|wouldn|can)['’]t (?:guess|believe)\b)"
)

# Guides and live pages that are not stories: "How to watch ..." viewing guides, "live stream, can I watch free?" explainers,
# lists of what is new on a streaming service, shopping listicles ("... You Can Buy In 2026"), and live-blog or live-video pages
# (a "– US politics live" suffix, a "LIVE:" or "WATCH LIVE:" prefix, "Tyson Fury vs Anthony Joshua LIVE: ..."). The articles
# cover the same news. "livestreamed" (a verb in a headline) and "Live Results:" (an election page) do not match.
GUIDE_TITLE = re.compile(
    r"^how to watch\b.{0,140}(?:\bonline\b|\bstreams?\b|\bfree\b|from anywhere"
    r"|\bon (?:apple tv|netflix|peacock|prime|max|hulu|tv|abc|nbc|cbs|fox|espn)"
    r"|\blive\b|tonight|today|this weekend|tv schedule)"
    r"|\blive ?stream\s*[—–:-]\s*(?:can i|how (?:to|do i)|where to|watch|free)"  # "... live stream — can I watch for free?"
    r"|^\d{1,2} new (?:to|on) (?:netflix|prime video|max|hulu|disney\+?|apple tv\+?|peacock|paramount\+?)\b"
    r"|^\d{1,3} (?:of the )?(?:least|most|best|worst|cheapest) .{0,80}\byou can buy\b",
    re.IGNORECASE,
)
_LIVE_SECTION = (
    r"(?:(?:US|UK|Australia|Europe|World|Middle East|Ukraine|Gaza|Business|Politics|Sport|News|Cricket|Football|Economy"
    r"|Markets)\s+)*"
)
LIVE_TITLE = re.compile(
    r"\s[–—-]\s" + _LIVE_SECTION + r"live$"  # "... – US politics live"
    r"|\s[–—-]\s(?:latest|live) (?:news|updates?)$"  # "... – latest news" (a Guardian live blog)
    r"|^(?:watch live|live updates?)\s*[:|]"  # "WATCH LIVE: ...", "LIVE UPDATES | ..."
    r"|^live:\s",  # "LIVE: Officials give update ..."
    re.IGNORECASE,
)
# Capitals only: "where we live: ..." is a headline. "Tyson Fury vs Anthony Joshua LIVE: ...".
LIVE_CAPS_TITLE = re.compile(r"^[^:]{3,60}\sLIVE:\s")

# Holiday-event guides ("July 4th fireworks near me") that a local search keeps returning all year. Holiday -> its month.
SEASONAL = (
    (re.compile(r"\b(?:July 4th|4th of July|Fourth of July|Independence Day)\b", re.IGNORECASE), 7),
    (re.compile(r"\bMemorial Day\b", re.IGNORECASE), 5),
    (re.compile(r"\bLabor Day\b", re.IGNORECASE), 9),
    (re.compile(r"\bHalloween\b", re.IGNORECASE), 10),
    (re.compile(r"\bSt\.? Patrick'?s Day\b", re.IGNORECASE), 3),
)
SEASON_MONTHS = 2  # a holiday story more than this many months from the holiday is out of season


def _out_of_season(item: dict[str, Any]) -> bool:
    """A Local story about a holiday that is months away (or months past): an evergreen guide, not news."""
    if item.get("topic") != "local" or not item.get("published"):
        return False
    month = datetime.fromisoformat(item["published"]).month
    for pattern, holiday in SEASONAL:
        if pattern.search(item.get("title", "")):
            gap = abs(month - holiday)
            return min(gap, 12 - gap) > SEASON_MONTHS
    return False


# A video page (ABC, CBS, NBC, BBC, France 24, The Guardian, Politico, Al Jazeera...). One without a summary is a bare
# clip with nothing to read: dropped. One with a summary stays, folded into its article's story when there is one (cluster.py).
VIDEO_PATH = re.compile(r"/videos?/", re.IGNORECASE)

# Video pages that do have a summary but are still only a clip or a whole broadcast: "WATCH: ..." (ABC), "... – video"
# (The Guardian). A "WATCH:" article outside a video path (PBS) stays.
CLIP_TITLE = re.compile(r"^watch:|\s[–—-]\svideo$", re.IGNORECASE)
# Whole-show and podcast pages: "12/22: CBS Evening News", "Dec. 22, 2026 - Full Show", "... – podcast".
EPISODE_TITLE = re.compile(
    r"^\d{1,2}/\d{1,2}: (?:CBS (?:Evening News|Mornings|Morning News|Weekend News)|Face The Nation|Sunday Morning)$"
    r"|\s[–—-]\s(?:full (?:show|episode|broadcast)|podcast)$",
    re.IGNORECASE,
)
# (domain, pattern) for one site's own shapes. BBC Sounds is audio; 9to5 sites label their shows "... Podcast: ..." (elsewhere
# those words can be news: "... on Rogan Podcast: ..."); MarketWatch's reader-question advice columns are first-person
# questions: "My brother is broke... Am I selfish to object?"
SITE_NOISE_PATHS = (("bbc.co.uk", re.compile(r"^/sounds/")), ("bbc.com", re.compile(r"^/sounds/")))
SITE_NOISE_TITLES = (
    ("9to5mac.com", re.compile(r"^[^:]{0,40}\bPodcast:")),
    ("9to5google.com", re.compile(r"^[^:]{0,40}\bPodcast:")),
    (
        "marketwatch.com",
        re.compile(
            r"^(?:I(?![- ]bonds?\b)|My)\b.*\?$"  # "I retired at 45... Why can I only...?"
            # a quoted opener is often a market quote ("‘I see no bubble’: ..."), so it needs a family member or an age
            r"|^[‘“\"'](?:My (?:husband|wife|partner|son|daughter|brother|sister|mother|father|mom|dad|parents|friend|boss)"
            r"|I(?:’m|'m| am) \d|I feel)\b.*\?$"
            # the closing question is the reader's own: "Am I selfish to object?", "...empty my bank account?", "Should we?"
            r"|(?:\b(?:[Aa]m|[Dd]o|[Ss]hould|[Cc]an) I\b|\b[Ss]hould we\b|\bmy\b)[^?.!:]*\?$"
        ),
    ),
)

_PROMO_SITES = frozenset({"cnbc.com", "nbcnews.com", "cnn.com"})


NON_LATIN_SHARE = (
    0.15  # of a headline's letters: past this it is in another script (Tamil, Hindi...), even with English names in it
)


def _not_english(title: str) -> bool:
    """Whether a headline is mostly in a non-Latin script. The app is English-only, and Indian outlets' South and Hindi feeds
    sometimes carry local-language headlines. Latin letters with accents (up to U+024F) still count as Latin."""
    letters = [c for c in title if c.isalpha()]
    foreign = sum(ord(c) > 0x24F and not 0x1E00 <= ord(c) <= 0x1EFF for c in letters)  # 1E00-1EFF: Latin (Vietnamese, Welsh)
    return bool(letters) and foreign / len(letters) > NON_LATIN_SHARE


def low_value_reason(item: dict[str, Any], domains: list[str], path: str) -> str | None:
    """'promo' for shopping, deal and stock-club posts, 'noise' for other non-stories (a bare video among them), or None."""
    title = item.get("title", "")
    if PROMO_PATH.search(path) or PROMO_TITLE.search(title):
        return "promo"
    for domain in domains:
        if host_matches(domain, {"cnbc.com"}) and CLUB_TITLE.search(title):
            return "promo"
        for site, pattern in NOISE_PATHS:
            if host_matches(domain, {site}) and pattern.search(path):
                return "promo" if site in _PROMO_SITES else "noise"
        if any(host_matches(domain, {site}) and pattern.search(path) for site, pattern in SITE_NOISE_PATHS):
            return "noise"
        if any(host_matches(domain, {site}) and pattern.search(title) for site, pattern in SITE_NOISE_TITLES):
            return "noise"
    if EPISODE_TITLE.search(title) or (VIDEO_PATH.search(path) and CLIP_TITLE.search(title)):
        return "noise"
    if _not_english(title):
        return "noise"
    if GUIDE_TITLE.search(title) or LIVE_TITLE.search(title) or LIVE_CAPS_TITLE.search(title):
        return "noise"
    if NOISE_TITLE.search(title) or _out_of_season(item) or (VIDEO_PATH.search(path) and not item.get("summary")):
        return "noise"
    return None


def host_matches(host: str, domains: frozenset[str] | set[str]) -> bool:
    """True if `host` is one of `domains` or a subdomain of one."""
    host = host.lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in domains)


def block_reason(item: dict[str, Any]) -> str | None:
    """Why an item must not be shown ('paywalled', 'noise' or 'promo'), or None. Uses the item's `domain`, URL and title."""
    # Check the claimed domain and the link's own host: a Google News item's <source> is attacker-controlled.
    domains = [d for d in (item.get("domain"), urlsplit(item["url"]).hostname) if d]  # claimed domain first: deterministic
    path = urlsplit(item["url"]).path
    for domain in domains:
        if host_matches(domain, PAYWALLED_DOMAINS):
            return "paywalled"
        if host_matches(domain, NOISE_DOMAINS):
            return "noise"
        for site, pattern in PAID_PATHS:
            if host_matches(domain, {site}) and pattern.search(path):
                return "paywalled"
    return low_value_reason(item, domains, path)
