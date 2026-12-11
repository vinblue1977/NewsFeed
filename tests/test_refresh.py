"""POST /api/refresh: start one ingest run now, with a cooldown, a daily limit and no way past either on an error."""

import io
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError

from ingest import api, handler

KEY = "k" * 20
TODAY = datetime.now(UTC).strftime("%Y-%m-%d")


def _err(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, op)


class Aws:
    """Stands in for the S3 and Lambda clients."""

    def __init__(self) -> None:
        self.age: float | None = 3600.0  # seconds since feed.json was written; None: no feed
        self.counter: Any = None  # the saved counter document, or raw bytes; None: no file
        self.head_error = ""
        self.get_error = ""
        self.put_error = ""
        self.invoke_error = False
        self.puts: list[dict[str, Any]] = []
        self.invokes: list[dict[str, Any]] = []

    def head_object(self, **kw: Any) -> Any:
        assert kw["Key"] == "data/feed.json"
        if self.head_error:
            raise _err(self.head_error, "HeadObject")
        if self.age is None:
            raise _err("404", "HeadObject")
        return {"LastModified": datetime.now(UTC) - timedelta(seconds=self.age)}

    def get_object(self, **kw: Any) -> Any:
        assert kw["Key"].startswith("data/fetch-") and "k" * 20 not in kw["Key"]
        if self.get_error:
            raise _err(self.get_error, "GetObject")
        if self.counter is None:
            raise _err("NoSuchKey", "GetObject")
        raw = self.counter if isinstance(self.counter, bytes) else json.dumps(self.counter).encode()
        return {"Body": io.BytesIO(raw)}

    def put_object(self, **kw: Any) -> None:
        if self.put_error:
            raise _err(self.put_error, "PutObject")
        self.puts.append(kw)

    def invoke(self, **kw: Any) -> None:
        if self.invoke_error:
            raise _err("ServiceException", "Invoke")
        self.invokes.append(kw)


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Aws:
    a = Aws()
    monkeypatch.setattr(boto3, "client", lambda name: a)
    monkeypatch.setenv("DATA_BUCKET", "bucket")
    monkeypatch.setenv("DATA_PREFIX", "data")
    monkeypatch.setenv("INGEST_FUNCTION", "ingest-fn")
    monkeypatch.setattr(api, "cached_location", lambda: {"watch_key": KEY})
    return a


def call(body: Any, path: str = "/api/refresh", method: str = "POST") -> tuple[int, dict[str, Any]]:
    text = body if isinstance(body, str) else json.dumps(body)
    event = {"requestContext": {"http": {"method": method}}, "rawPath": path, "body": text}
    reply = api.handler(event, object())
    assert reply["headers"]["Cache-Control"] == "no-store"
    return reply["statusCode"], json.loads(reply["body"])


def test_a_stale_feed_starts_one_run_and_counts_it(aws: Aws) -> None:
    assert call({"key": KEY}) == (200, {"status": "started"})
    assert len(aws.invokes) == 1 and aws.invokes[0]["InvocationType"] == "Event" and aws.invokes[0]["FunctionName"] == "ingest-fn"
    payload = json.loads(aws.invokes[0]["Payload"])
    assert payload["manual"] is True and abs(payload["at"] - time.time()) < 5 and "only" not in payload
    body = json.loads(aws.puts[0]["Body"])
    assert body["day"] == TODAY and body["count"] == 1 and abs(body["at"] - time.time()) < 5
    assert aws.puts[0]["Key"].startswith("data/fetch-") and aws.puts[0]["CacheControl"] == "no-store"


def test_no_feed_yet_starts_a_run(aws: Aws) -> None:
    aws.age = None
    assert call({"key": KEY})[1] == {"status": "started"}


def test_a_fresh_feed_starts_nothing(aws: Aws) -> None:
    aws.age = 299
    assert call({"key": KEY}) == (200, {"status": "fresh"})
    assert aws.invokes == [] and aws.puts == []


def test_a_second_pull_while_a_run_is_in_flight_starts_nothing_more(aws: Aws) -> None:
    aws.counter = {"day": TODAY, "count": 3, "at": int(time.time()) - 10}
    assert call({"key": KEY}) == (200, {"status": "started"})
    assert aws.invokes == [] and aws.puts == []
    aws.counter = {"day": TODAY, "count": 3, "at": int(time.time()) - 60}
    assert call({"key": KEY})[1] == {"status": "started"} and len(aws.invokes) == 1
    assert json.loads(aws.puts[-1]["Body"])["count"] == 4


def test_the_counter_counts_up_and_a_new_day_starts_again(aws: Aws) -> None:
    aws.counter = {"day": TODAY, "count": 49}
    assert call({"key": KEY})[1] == {"status": "started"}
    assert json.loads(aws.puts[-1]["Body"])["count"] == 50
    aws.counter = {"day": "2000-01-01", "count": 50}
    assert call({"key": KEY})[1] == {"status": "started"}
    assert json.loads(aws.puts[-1]["Body"])["count"] == 1


def test_the_daily_limit_starts_nothing(aws: Aws) -> None:
    aws.counter = {"day": TODAY, "count": 50}
    assert call({"key": KEY}) == (200, {"status": "limit"})
    assert aws.invokes == [] and aws.puts == []


@pytest.mark.parametrize(
    "raw",
    [
        b"junk",
        b"[]",
        b'{"day": "x"}',
        b'{"day": "x", "count": -1}',
        b'{"day": "x", "count": true}',
        b'{"day": 5, "count": 0}',
        b'{"day": "x", "count": 1, "at": "no"}',
    ],
)
def test_a_corrupt_counter_fails_closed(aws: Aws, raw: bytes) -> None:
    aws.counter = raw
    assert call({"key": KEY})[1] == {"status": "error"}
    assert aws.invokes == [] and aws.puts == []


@pytest.mark.parametrize("which", ["head_error", "get_error", "put_error"])
def test_a_storage_error_starts_nothing(aws: Aws, which: str) -> None:
    setattr(aws, which, "AccessDenied")
    assert call({"key": KEY})[1] == {"status": "error"}
    assert aws.invokes == []


def test_a_failed_start_is_an_error_not_a_start(aws: Aws) -> None:
    aws.invoke_error = True
    assert call({"key": KEY})[1] == {"status": "error"}


@pytest.mark.parametrize("key", ["wrong" * 4, "", None, 5, "k" * 19])
def test_a_wrong_key_is_refused_and_starts_nothing(aws: Aws, key: object) -> None:
    assert call({"key": key})[0] == 403
    assert aws.invokes == [] and aws.puts == []


def test_no_configured_key_refuses(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "cached_location", lambda: {})
    assert call({"key": ""})[0] == 403


@pytest.mark.parametrize("body", ["", "nope", "[]", "{}", '{"key": ', "null"])
def test_a_malformed_body_is_a_400(aws: Aws, body: str) -> None:
    assert call(body)[0] == 400 and aws.invokes == []


def test_a_big_body_and_a_get_are_refused(aws: Aws) -> None:
    assert call("x" * 3000)[0] == 413
    assert call({"key": KEY}, method="GET")[0] == 405
    assert aws.invokes == []


def test_the_watchlist_path_is_unchanged(aws: Aws) -> None:
    aws.counter = None
    assert call({"key": "bad" * 7}, path="/api/watchlist")[0] == 403


def test_a_manual_run_is_a_full_run_but_one_that_waited_too_long_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise AssertionError("ran")

    monkeypatch.setattr(boto3, "client", lambda name: boom())  # a full run would touch S3 first
    old = {"manual": True, "at": int(time.time()) - 60}
    assert handler.handler(old, object()) == {"status": "skipped"}
    with pytest.raises(AssertionError):  # a fresh one (and one with no stamp) goes on into the normal run
        handler.handler({"manual": True, "at": int(time.time())}, object())
    with pytest.raises(AssertionError):
        handler.handler({"manual": True}, object())
