import pytest

from ingest.filters import block_reason, host_matches


def item(url: str, domain: str | None = None) -> dict[str, str]:
    return {"url": url, **({"domain": domain} if domain is not None else {})}


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("nytimes.com", True),
        ("www.nytimes.com", True),
        ("cooking.nytimes.com", True),
        ("notnytimes.com", False),
        ("nytimes.com.evil.io", False),
    ],
)
def test_host_matching_is_exact_or_subdomain(host: str, expected: bool) -> None:
    assert host_matches(host, {"nytimes.com"}) is expected


def test_paywalled_and_noise_domains_are_blocked() -> None:
    assert block_reason(item("https://www.wsj.com/a")) == "paywalled"
    assert block_reason(item("https://news.google.com/rss/articles/x", "chicagotribune.com")) == "paywalled"
    assert block_reason(item("https://www.legacy.com/obituaries/x")) == "noise"
    assert block_reason(item("https://news.google.com/rss/articles/x", "maxpreps.com")) == "noise"
    assert block_reason(item("https://www.lincolnshireworld.com/news/x")) == "noise"  # England, not Illinois
    assert block_reason(item("https://www.lincolnshirelive.co.uk/news/x")) == "noise"
    assert block_reason(item("https://news.google.com/rss/articles/x", "lincolnshirelive.co.uk")) == "noise"


def test_paid_sections_of_free_sites_are_blocked() -> None:
    assert block_reason(item("https://economictimes.indiatimes.com/prime/money/abc")) == "paywalled"
    assert block_reason(item("https://www.espn.com/nfl/insider/story/x")) == "paywalled"
    assert block_reason(item("https://www.politico.com/pro/energy")) == "paywalled"


def test_free_items_pass() -> None:
    assert block_reason(item("https://www.espn.com/nfl/story/_/id/1/game-preview")) is None
    assert block_reason(item("https://economictimes.indiatimes.com/markets/stocks/news/x")) is None
    assert block_reason(item("https://www.npr.org/2026/11/13/story", "npr.org")) is None
    assert block_reason(item("not a url")) is None


def test_a_claimed_domain_cannot_hide_the_links_own_host() -> None:
    assert block_reason(item("https://www.wsj.com/a", "example.org")) == "paywalled"


def story(title: str, url: str = "https://news.example/a", **kw: str) -> dict[str, str]:
    return {"title": title, "url": url, **kw}


@pytest.mark.parametrize(
    "title",
    [
        "Deals: 24GB M5 MacBook Air $400 off, MacBook Pro $400 off, AirPods $89, more",
        "17 best Home Depot holiday deals — save up to 50% on Christmas trees, holiday decor and more",
        "Lego holiday deals drop at Amazon — 19 best sales with up to 59% off Lego Star Wars",
        "Save 20% on this GameSir Super Nova wireless controller, now under $40",
        "Score a $396 discount on a 1440p gaming PC with RTX 5060 Ti right now",
        "Huge OLED TV sale just dropped with prices from $699 on LG, Samsung and more",
        "I found Nintendo Switch 2 games on sale from £19, with delivery in time for Christmas",
        "Ryobi's Holiday BOGO Deal Is Back, And These Are The Tools You Can Get For Free",
        "MacBook Air M5 just crashed back to its Black Friday price",
        "21+ splurge-worthy gifts that are actually worth the money",
        "The Best Sci-Fi, Fantasy, and Horror Book and Audiobook Gifts of 2026",
        "15 crowd-pleasing Secret Santa gifts under $15 for every type of coworker",
        "8 of the best gadget stocking stuffers under $25",
        "4 Apple Accessories With Deep Discounts On Amazon In December 2026",
        "The best robot vacuums to buy this year",
        "Sponsored: a smarter way to save",
    ],
)
def test_promotional_titles_are_blocked(title: str) -> None:
    assert block_reason(story(title)) == "promo"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.cnbc.com/investingclub/2026/12/11/were-trimming-our-position.html",
        "https://www.tomsguide.com/sales-events/21-splurge-worthy-gifts",
        "https://www.nbcnews.com/select/shopping/best-last-minute-gifts-rcna1",
        "https://www.cnn.com/cnn-underscored/reviews/best-headphones",
        "https://www.example.com/deals/tv-sale",
        "https://www.example.com/shopping/gift-ideas",
    ],
)
def test_shopping_sections_are_blocked(url: str) -> None:
    assert block_reason(story("A headline with nothing promotional", url)) == "promo"


@pytest.mark.parametrize(
    "title",
    [
        "India, UK pledge to resolve implementation hurdles in trade deal",
        "House passes bill to avoid shutdown as broader Senate deal stalls",
        "Homes for sale with big kitchens for hosting in England and Wales",
        "Stocks close 3% off their record as tech slides",
        "Siri cofounder wants to ensure AI agents get the best deal for us when shopping",
        "State-sponsored hackers breach water utilities",
        "Plan would save $2 trillion over a decade, budget office says",
        "Three officials accused of taking gifts for contracts",
        "Taylor Swift tickets go on sale Friday",
        "Mark Tildesley obituary",
        "Is now the best time to buy a house?",
        "'We're selling the farm': growers quit as tariffs bite",  # first person, but not CNBC's club
    ],
)
def test_news_with_shopping_words_passes(title: str) -> None:
    assert block_reason(story(title)) is None


@pytest.mark.parametrize(
    ("title", "url"),
    [
        ("9to5Mac Daily: December 11, 2026 – HomeView software update", "https://9to5mac.com/2026/12/11/daily-december-11-2026/"),
        ("Lois Starkey Obituary - Arlington Heights, IL", "https://news.google.com/rss/articles/x"),
        ("John Powell Obituary (1945 - 2026) - Mount Prospect, IL", "https://news.google.com/rss/articles/x"),
        ("Grayslake Central vs Buffalo Grove Girls Basketball - Nov 21, 2026", "https://news.google.com/rss/articles/x"),
        ("LIVE: ABC News Live", "https://abcnews.com/video/41463246/"),
        ("Last-minute pickups for Week 14", "https://www.espn.com/fantasy/football/story/_/id/1/streamers"),
        ("NFL Fantasy 2026 Start 'Em, Sit 'Em: Kickers", "https://www.nfl.com/news/nfl-fantasy-2026-start-em-sit-em-kickers"),
        ("1900 Aircraft Interactive", "https://www.nasa.gov/aeronautics/aeronautics-stem/bga/1900-aircraft-interactive/"),
        ("Here are the big stories from Karnataka today", "https://www.thehindu.com/newsletter/karnataka-today/x"),
        ("You’ll Never Guess Why Wikipedia Needs Money More Than Usual", "https://gizmodo.com/x"),
        ("you'll never believe what this phone can do", "https://example.com/x"),
        ("You Won’t Believe How Cheap This 4K TV Is", "https://example.com/y"),
        ("You will never guess who won the contract", "https://example.com/z"),
        ("You'd Never Guess What Is Hiding In Your Router", "https://example.com/a"),
        ("You Wouldn’t Believe This Phone Trick", "https://example.com/b"),
        (" “You’ll Never Guess Why Wikipedia Needs Money", "https://example.com/c"),
    ],
)
def test_non_stories_are_noise(title: str, url: str) -> None:
    assert block_reason(story(title, url)) == "noise"


def test_a_bare_video_page_is_noise_but_one_with_a_summary_stays() -> None:
    clip = story("Why Zelenskyy is 'more frustrated than ever' | Full Interview", "https://www.politico.com/video/2026/12/11/x")
    assert block_reason({**clip, "summary": ""}) == "noise"
    assert block_reason({**clip, "summary": "The Ukrainian president talks about the peace talks."}) is None
    assert block_reason({**story("Watch: Rahul offers prayers", "https://example.com/india/watch-x"), "summary": ""}) is None


def test_obituary_sites_are_noise() -> None:
    assert block_reason(story("Someone", "https://news.google.com/rss/articles/x", domain="dignitymemorial.com")) == "noise"


def test_real_stories_on_those_sites_pass() -> None:
    assert block_reason(story("Giants beat Eagles 20-17", "https://www.espn.com/nfl/story/_/id/1/recap")) is None
    assert block_reason(story("Artemis crew named", "https://www.nasa.gov/news-release/artemis-crew/")) is None
    assert block_reason(story("Wetlands recover", "https://www.nasa.gov/earth/ecosystem/wetlands/")) is None
    assert block_reason(story("Bears vs Packers: five things to watch")) is None


@pytest.mark.parametrize(
    ("published", "topic", "blocked"),
    [
        ("2026-12-11T10:00:00+00:00", "local", True),  # five months from July
        ("2026-06-20T10:00:00+00:00", "local", False),  # in season
        ("2026-09-02T10:00:00+00:00", "local", False),  # two months after: still in season
        ("2026-12-11T10:00:00+00:00", "us", False),  # only Local's evergreen search results are judged
    ],
)
def test_out_of_season_holiday_guides_are_noise(published: str, topic: str, blocked: bool) -> None:
    item = story("July 4th fireworks near me: What to know about shows", published=published, topic=topic)
    assert (block_reason(item) == "noise") is blocked


def test_an_unrelated_local_story_is_in_season() -> None:
    assert block_reason(story("Village board meets", published="2026-12-11T10:00:00+00:00", topic="local")) is None


@pytest.mark.parametrize(
    "title",
    [
        "We're trimming our position in a stock that is in the Federal Reserve's crosshairs",
        "We’re buying more of this chipmaker after the selloff",
    ],
)
def test_cnbc_club_trades_are_promo_even_through_google_news(title: str) -> None:
    assert block_reason(story(title, "https://news.google.com/rss/articles/x", domain="cnbc.com")) == "promo"


SG = "https://www.slashgear.com/2000000/some-post/"


@pytest.mark.parametrize(
    "title",
    [
        "4 Bosch Tools With Deep Discounts At Acme Tools In December 2026",
        "4 Husky Hand Tools With Deep Discounts In December 2026",
        "5 DeWalt Tool Sets Under $300 That Make A Great Holiday Gift",
    ],
)
def test_slashgear_deal_posts_are_promo(title: str) -> None:
    assert block_reason(story(title, SG, domain="slashgear.com")) == "promo"


@pytest.mark.parametrize(
    "title",
    [
        "Gator Blades Vs. Mulching Blades: Which Is Best For Your Lawn?",
        "Why Hawaii Has Interstate Highways (Even Though It's Not Connected To Other States)",
        "Why Are Gas Stations Built So Close To Each Other?",
        "Can You Sharpen Your Robot Lawn Mower's Blades?",
        "What's The Difference Between Michelin X-Ice And Pilot Alpin Winter Tires?",
    ],
)
def test_slashgear_evergreen_explainers_are_noise(title: str) -> None:
    assert block_reason(story(title, SG, domain="slashgear.com")) == "noise"


@pytest.mark.parametrize(
    "title",
    [
        "6 Ways You Can Make Android More Like iOS",
        "What Is A 'Downtime Contact' On iPhone?",
        "The Tesla Model Y Comes In Dead Last Via This Major Vehicle Inspection Report",
        "China's Newest Humanoid Robot Is Built For The Battlefield",
        "FTC Says Scammers Are Using New Tech To Impersonate Grandkids",
        "Elon Musk's Gift To The Smithsonian Is A Falcon 9 Booster",
        "Can You Use Apple CarPlay In The New Mustang? Ford Confirms",
        "Best Wifi Routers For Gaming In 2026",
    ],
)
def test_slashgear_real_tech_passes(title: str) -> None:
    assert block_reason(story(title, SG, domain="slashgear.com")) is None


@pytest.mark.parametrize(
    "title",
    [
        "How Much Could A Toyota Camry Hybrid Battery Cost To Replace?",
        "Buying A Car Battery At Costco? Here's How Much You Save",
        "How To Tint Your Car Windows Without Getting A Ticket",
        "Why Your Car's Paint Chips Faster In Winter",
        "Ford's Affordable New Frontline Truck Is A Pickup Without All The Bells & Whistles",
        "12 Brands Owned By John Deere",
        "What Does A Red Flag With A Yellow Cross Mean In Boating?",
    ],
)
def test_slashgear_car_lawn_and_boat_filler_is_noise(title: str) -> None:
    assert block_reason(story(title, SG, domain="slashgear.com")) == "noise"


def test_slashgear_tech_rule_reads_the_title_not_the_summary() -> None:
    item = story("Why Your Mulching Mower Keeps Leaving Grass", SG, domain="slashgear.com")
    item["summary"] = "Check your phone app, your Google calendar and your Windows laptop before you mow."
    assert block_reason(item) == "noise"


def test_slashgear_rules_do_not_apply_to_other_sites() -> None:
    assert block_reason(story("Why the Fed held rates", "https://www.reuters.com/a", domain="reuters.com")) is None
    verge = story("Apple vs. Epic: Which side won the ruling", "https://www.theverge.com/a", domain="theverge.com")
    assert block_reason(verge) is None


def test_finance_discount_titles_pass_on_other_sites() -> None:
    intel = story("Intel shares trade at a deep discount to TSMC", "https://www.reuters.com/a", domain="reuters.com")
    assert block_reason(intel) is None


@pytest.mark.parametrize(
    "title",
    [
        "How to watch ‘A Charlie Brown Christmas’ for free on Apple TV this weekend",
        "How to watch PDC World Darts Championship 2027 — free streams, TV schedule",
        "How to watch 'Garfield' online — stream the fresh take on the animated icon from anywhere",
        "Tyson Fury vs Anthony Joshua live stream — can I watch for free?",
        "3 new to Netflix movies to watch this weekend — including one of Netflix’s most acclaimed originals",
        "3 new to Paramount+ movies to watch this weekend",
        "13 Of The Least Reliable Hybrids You Can Buy In 2026",
        "Senate advances short-term funding bill to avert shutdown – US politics live",
        "WATCH LIVE: House passes farm bill, delaying SNAP cost-sharing mandate for states",
        "LIVE UPDATES | Milwaukee Islamic Dawah Center shooting: 2 dead, 1 hurt",
        "LIVE: Officials give update on deadly shooting at Milwaukee Islamic center",
        "Live updates: Scott lifts objection to government funding bill after Trump weighs in",
        "Tyson Fury vs Anthony Joshua LIVE: WBA Heavyweight boxing title fight",
        "Australia cyber-attacks live: Taylor accuses government of failing to protect the country – latest news",
        "Trump and Putin discuss Ukraine ceasefire – live",
    ],
)
def test_viewing_guides_and_live_pages_are_noise(title: str) -> None:
    assert block_reason(story(title, "https://example.com/2026/12/11/x")) == "noise"


@pytest.mark.parametrize(
    "title",
    [
        "Alleged Milwaukee Islamic center shooter livestreamed attack, sources say",  # a verb in a real story
        "Live Results: Louisiana runoff election for U.S. House seats",
        "Putin appears to forget Russian national anthem on live television",
        "Digital passport applications go live ahead of schedule",
        "Rep Haley Stevens declares, 'Long live capital markets,' calls book deal a 'slap in the face'",
        "After Using Apple's Live Translation Extensively, Here's What I Think Needs To Change",
        "How to watch for the signs of burnout this winter",  # "how to watch" with no viewing words
        "How to watch your portfolio in 2027",
        "13 Of The Least Reliable Hybrids Were Recalled This Year",  # a news list, not shopping
        "Netflix shows new to the service are lifting its stock",
        "How the Fed will live with a weaker dollar",
        "Gunman livestream of attack leaves viewers free to watch for hours, platform admits",
        "Meta bans livestream feature; users can watch replays instead",
        "Hospice workers - what it means to live",
        "Where we live: the towns losing residents",
        "Gaza: how families live: a report",
        "Mayor outlines plan to keep teachers - and where they live",
    ],
)
def test_real_stories_with_live_or_watch_words_pass(title: str) -> None:
    assert block_reason(story(title, "https://example.com/2026/12/11/x")) is None


@pytest.mark.parametrize(
    "path",
    [
        "/entertainment/netflix/netflix-top-10-movies",
        "/entertainment/sports/watch-renegades-vs-scorchers",
        "/home/kitchen-dining/batch-cooking",
        "/home/15-small-upgrades-to-make-your-home-warmer",
        "/wellness/workouts/5-mobility-moves",
        "/wellness/running/361-mega-3-pro-review",
        "/entertainment",
        "/home/",
        "/home/smart-homes-guide",  # a lookalike, not the smart-home section
        "/Wellness/Workouts/5-mobility-moves",
    ],
)
def test_tomsguide_lifestyle_sections_are_blocked_as_noise(path: str) -> None:
    assert block_reason(story("A headline", "https://www.tomsguide.com" + path)) == "noise"


@pytest.mark.parametrize(
    "path",
    [
        "/gaming/gta-6-online-is-unlikely-to-arrive-until-next-summer",
        "/phones/iphones/iphone-18-rumors",
        "/computing/windows-operating-systems/microsoft-releases-emergency-patch",
        "/ai/google-gemini/gemini-models-transcribe-audio",
        "/tvs/what-are-rgb-tvs",
        "/audio/earbuds/soundpeats-cc3-pro-review",
        "/home/smart-home/apple-homeview-gets-a-major-update",
        "/wellness/smartwatches/third-party-garmin-app",
        "/wellness/fitness-trackers/oura-style-ring-review",
        "/homepage-redesign-explained",
    ],
)
def test_tomsguide_tech_sections_are_kept(path: str) -> None:
    assert block_reason(story("A headline", "https://www.tomsguide.com" + path)) is None


@pytest.mark.parametrize(
    "title",
    [
        "சதுரங்க வேட்டை ஸ்டைலில் மீண்டும் ஒரு சம்பவம்",
        "‘వారణాసి’ విషయంలో ఆ రెండు ఇంకా పెండింగ్ ఉన్నాయా",
        "मुख्यमंत्री ने किया ऐलान",
        "Pushpa 2 की कमाई: box office पर धमाल, रिकॉर्ड तोड़ कमाई",
        "Vikram Vedha 2: Hrithik Roshan का नया लुक",
    ],
)
def test_headlines_in_other_scripts_are_blocked(title: str) -> None:
    assert block_reason(story(title)) == "noise"


@pytest.mark.parametrize(
    "title",
    [
        "Prabhas starrer Spirit to wrap by March",
        "Café de Flore director Jean-Marc Vallée remembered",
        "Pokémon Go creator unveils a world model",
        "2026 box office: 100 crore club, 5 films",
        "Tiếng Việt in the news: Hà Nội welcomes visitors",
    ],
)
def test_english_headlines_with_accents_or_digits_are_kept(title: str) -> None:
    assert block_reason(story(title)) is None


@pytest.mark.parametrize(
    "title",
    [
        "Why you won't believe the polls this year",  # not an opener
        "Fans never guess the winner of the Super Bowl, survey finds",
        "'You'll never walk alone': Liverpool fans mark the anniversary",
        "I never believe a forecast, says Fed chair",
    ],
)
def test_clickbait_filter_only_catches_the_opener_phrases(title: str) -> None:
    assert block_reason(story(title)) is None


def test_a_quoted_headline_opening_with_the_clickbait_phrase_is_dropped_too() -> None:
    """Accepted trade-off: direct speech such as "You won't believe it, Trump tells reporters" looks the same as clickbait."""
    assert block_reason(story("You Won't Believe It, Trump Tells Reporters")) is not None
