"""The one endpoint (Lambda Function URL behind CloudFront at /api/*): read or replace the private watchlist, or start an ingest.

POST {"key": "<watch key>"} returns the saved symbols and price alerts; add "symbols": [...] and/or "alerts": [...] to replace
them. POST /api/refresh {"key": ...} starts one ingest run now (pull to refresh) and answers {"status": "started" | "fresh" |
"limit" | "error"}. The key is checked in constant time against the one in the location parameter, the same for both paths.
Nothing here is logged except the outcome."""

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError

from ingest.config import cached_location
from ingest.watchlist import WatchlistError, normalize, normalize_alerts, read_alerts, read_watchlist, save

logger = logging.getLogger()
MAX_BODY = 2048
RUNNING_SECONDS = 45  # a run started this recently is still working: another pull just waits for it
FRESH_SECONDS = 300  # a feed younger than this needs no manual run
DAILY_LIMIT = 50  # manual runs per UTC day


def _reply(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body),
    }


def _body(event: dict[str, Any]) -> str:
    raw = event.get("body") or ""
    return base64.b64decode(raw).decode() if event.get("isBase64Encoded") else raw


def _missing(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound")


def _feed_age(s3: Any) -> float:
    """Seconds since feed.json was written; infinity if there is no feed yet. Any other S3 error is raised."""
    try:
        head = s3.head_object(Bucket=os.environ["DATA_BUCKET"], Key=f"{os.environ['DATA_PREFIX']}/feed.json")
    except ClientError as exc:
        if _missing(exc):
            return float("inf")
        raise
    return (datetime.now(UTC) - head["LastModified"]).total_seconds()


def _count_key(secret: str) -> str:
    """The private counter file: named from a hash of the key, so the public data/ path cannot be guessed."""
    return f"{os.environ['DATA_PREFIX']}/fetch-{hashlib.sha256(('fetch:' + secret).encode()).hexdigest()}.json"


def _manual_runs_today(s3: Any, name: str, today: str) -> tuple[int, float]:
    """(manual runs started so far today, when the last one started); (0, 0) if none yet. A read error or a corrupt file is
    raised, never read as zero."""
    try:
        body = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=name)["Body"].read()
    except ClientError as exc:
        if _missing(exc):
            return 0, 0.0
        raise
    doc = json.loads(body)
    count, at = doc["count"], doc.get("at", 0)
    numbers = all(isinstance(n, int | float) and not isinstance(n, bool) and n >= 0 for n in (count, at))
    if not numbers or not isinstance(count, int) or not isinstance(doc["day"], str):
        raise ValueError("bad counter")
    return (count if doc["day"] == today else 0), float(at)


def _refresh(secret: str) -> dict[str, Any]:
    """Start one full ingest run unless the feed is under five minutes old or today's limit is used up. Fails closed."""
    s3 = boto3.client("s3")
    name, today = _count_key(secret), datetime.now(UTC).strftime("%Y-%m-%d")
    try:
        if _feed_age(s3) < FRESH_SECONDS:
            return _reply(200, {"status": "fresh"})
        used, last = _manual_runs_today(s3, name, today)
        if time.time() - last < RUNNING_SECONDS:  # an impatient second pull: the run in flight will answer it
            return _reply(200, {"status": "started"})
        if used >= DAILY_LIMIT:
            return _reply(200, {"status": "limit"})
        # count first: a failed start costs one of the day's runs, but nothing can start without being counted
        s3.put_object(
            Bucket=os.environ["DATA_BUCKET"],
            Key=name,
            Body=json.dumps({"day": today, "count": used + 1, "at": int(time.time())}).encode(),
            ContentType="application/json",
            CacheControl="no-store",
        )
        boto3.client("lambda").invoke(
            FunctionName=os.environ["INGEST_FUNCTION"],
            InvocationType="Event",
            Payload=json.dumps({"manual": True, "at": int(time.time())}).encode(),
        )
    except Exception:  # noqa: BLE001  (never start an unbounded run on a storage or invoke error)
        logger.exception("could not start a manual run")
        return _reply(200, {"status": "error"})
    return _reply(200, {"status": "started"})


def handler(event: dict[str, Any], context: object) -> dict[str, Any]:
    if event.get("requestContext", {}).get("http", {}).get("method") != "POST":
        return _reply(405, {"error": "POST only"})
    try:
        text = _body(event)
        if len(text) > MAX_BODY:
            return _reply(413, {"error": "too large"})
        data = json.loads(text)
        key, symbols, alerts = data["key"], data.get("symbols"), data.get("alerts")
    except ValueError, KeyError, TypeError:
        return _reply(400, {"error": "bad request"})
    expected = cached_location().get("watch_key")
    if not expected or not isinstance(key, str) or not hmac.compare_digest(key.encode(), expected.encode()):
        return _reply(403, {"error": "forbidden"})
    if str(event.get("rawPath", "")).rstrip("/").endswith("/api/refresh"):
        return _refresh(key)
    s3 = boto3.client("s3")
    if symbols is None and alerts is None:
        try:
            return _reply(200, {"symbols": read_watchlist(s3), "alerts": read_alerts(s3)})
        except Exception:  # noqa: BLE001  (an S3 error must not look like an empty list)
            logger.exception("could not read the watchlist")
            return _reply(502, {"error": "storage unavailable"})
    try:
        saved = normalize(symbols) if symbols is not None else None
        saved_alerts = normalize_alerts(alerts) if alerts is not None else None
    except WatchlistError as exc:
        return _reply(400, {"error": str(exc)})
    try:
        reply_symbols, reply_alerts = save(s3, saved, saved_alerts)
    except Exception:  # noqa: BLE001
        logger.exception("could not save the watchlist")
        return _reply(502, {"error": "storage unavailable"})
    reply = {"symbols": reply_symbols, "alerts": reply_alerts}
    if saved is None:  # alerts only: the quotes do not change
        return _reply(200, reply)
    try:  # refresh the quotes now; the saved list is what counts, so a failure here is only logged
        boto3.client("lambda").invoke(
            FunctionName=os.environ["INGEST_FUNCTION"],
            InvocationType="Event",
            Payload=json.dumps({"only": "markets", "force": True}).encode(),
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not start a quote refresh", exc_info=True)
    return _reply(200, reply)
