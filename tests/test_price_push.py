"""Price alerts: above and below rules, day high/low, freshness, the registration switch, dedupe, quiet hours, the daily cap."""

import json
from datetime import timedelta
from typing import Any

import pytest
from test_push import NOW, FakeS3, Recorder, cluster, config, feed_of, reg

from ingest import push
from ingest.push import run_push

VIX = {"symbol": "^VIX", "dir": "above", "level": 30.0}
NVDA = {"symbol": "NVDA", "dir": "below", "level": 100.0}


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    push.reset_config_cache()


def quote(
    symbol: str = "^VIX",
    price: Any = 31.2,
    high: Any = 31.8,
    low: Any = 27.0,
    age_minutes: float = 5,
    pct: Any = 12.3,
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "ok": True,
        "price": price,
        "day_high": high,
        "day_low": low,
        "change_pct": pct,
        "last_trade": (NOW - timedelta(minutes=age_minutes)).isoformat(),
    }


def alerts(rules: list[dict[str, Any]], *quotes: dict[str, Any], **prefs: Any) -> list[push.Notification]:
    return push.price_alerts(rules, {q["symbol"]: q for q in quotes}, reg(**prefs), {}, NOW)


def test_a_rule_that_is_reached_becomes_a_notification() -> None:
    [note] = alerts([VIX], quote())
    assert note.kind == "price" and note.title == "VIX above 30" and note.body == "Now 31.2 · day high 31.8 · +12.3% today"
    assert note.id.startswith("px:^VIX:above:30:") and note.payload()["tag"] == note.id
    assert alerts([VIX], quote(price=30.0, high=30.0))  # exactly the level counts


def test_below_rules_use_the_price_and_the_day_low() -> None:
    [note] = alerts([NVDA], quote("NVDA", price=99.5, low=98.0, high=104))
    assert note.title == "NVDA below 100" and note.body == "Now 99.5 · day low 98 · +12.3% today"
    [dip] = alerts([NVDA], quote("NVDA", price=101, low=99.2, high=104))  # touched 100 earlier, recovered since
    assert "day low 99.2" in dip.body
    assert alerts([NVDA], quote("NVDA", price=101, low=100.5)) == []


def test_a_spike_that_already_eased_still_counts_by_its_day_high() -> None:
    [note] = alerts([VIX], quote(price=28.4, high=30.6))
    assert note.title == "VIX above 30" and note.body.startswith("Now 28.4")


def test_below_the_level_stale_unreadable_off_and_sent_quotes_are_left_out() -> None:
    assert alerts([VIX], quote(price=29.9, high=29.99)) == []
    assert alerts([VIX], quote(age_minutes=180)) == []  # yesterday's session
    assert alerts([VIX], quote(age_minutes=-10)) == []  # a trade "in the future" is not believed
    assert push.price_alerts([VIX], {"^VIX": {"symbol": "^VIX", "ok": False}}, reg(), {}, NOW) == []
    assert push.price_alerts([VIX], {}, reg(), {}, NOW) == []  # no quote for the symbol
    assert alerts([VIX], quote(), prices=False) == []
    [note] = alerts([VIX], quote())
    assert push.price_alerts([VIX], {"^VIX": quote()}, reg(), {note.id: NOW.isoformat()}, NOW) == []  # once a day per rule
    assert alerts([VIX], quote(price="31", high=True, low=None, age_minutes=1)) == []  # not numbers
    assert alerts([VIX], quote(price=None, high=None)) == []


def test_a_missing_day_high_or_change_still_works_and_a_text_price_is_ignored() -> None:
    [note] = alerts([VIX], quote(high=None, pct=None))
    assert note.body == "Now 31.2"
    [only_high] = alerts([VIX], quote(price="31", high=30.5, pct=None))
    assert only_high.body == "day high 30.5"


def test_each_rule_is_its_own_push() -> None:
    notes = alerts([VIX, NVDA], quote(), quote("NVDA", price=95, low=94))
    assert [n.title for n in notes] == ["VIX above 30", "NVDA below 100"]


def test_price_alerts_ignore_the_daily_cap_and_are_sent_once() -> None:
    day = NOW.astimezone(reg().tz).strftime("%Y-%m-%d")
    s3 = FakeS3({"data/push-abc.json": json.dumps({"sent": {}, "days": {day: 5}}).encode()})
    sender = Recorder()
    prices = ([VIX], {"^VIX": quote()})
    assert run_push(s3, feed_of(cluster("big")), now=NOW, config=config(), sender=sender, prices=prices) == "sent:1"
    assert [m["tag"] for m in sender.calls] == [f"px:^VIX:above:30:{day}"]  # the capped news story stayed home
    assert sum(json.loads(s3.puts[-1]["Body"])["days"].values()) == 5  # not counted
    again = Recorder()
    assert run_push(s3, feed_of(), now=NOW, config=config(), sender=again, prices=prices) == "none"
    assert again.calls == []


def test_price_alerts_wait_out_quiet_hours() -> None:
    night = NOW.replace(hour=8)  # 02:00 in Chicago
    sender = Recorder()
    prices = ([VIX], {"^VIX": {**quote(), "last_trade": (night - timedelta(minutes=5)).isoformat()}})
    assert run_push(FakeS3(), feed_of(), now=night, config=config(), sender=sender, prices=prices) == "quiet"
    assert sender.calls == []


def test_the_registration_switch_defaults_on_and_honours_the_old_vix_switch() -> None:
    assert reg().prices is True and reg(prices=False).prices is False
    assert reg(vix=False).prices is False  # a registration made when the switch was called "vix"
    assert reg(vix=False, prices=True).prices is True


def test_levels_are_not_rounded_in_the_dedupe_key() -> None:
    big = {"symbol": "BTC-USD", "dir": "above", "level": 100000.4}
    other = {"symbol": "BTC-USD", "dir": "above", "level": 100000.5}
    notes = alerts([big, other], quote("BTC-USD", price=100001, high=100002))
    assert len({n.id for n in notes}) == 2
    assert [n.title for n in notes] == ["BTC-USD above 100000.4", "BTC-USD above 100000.5"]
    [whole] = alerts([VIX], quote())
    assert whole.title == "VIX above 30" and ":above:30:" in whole.id


def test_the_markets_run_checks_the_saved_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from ingest import handler

    fetched: list[Any] = []
    monkeypatch.setattr(push, "load_config", lambda *a, **k: None)
    assert handler.price_push(FakeS3(), NOW) == "off"  # push not set up: nothing is fetched
    monkeypatch.setattr(push, "load_config", lambda *a, **k: config())
    monkeypatch.setattr(handler, "read_alerts", lambda s3: [])
    assert handler.price_push(FakeS3(), NOW) == "none"
    monkeypatch.setattr(handler, "read_alerts", lambda s3: [VIX])
    monkeypatch.setattr(handler, "fetch_quotes", lambda symbols, **k: fetched.append(list(symbols)) or {"^VIX": quote()})
    monkeypatch.setattr(push, "run_push", lambda s3, feed, **kw: f"rules:{len(kw['prices'][0])}")
    assert handler.price_push(FakeS3(), NOW) == "rules:1" and fetched == [["^VIX"]]
    monkeypatch.setattr(handler, "fetch_quotes", lambda symbols, **k: {"^VIX": quote(price=25, high=26)})
    assert handler.price_push(FakeS3(), NOW) == "none"  # below 30: the push state is never read
    monkeypatch.setattr(handler, "read_alerts", lambda s3: [VIX, {**NVDA, "symbol": "NVDAA"}])
    monkeypatch.setattr(handler, "fetch_quotes", lambda symbols, **k: {"^VIX": quote(price=25, high=26), "NVDAA": {"ok": False}})
    assert handler.price_push(FakeS3(), NOW) == "none"  # a typo is logged, never fatal
    monkeypatch.setattr(handler, "read_alerts", lambda s3: [VIX])
    monkeypatch.setattr(push, "load_config", lambda *a, **k: config(prices=False))
    assert handler.price_push(FakeS3(), NOW) == "off"
    monkeypatch.setattr(push, "load_config", lambda *a, **k: 1 / 0)
    assert handler.price_push(FakeS3(), NOW) == "failed"


def test_fetch_quotes_reads_each_symbol_once() -> None:
    from ingest import markets

    body = json.dumps(
        {"chart": {"result": [{"meta": {"regularMarketPrice": 31.2, "chartPreviousClose": 27.8}, "indicators": {"quote": [{}]}}]}}
    ).encode()
    urls: list[str] = []
    got = markets.fetch_quotes(["^VIX", "^VIX", "AAPL"], getter=lambda url: urls.append(url) or body, now=NOW)
    assert list(got) == ["^VIX", "AAPL"] and got["^VIX"]["price"] == 31.2 and len(urls) == 2 and "%5EVIX" in urls[0] + urls[1]
    assert markets.fetch_quotes(["X"], getter=lambda url: b"{}", now=NOW) == {"X": {"symbol": "X", "ok": False}}
    assert markets.fetch_quotes([], now=NOW) == {}
