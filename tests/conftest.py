"""Shared test setup."""

from collections.abc import Iterator

import pytest

from ingest.config import reset_local_feeds_cache, reset_location_cache


@pytest.fixture(autouse=True)
def fresh_config_caches() -> Iterator[None]:
    """The location and local feeds are cached per process: one test's fake parameter must not reach the next one."""
    reset_location_cache()
    reset_local_feeds_cache()
    yield
    reset_location_cache()
    reset_local_feeds_cache()
