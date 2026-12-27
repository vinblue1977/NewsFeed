"""Collect items from many sources: parallel fetch, one failing source never sinks the rest, dedupe, filter, sort."""

import random
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

from ingest.feeds import FeedError, fetch, parse_feed
from ingest.filters import block_reason, host_matches
from ingest.sources import (
    ARS_ENTERTAINMENT_PATH,
    ARS_HEALTH_PATH,
    INDIA_ANGLE,
    NOT_POLITICS_RE,
    NOT_TECH_TITLE,
    NOT_WORLD_PATH,
    NOT_WORLD_TITLE,
    POLITICS_RE,
    SPORT_ANGLE_RE,
    SPORT_LEAK_RE,
    US_STATES,
    WORLD_ANGLE_RE,
    Source,
)

MAX_AGE = timedelta(hours=72)
MAX_AGE_LOCAL = timedelta(days=7)  # a suburb has few stories a day, so Local keeps a week (its Earlier section shows them)
MAX_FUTURE = timedelta(hours=12)  # a small clock or timezone slip is clamped; more than this is bogus and dropped
MAX_PER_SOURCE = 40
# A story a source stops listing is kept this long (while it is younger than MAX_AGE). Many feeds list only their last 20-25
# stories, and which older ones make the cut changes from one fetch to the next (ABC News rotates its list, France 24
# re-dates segments to the top): without this, such a story dropped out of one feed and came back in the next.
UNLISTED_GRACE = timedelta(hours=3)
_DERIVED = ("cluster", "full", "img", "imgAt", "imgFlat", "nopic")  # worked out again each run, never carried over
WORKERS = 8
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})  # a busy or rate-limiting server: worth one more try
RETRY_PAUSE_SECONDS = (1.0, 3.0)  # random, so the retried searches do not all land together again
RUN_BUDGET_SECONDS = 40  # whole run; the Lambda timeout is 90 s and the feed must still be written


PUBLISHER_LIMIT = re.compile(r"(?<![-\w])(?:site|inurl|source):")  # not a negated "-site:" or a word such as "website:"


def _scoped_search(url: str) -> bool:
    """A Google News search whose query already names the places, so its items need no place check. A search limited to one
    publisher (`site:`, `inurl:` or `source:`) is not: Google matches the places anywhere in an article, so its results are
    checked like any feed. The cost is that a story whose headline does not name a place is dropped."""
    parts = urlsplit(url)
    return parts.hostname == "news.google.com" and not PUBLISHER_LIMIT.search(unquote_plus(parts.query).lower())


# Publishers whose coverage is the area itself, taken from what the local searches return. A place-scoped Google News search
# matches the places anywhere in an article, so one of these keeps its story even when the headline names no place; any other
# publisher's story must name one (an out-of-area paper's "Thursday's Scores" or a national wire story does not).
LOCAL_PUBLISHERS = frozenset(
    {
        "dailyherald.com",
        "patch.com",
        "shawlocal.com",
        "wbez.org",
        "suntimes.com",
        "journal-topics.com",
        "lakemchenryscanner.com",
        "wgntv.com",
        "abc7chicago.com",
        "fox32chicago.com",
        "nbcchicago.com",
    }
)
# Never a local news story, whatever the headline says: pages a Local search returned. Applied to searches only: an official feed
# (a village's or a school district's own) may well link its posts to Facebook, and its items are all kept.
LOCAL_SEARCH_NOISE_DOMAINS = frozenset(
    {
        "flowrestling.org",  # wrestling event pages from any state ("How to Watch ... @ ...")
        "tributearchive.com",  # obituary listings
        "echovita.com",  # obituary listings
        "facebook.com",  # a page's post, not a publisher
        "storymaps.arcgis.com",  # a map or project tracker page
        "realtor.com",  # home listings and market blurbs, not local news
        "detroitnews.com",  # a Michigan paper: its "Lincolnshire Country Club" and "Crete" stories are not the Illinois places
    }
)
# Local pages that are not a story: a how-to-watch stream page, a daily cartoon, an obituary listing page.
# A Netflix boxing card is a streaming story that names a Chicago-area place only in passing.
LOCAL_NOISE_TITLE = re.compile(
    r"^how to watch\b|^editorial cartoon\b|\bobituary\s*\||\bnetflix\b.{0,60}\bboxing\b|\bboxing\b.{0,60}\bnetflix\b",
    re.IGNORECASE,
)


def _from_local_publisher(item: dict[str, Any]) -> bool:
    """Whether the item's publisher (the feed's claim, else the link's host) is one of LOCAL_PUBLISHERS. A Google News link is an
    opaque redirect, so the claim (Google's own <source> element) is the only thing to go on there."""
    host = item.get("domain") or urlsplit(item["url"]).hostname or ""
    return host_matches(host, LOCAL_PUBLISHERS)


def _search_noise(item: dict[str, Any]) -> bool:
    """A page that is never a local story: from LOCAL_SEARCH_NOISE_DOMAINS (claimed domain or the link's own host), or one of
    LOCAL_NOISE_TITLE's titles."""
    hosts = [h for h in (item.get("domain"), urlsplit(item["url"]).hostname) if h]
    return any(host_matches(h, LOCAL_SEARCH_NOISE_DOMAINS) for h in hosts) or LOCAL_NOISE_TITLE.search(item["title"]) is not None


def local_sources(urls: Iterable[str], official: Iterable[str] = (), alerts: Iterable[str] = ()) -> list[Source]:
    """Sources for the feed URLs in the location parameter. Their items are kept only if they mention a nearby place, except
    for a Google News search that is already scoped to the places. The `official` feeds (a village's or a school district's own)
    are about the place by origin, so every item is kept: list only place-specific feeds there (see the README). The `alerts`
    feeds are the same, and their items are also marked so the push step can send each one (once)."""
    own = [
        Source(f"local-{i}", _host(u), u, "local", trusted=_scoped_search(u), vetted=_scoped_search(u))
        for i, u in enumerate(urls)
    ]
    given = [
        Source(f"local-official-{i}", _host(u), u, "local", trusted=True, news_only=_is_google_news(u))
        for i, u in enumerate(official)
    ]
    pushed = [
        Source(f"local-alert-{i}", _host(u), u, "local", trusted=True, alert=True, news_only=_is_google_news(u))
        for i, u in enumerate(alerts)
    ]
    return own + given + pushed


_WORD = re.compile(r"[^\W\d_][\w'’]*")  # a word starts with a letter, so "2", "3" and "102" alone are not words


def headline_like(item: dict[str, Any]) -> bool:
    """Whether the title reads as a news headline and not a web page's title. A Google News search of one site returns the site's
    pages too: "Home | Brook Elementary School", "District 999", or just the site name. Looking at the part before any "|" (the
    usual page-title separator, also used as "Headline | Publisher"), a headline has three or more words once the site's name
    is taken out."""
    head = item["title"].split("|", 1)[0]
    source = item.get("source", "")
    if source:
        head = re.sub(re.escape(source), "", head, flags=re.IGNORECASE)
    return len(_WORD.findall(head)) >= 3


# Topic corrections for general outlets whose section feeds carry stray stories: BBC's technology feed files an oil-price story
# under Technology, NPR's top-stories feed (filed as US) carries a foreign election. Conservative on purpose: a story moves only
# when its headline has none of the words that would keep it, and strong words of the other section.
GENERAL_TECH_FEEDS = frozenset({"bbc-tech"})
TECH_WORDS = re.compile(
    r"\b(?:tech\w*|AI|A\.I\.|artificial intelligence|cyber\w*|hack\w*|data|software|apps?|online|internet|digital|chips?"
    r"|semiconductor\w*|computers?|computing|phones?|smartphones?|iPhones?|robot\w*|social media|crypto\w*|bitcoin|algorithm\w*"
    r"|Nvidia|Apple|Google|Meta|Microsoft|Amazon|OpenAI|Anthropic|Tesla|TikTok|Instagram|Facebook|YouTube|ChatGPT|Ofcom"
    r"|breach\w*|websites?|streaming|satellites?|electric|EVs?|batter(?:y|ies)|games?|gaming|space)\b",
    re.IGNORECASE,
)
GAME_WORDS = re.compile(
    r"\b(?:patch(?: notes)?|updates?|Fortnite|Call of Duty|Xbox|PlayStation|Steam|Nintendo|Minecraft|Roblox|Warzone|DLC)\b",
    re.IGNORECASE,
)
BUSINESS_WORDS = re.compile(
    r"\b(?:oil|crude|stocks?|shares|stock market|interest rates?|inflation|central bank|Bank of England|tariffs?|GDP|economy"
    r"|recession|FTSE|Dow|S&P|bond yields?|mortgages?|earnings|profits?)\b",
    re.IGNORECASE,
)
WORLD_WORDS = re.compile(r"\b(?:war|ceasefire|troops|missiles?|invasion|election|prime minister|president)\b", re.IGNORECASE)
GOVERNMENT_WORDS = re.compile(
    r"\b(?:elects?|elected|elections?|votes?|voting|polls|parliament\w*|prime minister|PM|president|vice president"
    r"|government|cabinet|coalition|coup|junta|referendum|king|monarch)\b",
    re.IGNORECASE,
)
# Countries whose names are not also common US words or places ("Georgia", "Jordan", "Chad" and "Turkey" are left out).
FOREIGN_COUNTRY = re.compile(
    r"\b(?:Afghanistan|Argentina|Australia|Austria|Bangladesh|Belarus|Belgium|Bolivia|Brazil|Britain|UK|Bulgaria|Cambodia"
    r"|Canada|Chile|China|Colombia|Croatia|Cuba|Czech Republic|Denmark|Ecuador|Egypt|Ethiopia|Finland|France|Germany|Ghana"
    r"|Greece|Guatemala|Haiti|Honduras|Hungary|India|Indonesia|Iran|Iraq|Ireland|Israel|Italy|Japan|Kenya|Lebanon|Libya"
    r"|Malaysia|(?<!New )Mexico|Myanmar|Nepal|Netherlands|New Zealand|Nicaragua|Nigeria|North Korea|Norway|Pakistan|Peru"
    r"|Philippines|Poland|Portugal|Romania|Russia|Saudi Arabia|Serbia|Somalia|South Africa|South Korea|Spain|Sri Lanka|Sudan"
    r"|Sweden|Switzerland|Syria|Taiwan|Thailand|Tunisia|Ukraine|Venezuela|Vietnam|Yemen|Zimbabwe)(?:'s|’s)?\b"
)
# A foreign nationality ("Serbian explosives factory"). "Indian", "Mexican" and "Turkish" are left out: they are also US things.
FOREIGN_DEMONYM = re.compile(
    r"\b(?:Afghan|Argentin(?:e|ian)|Austrian|Bangladeshi|Belarusian|Belgian|Brazilian|Bulgarian|Cambodian"
    r"|Canadian|Chilean|Chinese|Colombian|Croatian|Cuban|Danish|Ecuadorian|Egyptian|Ethiopian|Finnish|German"
    r"|Ghanaian|Haitian|Hungarian|Indonesian|Iranian|Iraqi|Israeli|Italian|Japanese|Kenyan|Lebanese|Libyan"
    r"|Malaysian|Nepalese|Nigerian|Norwegian|Pakistani|Peruvian|Philippine|Polish|Portuguese|Romanian|Russian|Saudi|Serbian"
    r"|Somali|Sudanese|Swedish|Syrian|Taiwanese|Ukrainian|Venezuelan|Vietnamese|Yemeni)\b"
)
# A disaster or an attack that names its victims: with a foreign country or nationality and no US word, a general US feed's story
# is world news. Looser conflict words (war, attack, drone, protest, crash...) count only beside a country's name, not a
# nationality, which is too often a US resident ("Venezuelan migrants protest", "Chinese drone maker faces ban").
DISASTER_WORDS = re.compile(
    r"\b(?:blasts?|explosions?|explosives|earthquakes?|quakes?|tsunami|floods?|flooding|typhoon|cyclone|air ?strikes?"
    r"|strikes?\s+(?:kills?|killed|hits?)|missiles?|shelling|ceasefire|invasion|massacre|stampede|death toll|bombings?"
    r"|heat ?waves?|cold snaps?|blizzards?|wildfires?|droughts?|hurricanes?|landslides?|monsoon|storms?|heavy rain)\b",
    re.IGNORECASE,
)
CONFLICT_WORDS = re.compile(
    r"\b(?:war|attacks?|troops|drones?|bomb\w*|crash(?:es)?|collapse|hostages?|protests?|protesters|riots?|clashes|strikes?)\b",
    re.IGNORECASE,
)
US_WORDS = re.compile(
    r"\b(?:US|U\.S\.?|USA|America|Americans?|Trump|Biden|Vance|Rubio|Washington|White House|Congress|Senate|Pentagon"
    r"|federal|Democrats?|Republicans?|GOP|D\.C\.?|DC|senators?|lawmakers|governors?|mayors?|Mamdani|Hegseth"
    r"|FBI|ICE|police|sheriff|border|immigra\w+|migrants?|deport\w+|campus|NFL|NBA|MLB|NCAA)\b"
)
US_STATE = re.compile(rf"\b(?:{US_STATES}|Puerto Rico|Guam)\b")  # a story set in a US state or territory is a US story
ROUNDUP = re.compile(r"\bRundown\b|\. And,? ", re.IGNORECASE)  # a headline that bundles several stories: left where it is
# Opinion outlets: their columns about a foreign war are commentary, not world news, so they are never moved to World.
OPINION_FEEDS = frozenset({"slate-politics", "reason", "natreview", "motherjones"})
# A Bollywood story a general World or US feed carries (BBC on Karan Johar): it belongs in Showbiz, not World.
BOLLYWOOD_TITLE = re.compile(
    r"\b(?:Bollywood|Karan Johar|Koffee With Karan|Kabhi Khushi Kabhie Gham|Shah Rukh Khan|Salman Khan|Aamir Khan"
    r"|Amitabh Bachchan)\b",
    re.IGNORECASE,
)
# A hard-news angle on a Bollywood name (a threat, an arrest, a death) stays where the feed put it.
HARD_NEWS_TITLE = re.compile(
    r"\b(?:arrest\w*|court|police|killed|shot|threat\w*|attack\w*|dies|died|death|murder\w*|jail\w*)\b", re.IGNORECASE
)
# Showbiz: the Bollywood feeds also carry Western and South Indian stories, and the publisher's URL section says which.
HOLLYWOOD_PATH = re.compile(r"^/(?:entertainment/(?:english/)?hollywood|hollywood-news)/")
SOUTH_PATH = re.compile(r"^/entertainment/(?:south|tamil|telugu|malayalam|kannada)/")
# Koimoi's other sections. Its TV section mixes Western and Indian shows: only a Western network, streamer or show named in
# the headline moves a story. Korean drama has no tile.
KOIMOI_TV_PATH = re.compile(r"^/television/")
KOIMOI_KOREAN_PATH = re.compile(r"^/korean/")
WESTERN_TV_TITLE = re.compile(
    r"\b(?:HBO|Hulu|Disney\+|Apple TV|Paramount\+|Peacock|BBC|NBC|CBS|AMC|Showtime|Starz|Emmys?|Marvel|Star Wars|Harry Potter"
    r"|Bridgerton|Stranger Things|Game of Thrones|House of (?:the )?Dragon|The Boys|Euphoria|Heated Rivalry|The Last of Us"
    r"|The White Lotus|Severance|Yellowstone|Landman|Grey(?:'|’)?s Anatomy|Doctor Who|Saturday Night Live)(?!\w)",
    re.IGNORECASE,
)
# Western franchises that the two mixed Indian film feeds report outside a Hollywood section ("Avengers India box office").
MIXED_SHOWBIZ_FEEDS = frozenset({"koimoi", "pinkvilla"})
HOLLYWOOD_TITLE = re.compile(
    r"\b(?:Marvel|Avengers|DC Studios|Harry Potter|Bridgerton|Dune(?: Part)? (?:3|Three)|Jumanji|Star Wars)\b", re.IGNORECASE
)
# NFL team names that are not also everyday news words (Bills, Giants, Jets, Chiefs, Lions, Saints and Panthers are left out).
NFL_TEAM = re.compile(
    r"\b(?:Texans|Eagles|Vikings|Commanders|Steelers|Seahawks|49ers|Buccaneers|Bengals|Packers|Cowboys|Broncos|Raiders|Falcons"
    r"|Ravens|Colts|Dolphins|Jaguars|Titans|Rams|Browns)\b"
)
# A cue no other news uses moves a story naming one team; otherwise it takes two team names and a game word ("Porch Raiders
# Beat Holiday Rush" and "Jaguars and Dolphins ... listed as threatened" are not football).
NFL_CUE = re.compile(r"\b(?:NFL|AFC|NFC|[Qq]uarterback|[Tt]ouchdowns?|[Pp]layoff (?:race|berth|spot))\b")
NFL_GAME_WORD = re.compile(
    r"\b(?:loss(?:es)?|wins?|beat(?:s|ing)?|defeats?|games?|season|overtime|rout|playoffs?)\b", re.IGNORECASE
)
# The Times of India top stories carry world science too; one with no Indian angle goes to Science. An Indian story often names
# only a state, city, mission or landscape.
_INDIAN_PLACES = (
    r"Andhra|Arunachal|Assam|Bihar|Chhattisgarh|Goa|Gujarat|Haryana|Himachal|Jharkhand|Karnataka|Kerala|Madhya Pradesh"
    r"|Maharashtra|Manipur|Meghalaya|Mizoram|Nagaland|Odisha|Punjab|Rajasthan|Sikkim|Tamil Nadu|Telangana|Tripura"
    r"|Uttar Pradesh|Uttarakhand|West Bengal|Kashmir|Ladakh|Andaman|Nicobar|Lakshadweep|Bengaluru|Bangalore|Chennai"
    r"|Hyderabad|Kolkata|Pune|Ahmedabad|Jaipur|Lucknow|Kochi|Guwahati|Bhopal|Nagpur|Indore|Patna|Mysuru|Thiruvananthapuram"
    r"|Varanasi|Chandigarh|Sriharikota|Himalaya\w*|(?:Western|Eastern) Ghats|Aravallis?|Sundarbans|Thar Desert|Ganga|Ganges"
    r"|Brahmaputra"
)
_INDIAN_SCIENCE_NAMES = r"ISRO|IIT|IISc|TIFR|DRDO|CSIR|ICMR|Chandrayaan|Gaganyaan|Mangalyaan|Aditya-L1|PSLV|GSLV|AstroSat"
INDIAN_SCIENCE = re.compile(rf"\b(?:{INDIA_ANGLE}|Indians?|{_INDIAN_PLACES}|{_INDIAN_SCIENCE_NAMES})\b")
# The sub-topic a moved story takes on.
MOVED_SUBTOPIC = {"entertainment": "bollywood", "sports": "nfl", "science": "science"}


def showbiz_section(item: dict[str, Any]) -> str | None:
    """For a story filed as Bollywood: "hollywood" or "south" when its URL section (or, in a mixed feed, a Western franchise in
    its headline) says so, "" to drop it (Korean drama), None to leave it."""
    path, title, feed = urlsplit(item["url"]).path, item["title"], item.get("source_id")
    if HOLLYWOOD_PATH.search(path):
        return "hollywood"
    if SOUTH_PATH.search(path):
        return "south"
    if feed == "koimoi" and KOIMOI_KOREAN_PATH.search(path):
        return ""
    if feed == "koimoi" and KOIMOI_TV_PATH.search(path) and WESTERN_TV_TITLE.search(title):
        return "hollywood"
    if feed in MIXED_SHOWBIZ_FEEDS and HOLLYWOOD_TITLE.search(title) and not BOLLYWOOD_TITLE.search(title):
        return "hollywood"
    return None


# CNBC files the daylight-saving politics story under Business; a Business word keeps it.
CNBC_POLITICS_TITLE = re.compile(r"\bdaylight saving\b", re.IGNORECASE)
# A newsletter issue in a local feed ("December Mainstream Newsletter"): a mailing, not a story. A trailing suffix is allowed.
NEWSLETTER_TITLE = re.compile(r"\bnewsletter\b(?:\s*[-–—|:(].*)?$", re.IGNORECASE)


# A local page's generic label, as the whole title ("Holiday Hours"): a notice or menu page that says nothing as a card.
PAGE_LABEL_TITLE = re.compile(
    r"^(?:home(?: ?page)?|(?:holiday |office )?hours|contact us|about us|staff directory|calendar)$", re.IGNORECASE
)
# A school's own page, titled with just its name ("Oakwood Elementary School"). For news_only sources alone, and case-sensitive:
# up to three capitalised name words before the school type, none of them a word that starts a short headline or a news word
# anywhere in the name ("Police Investigate Oakwood High School", "Lockdown Lifted Oakwood High School").
_HEADLINE_STARTS = r"At|Near|Outside|Inside|To|For|From|In|On|New|Fire|Visits?|Opens?|Closes?|Honors?|Welcomes?"
_NEWS_WORDS = r"Police|Lockdown|Lifted|Threat|Investigat\w*|Evacuat\w*|Shooting|Fire|Board|Closed|Closing|Reopen\w*|Students?"
SCHOOL_PAGE_TITLE = re.compile(
    rf"^(?!.*\b(?:{_NEWS_WORDS})\b)(?:(?!(?:{_HEADLINE_STARTS}) )[A-Z][\w.'’-]* ){{1,3}}"
    r"(?:(?:Elementary|Primary|Intermediate|Middle|Junior High|High) School|Early (?:Learning|Childhood) Center)(?:\s*\|.*)?$"
)


def corrected_topic(item: dict[str, Any]) -> str | None:
    """A better topic for a clearly misfiled story, or None to keep its own. Business, then World, for a general outlet's
    technology-feed story with no technology words; World for a US-feed story about a foreign country's government or election
    that does not name the US (or about a disaster, attack or conflict there: "Serbian explosives factory blast"); Showbiz for a
    Bollywood story in a World or US feed (unless it has a hard-news angle); US for CNBC's daylight-saving politics story;
    Sports (NFL) for a game story a US feed files (ABC puts AP recaps under /Politics/); Science for a Times of India science
    story with no Indian angle."""
    title = item["title"]
    if item["topic"] == "us" and not re.search(POLITICS_RE, title, re.IGNORECASE):
        teams = set(NFL_TEAM.findall(title))
        if (teams and NFL_CUE.search(title)) or (len(teams) > 1 and NFL_GAME_WORD.search(title)):
            return "sports"
    if (
        item["topic"] == "india"
        and item.get("source_id") == "toi"
        and urlsplit(item["url"]).path.startswith("/science/")
        and not INDIAN_SCIENCE.search(f"{title} {item.get('summary', '')}")
    ):
        return "science"
    if item["topic"] in ("world", "us") and BOLLYWOOD_TITLE.search(title) and not HARD_NEWS_TITLE.search(title):
        return "entertainment"
    if (
        item["topic"] == "business"
        and str(item.get("source_id", "")).startswith("cnbc")
        and CNBC_POLITICS_TITLE.search(title)
        and not BUSINESS_WORDS.search(title)
    ):
        return "us"
    if item["topic"] == "tech" and item.get("source_id") == "ars" and re.search(ARS_HEALTH_PATH, urlsplit(item["url"]).path):
        return "us"  # Ars Technica's health section (medical bills, the CDC) is US health news
    if item["topic"] == "tech" and item.get("source_id") in GENERAL_TECH_FEEDS and not TECH_WORDS.search(title):
        if BUSINESS_WORDS.search(title):
            return "business"
        if WORLD_WORDS.search(title):
            return "world"
    if (
        item["topic"] == "us"
        and item.get("source_id") not in OPINION_FEEDS
        and not (US_WORDS.search(title) or US_STATE.search(title) or ROUNDUP.search(title))
    ):
        country = FOREIGN_COUNTRY.search(title)
        if country and (GOVERNMENT_WORDS.search(title) or CONFLICT_WORDS.search(title)):
            return "world"
        if (country or FOREIGN_DEMONYM.search(title)) and DISASTER_WORDS.search(title):
            return "world"
    return None


def _not_world(item: dict[str, Any], path_re: re.Pattern[str], title_re: re.Pattern[str], angle_re: re.Pattern[str]) -> bool:
    """A story a wholesale World feed carries that is not world news: its URL section is sport or the arts (unless the headline
    is about politics or regulation), or its headline is a local US incident."""
    title = item["title"]
    if path_re.search(urlsplit(item["url"]).path):
        return not angle_re.search(title)
    return bool(title_re.search(title))


def _leaked(
    item: dict[str, Any], sport: re.Pattern[str], angle: re.Pattern[str], not_tech: re.Pattern[str], ars_ent: re.Pattern[str]
) -> bool:
    """A sports or entertainment story a general US, business or technology feed carries: it has no section of its own, so it is
    dropped. A story with a business, legal, political, crime or streaming-rights angle stays, and so does anything a politics
    feed tagged (the politics check below turns that into a plain US story)."""
    title = item["title"]
    if item["topic"] == "tech":
        if (not_tech.search(title) and not TECH_WORDS.search(title) and not GAME_WORDS.search(title)) or (
            item.get("source_id") == "ars" and ars_ent.search(urlsplit(item["url"]).path)
        ):
            return True  # (a game's "season 2 patch" has tech words and stays)
    return (
        item["topic"] in ("us", "business", "tech")
        and not item.get("subtopic")
        and bool(sport.search(title))
        and not angle.search(title)
    )


def _is_google_news(url: str) -> bool:
    return urlsplit(url).hostname == "news.google.com"


def _host(url: str) -> str:
    """A display name for a feed URL: just the host (never userinfo or port)."""
    host = urlsplit(url).hostname
    return re.sub(r"^www\.", "", host) if host else "local"


_SITE = re.compile(r"(?<![-\w])site:([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)")  # not a "-site:" exclusion; the host only, no path


def status_name(source: Source) -> str:
    """What Settings > Source health calls a feed. A national feed: its name. A local feed: its host, or for a Google News
    search the one publisher it is limited to ("dailyherald.com (Google News)"). Never the rest of the query: that is where the
    nearby places are. `collect` publishes a local feed's name only when the feed produced stories, see there."""
    if source.topic != "local" or not _is_google_news(source.url):
        return source.name
    site = _SITE.search(unquote_plus(urlsplit(source.url).query).lower())
    return f"{site.group(1)} (Google News)" if site else "Google News search"


def _dedupe_key(url: str) -> str:
    """The URL without tracking parameters, fragment and trailing slash, so one story is not shown twice."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(("utm_", "fbclid", "gclid"))])
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), query, ""))


def _mentions(item: dict[str, Any], pattern: re.Pattern[str]) -> bool:
    """Whether the item names a nearby place. Which one is never recorded: the feed is public and must not say where you live."""
    return pattern.search(f"{item['title']} {item['summary']}") is not None


class _Rules:
    """The compiled patterns of the per-story screening, built once per run and shared by `collect` and `carry_over`."""

    def __init__(self) -> None:
        self.politics = re.compile(POLITICS_RE, re.IGNORECASE)
        self.not_politics = re.compile(NOT_POLITICS_RE, re.IGNORECASE)
        self.not_world_path = re.compile(NOT_WORLD_PATH, re.IGNORECASE)
        self.not_world_title = re.compile(NOT_WORLD_TITLE, re.IGNORECASE)
        self.world_angle = re.compile(WORLD_ANGLE_RE)
        self.sport_leak = re.compile(SPORT_LEAK_RE, re.IGNORECASE)
        self.sport_angle = re.compile(SPORT_ANGLE_RE, re.IGNORECASE)
        self.not_tech = re.compile(NOT_TECH_TITLE, re.IGNORECASE)
        self.ars_entertainment = re.compile(ARS_ENTERTAINMENT_PATH)


@cache
def _rules() -> _Rules:
    return _Rules()


# What `screen` says about a story: dropped for good (counted as blocked), dropped by a source or topic rule (counted as
# filtered), or dropped without a count (a local story that names no nearby place).
BLOCKED, FILTERED, UNPLACED = "blocked", "filtered", "unplaced"


def screen(
    item: dict[str, Any], source: Source, rules: _Rules, place_re: re.Pattern[str] | None = None
) -> tuple[str | None, bool]:
    """Every rule a story must pass after its age: the shared filters, then the source's own (local place check, noise pages,
    section and title skips, the world feed's sport and arts, `only_matching`), then the topic fixes (a clearly misfiled story is
    moved, a sports or TV leak from a news feed is dropped, a politics story gets its sub-topic, a sports story a politics feed
    filed is demoted to plain US). Returns (BLOCKED, FILTERED, UNPLACED or None to keep it, whether the story was given another
    topic). It changes `item` in place (topic, sub-topic) exactly as a fresh story is changed, so `carry_over` can run the same
    rules over a story kept from the last feed and a newly shipped rule takes effect on the next run. Only stored fields are
    used."""
    if block_reason(item):
        return BLOCKED, False
    if source.topic == "local" and not source.trusted and not (place_re and _mentions(item, place_re)):
        return UNPLACED, False
    searched = source.topic == "local" and (source.vetted or not source.trusted)  # not an official or alert feed
    if searched and _search_noise(item):
        return FILTERED, False
    if source.vetted and not (_from_local_publisher(item) or (place_re and _mentions(item, place_re))):
        return FILTERED, False  # the search matches places anywhere in an article: an outside paper's story must name one
    if source.topic == "local" and NEWSLETTER_TITLE.search(item["title"]):
        return FILTERED, False
    # an alert feed's notice with a summary keeps its bare title: "Holiday Hours" with the closure dates is worth a push
    if source.topic == "local" and PAGE_LABEL_TITLE.search(item["title"]) and not (source.alert and item["summary"]):
        return FILTERED, False
    if source.news_only and (not headline_like(item) or SCHOOL_PAGE_TITLE.search(item["title"])):
        return FILTERED, False
    if source.skip_path and re.search(source.skip_path, urlsplit(item["url"]).path, re.IGNORECASE):
        return FILTERED, False
    if source.skip_title and re.search(source.skip_title, item["title"]):  # case-sensitive on purpose
        return FILTERED, False
    if source.topic == "world" and _not_world(item, rules.not_world_path, rules.not_world_title, rules.world_angle):
        return FILTERED, False  # sport, music, arts or a local US incident from a wholesale world feed: no other home
    if source.only_matching and not re.search(source.only_matching, f"{item['title']} {item['summary']}", re.IGNORECASE):
        return FILTERED, False
    moved = False
    if topic := corrected_topic(item):
        item["topic"] = topic
        item.pop("subtopic", None)  # the source's sub-topic belongs to the section the story left
        if topic in MOVED_SUBTOPIC:
            item["subtopic"] = MOVED_SUBTOPIC[topic]
        moved = True
    if item.get("subtopic") == "bollywood":
        section = showbiz_section(item)
        if section == "":
            return FILTERED, moved
        if section:
            item["subtopic"] = section
            moved = True  # a duplicate must not tag it for another section
    if _leaked(item, rules.sport_leak, rules.sport_angle, rules.not_tech, rules.ars_entertainment):
        return FILTERED, moved  # sport or a TV recap in a news or technology feed: no section of its own
    if item["topic"] == "us" and not item.get("subtopic") and rules.politics.search(item["title"]):
        item["subtopic"] = "politics"  # a politics story from a general US feed still lands in the politics sections
    title = item["title"]
    if (
        item["topic"] == "us"
        and item.get("subtopic") == "politics"
        and rules.not_politics.search(title)
        and not rules.politics.search(title)
    ):
        item.pop("subtopic")  # a sports or entertainment story a politics feed filed under its section: a plain US story
    return None, moved


def collect(
    sources: Iterable[Source],
    nearby: Iterable[str] = (),
    *,
    now: datetime | None = None,
    fetcher: Callable[[str], bytes] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (items newest first, per-source status). Local items must mention one of `nearby`,
    unless their source is trusted (a search the query already scoped). The place that matched is never recorded."""
    now = now or datetime.now(UTC)
    fetcher = fetcher or fetch  # looked up at call time, so tests can replace the module's fetch
    places = {p for p in nearby if p}
    place_re = re.compile(r"(?<!\w)(" + "|".join(re.escape(p) for p in places) + r")(?!\w)", re.IGNORECASE) if places else None

    def run(source: Source) -> tuple[Source, list[dict[str, Any]], str | None]:
        def once() -> tuple[Source, list[dict[str, Any]], str | None]:
            return source, parse_feed(fetcher(source.url), source), None

        try:
            try:
                return once()
            except FeedError as exc:
                # Google News answers a burst of searches (the local ones run together) with an occasional 429 or 503:
                # one retry after a short random pause usually gets through.
                if urlsplit(source.url).hostname != "news.google.com" or exc.status not in RETRY_STATUSES:
                    raise
                time.sleep(random.uniform(*RETRY_PAUSE_SECONDS))  # noqa: S311  (jitter, not security)
                return once()
        except FeedError as exc:
            return source, [], str(exc)
        except Exception as exc:  # (one bad feed, whatever it raises, must not sink the run)
            return source, [], f"unexpected {type(exc).__name__}"

    sources = [s for s in sources if s.enabled]
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = [(source, pool.submit(run, source)) for source in sources]
    wait([f for _, f in futures], timeout=RUN_BUDGET_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)  # stragglers are abandoned, not waited for
    results = [f.result() if f.done() else (source, [], "timed out") for source, f in futures]

    rules = _rules()
    items: dict[str, dict[str, Any]] = {}
    by_headline: dict[tuple[str, str], dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    moved: set[str] = set()  # ids of stories given a corrected topic: a duplicate must not tag them for the old section
    status: dict[str, dict[str, Any]] = {}
    for source, parsed, error in results:
        kept = 0
        blocked = 0
        filtered = 0
        duplicates = 0
        for item in sorted(parsed, key=lambda i: i["published"], reverse=True):
            if kept >= (source.max_items or MAX_PER_SOURCE):  # the cap counts stories that survive the filters, not raw entries
                break
            published = datetime.fromisoformat(item["published"])
            if now - published > (MAX_AGE_LOCAL if source.topic == "local" else MAX_AGE):
                continue
            if published - now > MAX_FUTURE:
                continue
            if published > now:  # a small clock or timezone slip: never show a story from the future
                item["published"] = now.isoformat(timespec="seconds")
            verdict, retopiced = screen(item, source, rules, place_re)
            if retopiced:
                moved.add(item["id"])  # a duplicate must not tag the story for the section it left
            if verdict == BLOCKED:
                blocked += 1
                continue
            if verdict == FILTERED:  # counted as "filtered": a source or topic rule dropped it
                filtered += 1
                continue
            if verdict == UNPLACED:
                continue
            key = _dedupe_key(item["url"])
            same_headline = (item["source"].lower(), item["title"].lower())  # a direct feed and Google News carry one story
            # The same id under another URL: a publisher that lists a story twice, once at its old address (feeds.story_key).
            seen = items.get(key) or by_headline.get(same_headline) or by_id.get(item["id"])
            if seen is not None:
                if item.get("subtopic") and not seen.get("subtopic") and seen["id"] not in moved:
                    seen["subtopic"] = item["subtopic"]  # first seen in a general feed: it still gets the sub-topic tag
                if source.alert:
                    seen["_alert"] = True  # the village's own alert for a story another feed carried first is still an alert
                duplicates += 1  # fetched fine, but another feed had the story first: Settings must not call this feed empty
                continue
            if source.alert:
                item["_alert"] = True  # private: build_feed takes it off again before anything is written
            items[key] = item
            by_headline[same_headline] = item
            by_id[item["id"]] = item
            kept += 1
        status[source.id] = {
            # A local feed is named only when it produced stories: that name already shows on them. A silent local feed's host
            # (a village or school site) could give away the town, so it stays unnamed and Settings shows its position instead.
            **({"name": status_name(source)} if source.topic != "local" or kept else {}),
            "ok": error is None,
            "items": kept,
            **({"blocked": blocked} if blocked else {}),
            **({"filtered": filtered} if filtered else {}),
            **({"duplicates": duplicates} if duplicates else {}),
            **({"error": error} if error else {}),
        }
    return sorted(items.values(), key=lambda i: i["published"], reverse=True), status


def carry_over(
    items: list[dict[str, Any]],
    status: dict[str, dict[str, Any]],
    previous: Iterable[Any],
    now: datetime | None = None,
    *,
    sources: Iterable[Source],
) -> int:
    """Add to `items` (newest first) the stories of the feed written last time that their source, fetched fine this run, no
    longer lists, for UNLISTED_GRACE after it first missed them (`unlisted`), within MAX_AGE and MAX_PER_SOURCE, and only
    if they still pass the filters: the same `screen` a fresh story goes through (given `sources`, to look each story's source
    up by id), so a rule shipped since the story was first listed drops it, or moves it to another topic, on the next run
    and not when the grace runs out (`sources` is required, so a caller cannot silently skip this). A story whose source is not
    in `sources` only gets the shared filters; every source that was fetched is in it. Local stories are not carried
    over (each run re-checks them against the nearby places). A story listed again loses its `unlisted` mark. Returns how many
    were added."""
    now = now or datetime.now(UTC)
    known = {s.id: s for s in sources}
    rules = _rules()
    fetched = {sid for sid, s in status.items() if s.get("ok")}
    ids = {i["id"] for i in items}
    keys = {_dedupe_key(i["url"]) for i in items}
    headlines = {(i["source"].lower(), i["title"].lower()) for i in items}
    per_source: dict[str, int] = {}
    for i in items:
        per_source[i["source_id"]] = per_source.get(i["source_id"], 0) + 1
    fields = ("id", "title", "url", "summary", "published", "source", "source_id", "topic")
    added = 0
    for old in previous:
        if not isinstance(old, dict) or not all(isinstance(old.get(f), str) for f in fields):
            continue
        cap = (known[old["source_id"]].max_items if old["source_id"] in known else None) or MAX_PER_SOURCE
        if old["topic"] == "local" or old["source_id"] not in fetched or per_source.get(old["source_id"], 0) >= cap:
            continue
        if old["id"] in ids or _dedupe_key(old["url"]) in keys or (old["source"].lower(), old["title"].lower()) in headlines:
            continue
        try:
            published = datetime.fromisoformat(old["published"])
            unlisted = datetime.fromisoformat(old["unlisted"]) if isinstance(old.get("unlisted"), str) else now
        except ValueError:
            continue
        if published.tzinfo is None or unlisted.tzinfo is None:
            continue
        if now - published > MAX_AGE or now - unlisted > UNLISTED_GRACE:
            continue
        item = {k: v for k, v in old.items() if k not in _DERIVED}
        source = known.get(item["source_id"])
        if item.get("subtopic") == "gadgets":
            del item["subtopic"]  # the removed Gadgets tile: a general feed's story may still carry its tag
        if source is not None and source.subtopic and source.topic == item["topic"]:
            item["subtopic"] = source.subtopic  # a source moved to another tile takes its stored stories with it
        if source is None:
            if block_reason(item):
                continue
        elif screen(item, source, rules)[0]:  # (it may also come back moved to another topic)
            continue
        item["unlisted"] = unlisted.isoformat(timespec="seconds")
        items.append(item)
        ids.add(item["id"])
        keys.add(_dedupe_key(item["url"]))
        headlines.add((item["source"].lower(), item["title"].lower()))
        per_source[item["source_id"]] = per_source.get(item["source_id"], 0) + 1
        added += 1
    items.sort(key=lambda i: i["published"], reverse=True)
    return added
