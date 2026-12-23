"""Tests for the API utility functions."""

import datetime

import pytest

from sds_data_manager.lambda_code.SDSCode.api_lambdas import utils


def test_is_authenticated_user():
    """Test the is_authenticated_user function with various event inputs."""
    # Test with api-key in routeKey
    event1 = {
        "version": "2.0",
        "routeKey": "GET /api-key/query",
        "rawPath": "/api-key/query",
    }
    assert utils.is_authenticated_user(event1) is True

    # Test with auth in rawPath
    event2 = {
        "version": "2.0",
        "routeKey": "GET /authorized/query",
        "rawPath": "/authorized/query",
    }
    assert utils.is_authenticated_user(event2) is True

    # Test with non-authenticated path
    event3 = {
        "version": "2.0",
        "routeKey": "GET /query",
        "rawPath": "/query",
    }
    assert utils.is_authenticated_user(event3) is False

    # Test with empty event
    event4 = {}
    assert utils.is_authenticated_user(event4) is False


@pytest.mark.parametrize(
    "value",
    [
        # SQLite gives naive values, which are taken to be in UTC
        datetime.datetime(2026, 2, 10, 12, 15),
        # PostgreSQL gives aware values, in UTC or the session's time zone
        datetime.datetime(2026, 2, 10, 12, 15, tzinfo=datetime.timezone.utc),
        datetime.datetime(
            2026, 2, 10, 5, 15, tzinfo=datetime.timezone(datetime.timedelta(hours=-7))
        ),
    ],
)
def test_utc_isoformat(value):
    """Return the same instant as an ISO 8601 string in UTC."""
    assert utils.utc_isoformat(value) == "2026-02-10T12:15:00+00:00"
