"""The private watchlist: the symbols live in one S3 object that CloudFront never serves (it only serves data/*)."""

import json
import math
import os
from typing import Any

from botocore.exceptions import ClientError

from ingest.config import MAX_TICKERS, SYMBOL

MAX_ALERTS = 10
DEFAULT_ALERTS = [{"symbol": "^VIX", "dir": "above", "level": 30.0}]  # until a list is saved, the VIX at 30 is the one alert


class WatchlistError(Exception):
    """The symbols are not a valid list."""


def normalize(symbols: Any) -> list[str]:
    """Upper-cased, de-duplicated symbols in order. Raises WatchlistError if not a list of at most MAX_TICKERS quote symbols."""
    if not isinstance(symbols, list) or not all(isinstance(s, str) and SYMBOL.fullmatch(s.strip()) for s in symbols):
        raise WatchlistError("symbols must be a list of quote symbols")
    unique = list(dict.fromkeys(s.strip().upper() for s in symbols))
    if len(unique) > MAX_TICKERS:
        raise WatchlistError(f"at most {MAX_TICKERS} symbols")
    return unique


def normalize_alerts(raw: Any) -> list[dict[str, Any]]:
    """The price alerts: [{"symbol", "dir": "above" | "below", "level"}], at most MAX_ALERTS, symbols upper-cased, duplicates
    dropped. Raises WatchlistError for anything else."""
    if not isinstance(raw, list) or len(raw) > MAX_ALERTS:
        raise WatchlistError(f"alerts must be a list of at most {MAX_ALERTS}")
    found: dict[tuple[str, str, float], dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise WatchlistError("each alert is an object")
        symbol, direction, level = item.get("symbol"), item.get("dir"), item.get("level")
        if not (isinstance(symbol, str) and SYMBOL.fullmatch(symbol.strip())):
            raise WatchlistError("an alert needs a quote symbol")
        if direction not in ("above", "below"):
            raise WatchlistError("an alert direction is above or below")
        if isinstance(level, bool) or not isinstance(level, int | float) or not math.isfinite(level) or level <= 0:
            raise WatchlistError("an alert level is a positive number")
        entry = {"symbol": symbol.strip().upper(), "dir": direction, "level": round(float(level), 4)}
        found[(entry["symbol"], direction, entry["level"])] = entry
    return list(found.values())


def _read_doc(s3: Any) -> dict[str, Any] | None:
    """The saved document, None if there is none or it is corrupt. Any other S3 error is raised (never mistaken for empty)."""
    try:
        body = s3.get_object(Bucket=os.environ["DATA_BUCKET"], Key=os.environ["WATCHLIST_KEY"])["Body"].read()
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise
    try:
        doc = json.loads(body)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def read_watchlist(s3: Any) -> list[str]:
    """The saved symbols; empty if there is no list yet or the file is corrupt. Any other S3 error (access denied,
    throttling, an outage) is raised, so a hiccup is never mistaken for an empty list."""
    doc = _read_doc(s3)
    try:
        return normalize((doc or {})["symbols"])
    except KeyError, WatchlistError:
        return []


def read_alerts(s3: Any) -> list[dict[str, Any]]:
    """The saved price alerts: DEFAULT_ALERTS until a list has been saved, [] if the saved one is corrupt."""
    doc = _read_doc(s3)
    if doc is None or "alerts" not in doc:
        return [dict(a) for a in DEFAULT_ALERTS]
    try:
        return normalize_alerts(doc["alerts"])
    except WatchlistError:
        return []


def _write_doc(s3: Any, doc: dict[str, Any]) -> None:
    s3.put_object(
        Bucket=os.environ["DATA_BUCKET"],
        Key=os.environ["WATCHLIST_KEY"],
        Body=json.dumps(doc).encode(),
        ContentType="application/json",
    )


def save(
    s3: Any, symbols: list[str] | None = None, alerts: list[dict[str, Any]] | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Save the symbols and/or the alerts in one write, keeping whichever is not given. Returns (symbols, alerts) as saved."""
    doc = _read_doc(s3) or {}
    if symbols is None:
        try:
            symbols = normalize(doc["symbols"])
        except KeyError, WatchlistError:
            symbols = []
    if alerts is None:
        try:
            alerts = normalize_alerts(doc["alerts"]) if "alerts" in doc else [dict(a) for a in DEFAULT_ALERTS]
        except WatchlistError:
            alerts = []
        keep_default = "alerts" not in doc  # an untouched default is not written as if the user had chosen it
    else:
        keep_default = False
    _write_doc(s3, {"symbols": symbols, **({} if keep_default else {"alerts": alerts})})
    return symbols, alerts
