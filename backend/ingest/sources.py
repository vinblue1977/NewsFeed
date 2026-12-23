"""The national source list. Each source has an `enabled` flag, so dropping a noisy one is a one-line change.

Local feeds are not here: their URLs live in the SSM location parameter (see config.py).
`metered` marks sources that may show a soft paywall after a few free reads: kept, but flagged in the feed JSON.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    url: str
    topic: str  # us | world | india | sports | tech | business | entertainment | science | health | opinion | local | chicago
    subtopic: str | None = None  # a Browse tile: sports, tech or business ids, e.g. nfl, gadgets, science, opinion, bollywood
    enabled: bool = True
    metered: bool = False
    headline_only: bool = False  # Google News `site:` feeds: title, source and link, no summary
    site: str | None = None  # Google News `site:` query: the publisher's domain when an item has no <source>
    trusted: bool = (
        False  # a Google News search already scoped to the places (not one limited to a publisher): skip the place filter
    )
    vetted: bool = (
        False  # a trusted place-scoped search that still keeps only a local publisher's items or ones that name a place
    )
    sitemap: bool = False  # the URL is a Google News sitemap (title, link, time), not RSS or Atom
    news_only: bool = False  # a Google News search of one site: keep only headline-like titles, not the site's page titles
    alert: bool = False  # an official alert feed: each new item is pushed (see ingest.push); items carry a private `_alert` flag
    only_matching: str | None = (
        None  # regex: keep an item only when its title or summary matches (a mixed feed narrowed to one theme)
    )
    skip_path: str | None = (
        None  # regex on the article URL's path: drop sections that are not this topic (a front page that carries world news)
    )
    skip_title: str | None = (
        None  # case-sensitive regex on the title: drop stories about another country (US politics in an India feed)
    )
    max_items: int | None = None  # keep only this many (newest first) instead of MAX_PER_SOURCE: a broad search that floods a tab


# Site sections that are not India news. The big Indian front pages also carry US, world, sports and lifestyle stories; their
# URLs name the section, so those are dropped (the World, US and Sports tabs have their own feeds for them).
NOT_INDIA_PATH = (
    r"^/(world|world-news|sports|entertainment|life-style|lifestyle)(/|$)"
    r"|^/news/(us-news|world|world-news)(/|$)"
    r"|^/article/(world|sports|lifestyle|entertainment)(/|$)"
    r"|^/article/explained/explained-global(/|$)"
    r"|^/news/trends(/|$)"
)

# US stories that arrive through India sections (TOI files "US Democrats win the House" under India business). A story with an
# India angle is kept ("India-US trade deal", "Sensex tracks Wall Street", "Trump's H-1B fee hits Indian techies"): the lookahead
# fails the match when the title names India, an Indian market term or a leader. Case-sensitive, so "us" the pronoun never
# matches (an all-caps title is the one gap); "Congress" is left alone, it is an Indian party.
INDIA_ANGLE = r"India|Sensex|Nifty|Rupee|RBI|Dalal|Modi|Jaishankar|Delhi|Mumbai"
NOT_INDIA_TITLE = (
    rf"^(?!.*(?:{INDIA_ANGLE})).*(?:\bUS\b|\bU\.S\.|\bTrump\b|White House|Wall Street|\bDemocrats?\b|\bRepublicans?\b|\bUSA\b"
    r"|\bAmerica(?:n|ns)?\b)"
)


# Words that mark a US politics story. The politics feeds are tagged `politics` wholesale; a story from a general US feed is
# tagged, and a story from a mixed publisher is kept, only when it matches.
POLITICS_RE = (
    r"\b(Congress(?:ional)?|Senate|Senators?|House (?:Republicans?|Democrats?|Speaker|vote)|White House|Trump|Biden|Vance"
    r"|Supreme Court|GOP|Republicans?|Democrats?|lawmakers?|Capitol Hill|midterms?|filibuster|impeach\w*|Speaker Johnson"
    r"|Schumer|Thune|Pelosi)\b"
)


# Sports and entertainment words. A politics feed is tagged `politics` wholesale, but a wire story is filed under the feed's
# section, not its subject (ABC files an NFL game recap under /Politics/), so a headline with these words and none of
# POLITICS_RE's is not politics. Leagues, sports terms and a few team names that mean nothing else; a word that is also a place, a
# name or a bid (Olympics, Browns, Cubs) would demote real stories, so it is left out. A miss stays as it was.
NOT_POLITICS_RE = (
    r"\b(NFL|NBA|WNBA|MLB|NHL|MLS|NCAA|UFC|MMA|NASCAR|Super Bowl|World Series|Stanley Cup|March Madness|playoffs?"
    r"|quarterbacks?|linebackers?|touchdowns?|Vikings|Steelers|Seahawks|49ers|Buccaneers|Bengals|box office)\b"
)


# Sports and entertainment stories a general US, business or technology feed carries (a World Cup draw in NPR's top stories, a
# TV season recap in a gadget feed). They have no other home (the Sports tab is NFL, cricket and tennis only), so they are
# dropped, unless the headline has a business, legal, political, crime or streaming-rights angle ("MLB lockout", "Netflix wins
# World Cup rights", "UFC fighters charged"): that is news about the sport, not the sport.
# NFL words are left out on purpose: the Sports tab covers the NFL, so an NFL story is not one without a home.
SPORT_LEAK_RE = (
    r"\b(?:World Cup|FIFA|Premier League|Champions League|NBA|WNBA|MLB|NHL|MLS|NCAA|UFC|MMA|NASCAR|World Series|Stanley Cup"
    r"|March Madness)\b"
)
SPORT_ANGLE_RE = (
    r"\b(?:lockouts?|unions?|strike|rights|paywalls?|antitrust|lawsuits?|sues?|sued|charged|charges|plea|guilty"
    r"|indicted|gambling|betting|arrests?|arrested|bankrupt\w*|billions?|millions?|stocks?|shares|earnings|tariffs?|bans?"
    r"|banned|visas?|sanctions?|Congress|Senate|Trump|courts?|tax\w*|Netflix|Amazon|Fox|ESPN|stream\w*|broadcast\w*"
    r"|boycott\w*|investigat\w*|probes?|scheme|fixing|rigging|fraud|dies|dead|death|killed|shootings?)\b"
)
# A TV or film recap in a technology feed ("'Percy Jackson' season 3 ending explained"), and the Ars Technica sections that
# are not technology.
NOT_TECH_TITLE = r"\b(?:season \d+|ending explained|series finale|season finale|episode \d+)\b"
ARS_ENTERTAINMENT_PATH = r"^/culture/"  # film and TV reviews and recaps
ARS_HEALTH_PATH = r"^/health/"  # US health news (medical bills, the CDC): a US story, not a technology one


# Wholesale World feeds (Al Jazeera, France 24, the Guardian's world feed) also carry sport, music and arts, and the odd local US
# fire. The URL names the section, which is a reliable signal; the Sports tab is NFL, cricket and tennis only and film has its
# own tiles, so these stories have no other home and are dropped from World. A sports-section story that is really politics or
# regulation ("UK PM Burnham details 54 Man City events", "watchdog opens probe into audits of Man City") stays.
NOT_WORLD_PATH = (
    r"^/(?:[a-z]{2}/)?(?:sports?|football|music|culture|film|tv-and-radio|stage|artanddesign|books|fashion|lifeandstyle)(/|$)"
    r"|^/en/tv-shows/arts24(/|$)"
)
WORLD_ANGLE_RE = r"(?i:\b(?:sanctions?|watchdog|probe|boycott|visa|prime minister)\b)|\bUK PM\b"  # "8 PM" is not a PM
# A local incident in a US state (a blaze, a tornado) is not world news. Washington and Georgia are left out: they are also a
# city and a country.
US_STATES = (
    r"Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Hawaii|Idaho|Illinois|Indiana|Iowa"
    r"|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska"
    r"|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania"
    r"|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Wisconsin|Wyoming"
)
NOT_WORLD_TITLE = (
    rf"^(?=.*\b(?:firefighters?|blaze|tornado(?:es)?|high winds|house fire|power outages?)\b)(?=.*\bin (?:{US_STATES})\b)"
)


# The Guardian's UK business feed also carries football, politics, world, recipes and books. Only the business and money sections
# stay (an allow-list: an unseen section is dropped). Technology stories reach the Tech tab through the tech feeds, not here.
GUARDIAN_NOT_BUSINESS_PATH = r"^(?!/(?:business|money)/)"

# The Economic Times top-stories feed mixes in general news (India, politics, international, sports, defence...), which the India
# and World sources already cover. Only its business sections stay (an allow-list: an unseen section is dropped, not shown).
ET_NOT_BUSINESS_PATH = r"^(?!/(?:news/(?:economy|company|finance)|markets|industry|wealth|small-biz|tech|jobs|mf|budget[\w-]*)/)"

# Words that mark a South Indian film story: the industries and languages, the big studios and the best-known stars and
# directors. The Hindu's movie feed mixes Hindi, Hollywood and South news, so it is narrowed to what matches. Rough by
# design: a South story that names none of these is missed, which beats showing Bond news under South Cinema.
SOUTH_CINEMA = (
    r"(?<!\w)("
    r"tamil|telugu|kannada|malayalam|kollywood|tollywood|mollywood|sandalwood|south indian"
    r"|south film|pan-indian"
    r"|kerala|chennai|thiruvananthapuram|iffk|hombale|mythri"
    r"|sun pictures"
    r"|rajinikanth|kamal haasan|thalapathy|vijay sethupathi|ajith|suriya|dhanush|sivakarthikeyan|simbu"
    r"|jayam ravi|lokesh kanagaraj|mani ratnam"
    r"|allu arjun|prabhas|mahesh babu|ram charan|jr\.? ntr|chiranjeevi|nagarjuna|pawan kalyan"
    r"|ss rajamouli|rajamouli|vijay deverakonda"
    r"|mohanlal|mammootty|dulquer|fahadh|prithviraj|tovino|nivin pauly|jeethu joseph|amal neerad"
    r"|rishab shetty|shivarajkumar|kichcha sudeep|rashmika|nayanthara|samantha ruth prabhu"
    r"|sai pallavi|keerthy suresh|trisha krishnan|sreeleela|devi sri prasad"
    r")(?!\w)"
)


# Storm words, one day back, US English. Google News returns about 45 stories a day from dozens of outlets; `only_matching` keeps
# the ones whose headline names a storm and `max_items` the newest few.
US_WEATHER_URL = (
    "https://news.google.com/rss/search?q=polar+vortex+OR+blizzard+OR+%22winter+storm%22+OR+tornado+OR+hurricane"
    "+OR+%22ice+storm%22+when:1d&hl=en-US&gl=US&ceid=US:en"
)


# The search matches its words anywhere in an article (a Staten Island bakery story matched), so a headline must name one too.
STORM_RE = r"\b(?:polar vortex|blizzards?|winter storms?|ice storms?|tornado(?:es)?|hurricane|nor['’]easters?|snowstorms?)\b"


# Fox Weather's video pages ("Watch ... - Fox Weather Live", "Watch: ...") are not stories; the storm search finds them. A weather
# alert that starts with the verb ("Watch out: ice storm tonight", "Watch for tornadoes") is a story and stays.
WATCH_TITLE = r"^Watch\b(?!\s+(?:out|for)\b)"
# Tom's Guide shopping posts ("5 Kindle deals", "Roku TV sale at Best Buy", "save up to AU$180"): never news. Plural "deals",
# "on sale", "save up to", "% off" and coupons are shopping. "sale", "discount" and "price drop" count only with a price or
# retailer in the title, so "Apple and Google strike AI deal" and "Intel chip sale to the US government" stay. Case-insensitive.
DEAL_TITLE = (
    r"(?i)\bdeals\b|\bon sale\b|\bsave up to\b|\b\d+% off\b|\bcoupons?\b"
    r"|^(?=.*\b(?:sale|discount|price drop)s?\b)"
    r"(?=.*(?:[$£€]|\bsave\b|\bbest buy\b|\bamazon\b|\bwalmart\b|\bcostco\b|\btarget\b))"
)


def _s(
    id: str,  # noqa: A002
    name: str,
    url: str,
    topic: str,
    subtopic: str | None = None,
    *,
    metered: bool = False,
    only_matching: str | None = None,
    skip_path: str | None = None,
    skip_title: str | None = None,
) -> Source:
    return Source(
        id,
        name,
        url,
        topic,
        subtopic,
        metered=metered,
        only_matching=only_matching,
        skip_path=skip_path,
        skip_title=skip_title,
    )


def _in(id: str, name: str, url: str, *, metered: bool = False, front_page: bool = True) -> Source:
    """An India-news feed. The big front pages also get the section filter; every one gets the US-story title filter."""
    return _s(
        id,
        name,
        url,
        "india",
        metered=metered,
        skip_path=NOT_INDIA_PATH if front_page else None,
        skip_title=NOT_INDIA_TITLE,
    )


SOURCES: tuple[Source, ...] = (
    # US
    _s("npr", "NPR", "https://feeds.npr.org/1001/rss.xml", "us"),
    _s("pbs", "PBS NewsHour", "https://www.pbs.org/newshour/feeds/rss/headlines", "us"),
    _s("abc", "ABC News", "https://abcnews.go.com/abcnews/topstories", "us"),
    _s("cbs", "CBS News", "https://www.cbsnews.com/latest/rss/main", "us"),
    # National weather: a Google News search of the big storm words, the newest few stories from any outlet (never a solo
    # breaking-news push, see push.NO_SOLO_PUSH; weather alerts have their own push)
    Source("us-weather", "Weather news", US_WEATHER_URL, "us", only_matching=STORM_RE, skip_title=WATCH_TITLE, max_items=6),
    _s("nbc", "NBC News", "https://feeds.nbcnews.com/nbcnews/public/news", "us"),
    _s("thehill", "The Hill", "https://thehill.com/feed/", "us"),
    _s("bbc-us", "BBC News", "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml", "us"),
    _s("abc-us", "ABC News", "https://abcnews.go.com/abcnews/usheadlines", "us"),
    _s("nbc-us", "NBC News", "https://feeds.nbcnews.com/nbcnews/public/us-news", "us"),
    _s("washtimes", "The Washington Times", "https://www.washingtontimes.com/rss/headlines/news/", "us"),
    # US politics
    _s("politico", "Politico", "https://rss.politico.com/politics-news.xml", "us", "politics"),
    _s("npr-politics", "NPR", "https://feeds.npr.org/1014/rss.xml", "us", "politics"),
    _s("guardian-uspolitics", "The Guardian", "https://www.theguardian.com/us-news/us-politics/rss", "us", "politics"),
    _s("pbs-politics", "PBS NewsHour", "https://www.pbs.org/newshour/feeds/rss/politics", "us", "politics"),
    _s("cbs-politics", "CBS News", "https://www.cbsnews.com/latest/rss/politics", "us", "politics"),
    _s("abc-politics", "ABC News", "https://abcnews.go.com/abcnews/politicsheadlines", "us", "politics"),
    _s("thehill-admin", "The Hill", "https://thehill.com/homenews/administration/feed/", "us", "politics"),
    _s("nbc-politics", "NBC News", "https://feeds.nbcnews.com/nbcnews/public/politics", "us", "politics"),
    _s("fox-politics", "Fox News", "https://moxie.foxnews.com/google-publisher/politics.xml", "us", "politics"),
    _s("slate-politics", "Slate", "https://slate.com/feeds/news-and-politics.rss", "us", "politics"),
    # Mixed publishers: only the stories that read as politics
    _s("axios", "Axios", "https://www.axios.com/feeds/feed.rss", "us", "politics", only_matching=POLITICS_RE),
    _s(
        "washex",
        "Washington Examiner",
        "https://www.washingtonexaminer.com/section/news/feed",
        "us",
        "politics",
        only_matching=POLITICS_RE,
    ),
    _s("reason", "Reason", "https://reason.com/feed/", "us", "politics", only_matching=POLITICS_RE),
    _s("natreview", "National Review", "https://www.nationalreview.com/feed/", "us", "politics", only_matching=POLITICS_RE),
    _s("motherjones", "Mother Jones", "https://www.motherjones.com/feed/", "us", "politics", only_matching=POLITICS_RE),
    # Chicago: public feeds, no place filter (the Local tab's own feeds stay in the private location parameter)
    _s("cbs-chicago", "CBS Chicago", "https://www.cbsnews.com/chicago/latest/rss/main", "chicago", "chicago"),
    _s("fox32", "FOX 32 Chicago", "https://www.fox32chicago.com/rss/category/news", "chicago", "chicago"),
    _s("wttw", "WTTW", "https://news.wttw.com/feed", "chicago", "chicago"),
    _s("capitol-il", "Capitol News Illinois", "https://capitolnewsillinois.com/feed/", "chicago", "chicago"),
    # Chicago forecasts. Named apart from CBS Chicago so a forecast is not a trusted-outlet push (ingest.push)
    _s("cbs-chicago-weather", "CBS Chicago Weather", "https://www.cbsnews.com/chicago/latest/rss/weather", "chicago", "chicago"),
    _s("wgn-weather", "WGN Weather", "https://wgntv.com/weather/feed/", "chicago", "chicago"),
    # World
    _s("bbc-world", "BBC News", "https://feeds.bbci.co.uk/news/world/rss.xml", "world"),
    _s("dw", "DW", "https://rss.dw.com/xml/rss-en-world", "world"),
    _s("france24", "France 24", "https://www.france24.com/en/rss", "world"),
    _s("sky-world", "Sky News", "https://feeds.skynews.com/feeds/rss/world.xml", "world"),
    _s("aljazeera", "Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "world"),
    _s("guardian-world", "The Guardian", "https://www.theguardian.com/world/rss", "world"),
    # India
    _in("bbc-india", "BBC News", "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml", front_page=False),
    _in("ndtv", "NDTV", "https://feeds.feedburner.com/ndtvnews-top-stories"),
    _in("thehindu", "The Hindu", "https://www.thehindu.com/news/national/feeder/default.rss", metered=True, front_page=False),
    _in("toi", "Times of India", "https://timesofindia.indiatimes.com/rssfeedstopstories.cms"),
    _in("indianexpress", "The Indian Express", "https://indianexpress.com/feed/"),
    _in("livemint", "Mint", "https://www.livemint.com/rss/news"),
    # Sports
    Source(
        "nfl-com", "NFL.com", "https://www.nfl.com/sitemap-fast-changing.xml", "sports", "nfl", headline_only=True, sitemap=True
    ),
    _s("espn-nfl", "ESPN", "https://www.espn.com/espn/rss/nfl/news", "sports", "nfl"),
    _s("cricinfo", "ESPNcricinfo", "https://www.espncricinfo.com/rss/content/story/feeds/0.xml", "sports", "cricket"),
    # /tenis/ is ESPN Deportes: its stories are in Spanish
    _s(
        "espn-tennis",
        "ESPN",
        "https://www.espn.com/espn/rss/tennis/news",
        "sports",
        "tennis",
        skip_path=r"^/tenis/",
        skip_title=r"(?i)\bpickleball\b",
    ),
    _s("guardian-tennis", "The Guardian", "https://www.theguardian.com/sport/tennis/rss", "sports", "tennis"),
    # Entertainment (Browse tiles only: bollywood, south, hollywood)
    _s("bollywoodhungama", "Bollywood Hungama", "https://www.bollywoodhungama.com/rss/news.xml", "entertainment", "bollywood"),
    _s(
        "ht-bollywood",
        "Hindustan Times",
        "https://www.hindustantimes.com/feeds/rss/entertainment/bollywood/rssfeed.xml",
        "entertainment",
        "bollywood",
    ),
    _s(
        "ie-bollywood",
        "The Indian Express",
        "https://indianexpress.com/section/entertainment/bollywood/feed/",
        "entertainment",
        "bollywood",
    ),
    _s(
        "toi-entertainment",
        "Times of India",
        "https://timesofindia.indiatimes.com/rssfeeds/1081479906.cms",
        "entertainment",
        "bollywood",
    ),
    _s(
        "ie-telugu",
        "The Indian Express",
        "https://indianexpress.com/section/entertainment/telugu/feed/",
        "entertainment",
        "south",
    ),
    _s("ie-tamil", "The Indian Express", "https://indianexpress.com/section/entertainment/tamil/feed/", "entertainment", "south"),
    _s(
        "ht-tamil",
        "Hindustan Times",
        "https://www.hindustantimes.com/feeds/rss/entertainment/tamil-cinema/rssfeed.xml",
        "entertainment",
        "south",
    ),
    _s(
        "ht-telugu",
        "Hindustan Times",
        "https://www.hindustantimes.com/feeds/rss/entertainment/telugu-cinema/rssfeed.xml",
        "entertainment",
        "south",
    ),
    _s(
        "thehindu-movies",
        "The Hindu",
        "https://www.thehindu.com/entertainment/movies/feeder/default.rss",
        "entertainment",
        "south",
        metered=True,
        only_matching=SOUTH_CINEMA,
    ),
    _s(
        "ie-malayalam",
        "The Indian Express",
        "https://indianexpress.com/section/entertainment/malayalam/feed/",
        "entertainment",
        "south",
    ),
    # Pinkvilla covers Bollywood and the South in one feed: its South stories are filed first (a story listed twice is kept once,
    # under the first), the rest are Bollywood
    _s("pinkvilla-south", "Pinkvilla", "https://www.pinkvilla.com/rss.xml", "entertainment", "south", only_matching=SOUTH_CINEMA),
    _s("pinkvilla", "Pinkvilla", "https://www.pinkvilla.com/rss.xml", "entertainment", "bollywood"),
    _s("koimoi", "Koimoi", "https://www.koimoi.com/feed/", "entertainment", "bollywood"),
    _s("variety", "Variety", "https://variety.com/feed/", "entertainment", "hollywood", metered=True),
    _s("thr", "The Hollywood Reporter", "https://www.hollywoodreporter.com/feed/", "entertainment", "hollywood", metered=True),
    _s("deadline", "Deadline", "https://deadline.com/feed/", "entertainment", "hollywood"),
    _s("guardian-film", "The Guardian", "https://www.theguardian.com/film/rss", "entertainment", "hollywood"),
    # Science (Browse tile only; listed before Technology so a story both feeds carry is filed as science)
    _s("nasa", "NASA", "https://www.nasa.gov/feed/", "science", "science"),
    _s("ars-science", "Ars Technica", "https://feeds.arstechnica.com/arstechnica/science", "science", "science"),
    _s("bbc-science", "BBC News", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "science", "science"),
    _s("guardian-science", "The Guardian", "https://www.theguardian.com/science/rss", "science", "science"),
    _s("npr-science", "NPR", "https://feeds.npr.org/1007/rss.xml", "science", "science"),
    # Health (no Browse tile; an old link or a follow lists it)
    _s("npr-health", "NPR", "https://feeds.npr.org/1128/rss.xml", "health", "health"),
    _s("bbc-health", "BBC News", "https://feeds.bbci.co.uk/news/health/rss.xml", "health", "health"),
    _s("guardian-health", "The Guardian", "https://www.theguardian.com/society/health/rss", "health", "health"),
    # Opinion (no Browse tile; an old link or a follow lists it)
    _s("guardian-opinion", "The Guardian", "https://www.theguardian.com/us/commentisfree/rss", "opinion", "opinion"),
    _s("thehill-opinion", "The Hill", "https://thehill.com/opinion/feed/", "opinion", "opinion"),
    _s(
        "washtimes-opinion",
        "The Washington Times",
        "https://www.washingtontimes.com/rss/headlines/opinion/",
        "opinion",
        "opinion",
    ),
    _s(
        "washex-opinion",
        "Washington Examiner",
        "https://www.washingtonexaminer.com/section/opinion/feed",
        "opinion",
        "opinion",
    ),
    # Technology
    _s("ars-gadgets", "Ars Technica", "https://feeds.arstechnica.com/arstechnica/gadgets", "tech", "gadgets"),
    _s("ars", "Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", "tech"),
    _s("verge", "The Verge", "https://www.theverge.com/rss/index.xml", "tech"),
    _s("techcrunch", "TechCrunch", "https://techcrunch.com/feed/", "tech"),
    _s("engadget", "Engadget", "https://www.engadget.com/rss.xml", "tech", "gadgets"),
    _s("tomsguide", "Tom's Guide", "https://www.tomsguide.com/feeds.xml", "tech", "gadgets", skip_title=DEAL_TITLE),
    _s("slashgear", "SlashGear", "https://www.slashgear.com/feed/", "tech", "gadgets"),
    _s("gizmodo", "Gizmodo", "https://gizmodo.com/feed", "tech"),
    _s("9to5mac", "9to5Mac", "https://9to5mac.com/feed/", "tech"),
    _s("tomshw", "Tom's Hardware", "https://www.tomshardware.com/feeds.xml", "tech"),
    _s("register", "The Register", "https://www.theregister.com/headlines.atom", "tech"),
    _s("bbc-tech", "BBC News", "https://feeds.bbci.co.uk/news/technology/rss.xml", "tech"),
    # Artificial intelligence, in the Technology tile too (a story an outlet's main feed also carries is kept once)
    _s("techcrunch-ai", "TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/", "tech"),
    _s("verge-ai", "The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", "tech"),
    _s("ars-ai", "Ars Technica", "https://arstechnica.com/ai/feed/", "tech"),
    _s(
        "mit-tr-ai",
        "MIT Technology Review",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "tech",
        metered=True,
    ),
    _s("wired-ai", "Wired", "https://www.wired.com/feed/tag/ai/latest/rss", "tech", metered=True),
    _s("decoder", "The Decoder", "https://the-decoder.com/feed/", "tech"),
    _s("deepmind", "Google DeepMind", "https://deepmind.google/blog/rss.xml", "tech"),
    _s("zdnet-ai", "ZDNet", "https://www.zdnet.com/topic/artificial-intelligence/rss.xml", "tech"),
    _s("marktechpost", "MarkTechPost", "https://www.marktechpost.com/feed/", "tech"),
    _s("latent-space", "Latent Space", "https://www.latent.space/feed", "tech", metered=True),
    _s("interconnects", "Interconnects", "https://www.interconnects.ai/feed", "tech", metered=True),
    # Linux, in the Technology tile too
    _s("phoronix", "Phoronix", "https://www.phoronix.com/rss.php", "tech", "gadgets"),
    _s("omgubuntu", "OMG! Ubuntu", "https://www.omgubuntu.co.uk/feed", "tech", "gadgets"),
    _s("itsfoss", "It's FOSS News", "https://news.itsfoss.com/feed/", "tech", "gadgets"),
    # Business
    _s("marketwatch", "MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "business"),
    _s("cnbc-finance", "CNBC", "https://www.cnbc.com/id/10000664/device/rss/rss.html", "business", "markets"),
    _s("cnbc-investing", "CNBC", "https://www.cnbc.com/id/15839069/device/rss/rss.html", "business", "markets"),
    _s("cnbc", "CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "business"),
    _s(
        "et",
        "Economic Times",
        "https://economictimes.indiatimes.com/rssfeedstopstories.cms",
        "business",
        skip_path=ET_NOT_BUSINESS_PATH,
    ),
    _s("bbc-business", "BBC News", "https://feeds.bbci.co.uk/news/business/rss.xml", "business"),
    # The UK business feed also carries football, politics, world, recipes and books: only its business and money sections stay
    _s(
        "guardian-business",
        "The Guardian",
        "https://www.theguardian.com/uk/business/rss",
        "business",
        skip_path=GUARDIAN_NOT_BUSINESS_PATH,
    ),
)
