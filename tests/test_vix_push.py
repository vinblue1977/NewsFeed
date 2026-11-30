"""VIX alert: the 30 level, day high, freshness, the registration switch, dedupe, quiet hours and the daily cap."""

import json
from datetime import timedelta
from typing import Any

import pytest
from test_push import NOW, FakeS3, Recorder, cluster, config, feed_of, reg

from ingest import push
from ingest.push import run_push


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    push.reset_config_cache()


def quote(price: float = 31.2, high: float | None = 31.8, age_minutes: float = 5, pct: float | None = 12.3) -> dict[str, Any]:
    return {
        "symbol": "^VIX",
        "ok": True,
        "price": price,
        "day_high": high,
        "change_pct": pct,
        "last_trade": (NOW - timedelta(minutes=age_minutes)).isoformat(),
    }


def test_at_or_above_30_is_a_notification() -> None:
    [note] = push.vix_alert(quote(), reg(), {}, NOW)
    assert note.kind == "vix" and note.title == "VIX is at 31.2" and note.body == "Day high 31.8 · +12.3% today"
    assert note.id.startswith("vix:") and note.payload()["tag"] == note.id
    assert push.vix_alert(quote(price=30.0, high=30.0), reg(), {}, NOW)  # exactly 30 counts


def test_a_spike_that_already_eased_still_counts_by_its_day_high() -> None:
    [note] = push.vix_alert(quote(price=28.4, high=30.6), reg(), {}, NOW)
    assert note.title == "VIX touched 30.6"


def test_below_30_stale_unreadable_off_and_sent_quotes_are_left_out() -> None:
    assert push.vix_alert(quote(price=29.9, high=29.99), reg(), {}, NOW) == []
    assert push.vix_alert(quote(age_minutes=180), reg(), {}, NOW) == []  # yesterday's session
    assert push.vix_alert(quote(age_minutes=-10), reg(), {}, NOW) == []  # a trade "in the future" is not believed
    assert push.vix_alert({"symbol": "^VIX", "ok": False}, reg(), {}, NOW) == []
    assert push.vix_alert(None, reg(), {}, NOW) == []
    assert push.vix_alert(quote(), reg(vix=False), {}, NOW) == []
    [note] = push.vix_alert(quote(), reg(), {}, NOW)
    assert push.vix_alert(quote(), reg(), {note.id: NOW.isoformat()}, NOW) == []  # once a day
    junk = {"ok": True, "price": "31", "day_high": True, "last_trade": "nope"}
    assert push.vix_alert(junk, reg(), {}, NOW) == []
    [text_price] = push.vix_alert({**quote(), "price": "31"}, reg(), {}, NOW)  # a text price is ignored, the day high counts
    assert text_price.title == "VIX touched 31.8"
    assert push.vix_alert({**quote(), "price": None, "day_high": None}, reg(), {}, NOW) == []


def test_a_missing_day_high_or_change_still_works() -> None:
    [note] = push.vix_alert(quote(high=None, pct=None), reg(), {}, NOW)
    assert note.title == "VIX is at 31.2" and note.body == "Day high 31.2"
    [only_high] = push.vix_alert({**quote(high=30.5), "price": None}, reg(), {}, NOW)
    assert only_high.title == "VIX touched 30.5"


def test_the_vix_ignores_the_daily_cap_and_is_sent_once() -> None:
    day = NOW.astimezone(reg().tz).strftime("%Y-%m-%d")
    s3 = FakeS3({"data/push-abc.json": json.dumps({"sent": {}, "days": {day: 5}}).encode()})
    sender = Recorder()
    assert run_push(s3, feed_of(cluster("big")), now=NOW, config=config(), sender=sender, vix=quote()) == "sent:1"
    assert [m["tag"] for m in sender.calls] == [f"vix:{day}"]  # the capped news story stayed home
    state = json.loads(s3.puts[-1]["Body"])
    assert sum(state["days"].values()) == 5  # not counted
    again = Recorder()
    assert run_push(s3, feed_of(), now=NOW, config=config(), sender=again, vix=quote()) == "none"
    assert again.calls == []


def test_the_vix_waits_out_quiet_hours() -> None:
    night = NOW.replace(hour=8)  # 02:00 in Chicago
    sender = Recorder()
    stale = {**quote(), "last_trade": (night - timedelta(minutes=5)).isoformat()}
    assert run_push(FakeS3(), feed_of(), now=night, config=config(), sender=sender, vix=stale) == "quiet"
    assert sender.calls == []


def test_the_registration_switch_defaults_on_and_turns_off() -> None:
    assert reg().vix is True


def test_the_markets_run_pushes_the_vix_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from ingest import handler

    sent: list[Any] = []
    monkeypatch.setattr(push, "load_config", lambda *a, **k: None)
    assert handler.vix_push(FakeS3()) == "off"  # push not set up: no quote is fetched
    monkeypatch.setattr(push, "load_config", lambda *a, **k: config())
    monkeypatch.setattr(handler, "fetch_vix", lambda **k: sent.append(1) or quote())
    monkeypatch.setattr(push, "run_push", lambda s3, feed, **kw: f"vix:{kw['vix']['price']}")
    assert handler.vix_push(FakeS3(), NOW) == "vix:31.2" and sent == [1]
    monkeypatch.setattr(handler, "fetch_vix", lambda **k: quote(price=25, high=26))
    assert handler.vix_push(FakeS3(), NOW) == "none"  # below 30: the push state is never read
    monkeypatch.setattr(push, "load_config", lambda *a, **k: config(vix=False))
    assert handler.vix_push(FakeS3(), NOW) == "off"
    monkeypatch.setattr(push, "load_config", lambda *a, **k: 1 / 0)
    assert handler.vix_push(FakeS3(), NOW) == "failed"


def test_fetch_vix_reads_one_quote() -> None:
    from ingest import markets

    body = json.dumps(
        {"chart": {"result": [{"meta": {"regularMarketPrice": 31.2, "chartPreviousClose": 27.8}, "indicators": {"quote": [{}]}}]}}
    ).encode()
    urls: list[str] = []
    got = markets.fetch_vix(getter=lambda url: urls.append(url) or body, now=NOW)
    assert got["ok"] and got["price"] == 31.2 and "%5EVIX" in urls[0]
    assert markets.fetch_vix(getter=lambda url: b"{}", now=NOW) == {"symbol": "^VIX", "ok": False}
