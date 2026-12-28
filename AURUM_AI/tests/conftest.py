"""Shared Module 01 fixtures and helpers live in module01_helpers.py (a unique name, so tests importing them never pick
up another package's conftest). Re-exported here so pytest still registers the fixtures."""
from module01_helpers import *  # noqa: F401,F403


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _no_metaapi_rate_limit_pause():
    """The MetaApi rate-limit pause is process-wide; one test's 429 must not pause live quotes in the next test."""
    from aurum.gateways.metaapi_gateway import RateLimitPause
    RateLimitPause.clear()
    yield
    RateLimitPause.clear()
