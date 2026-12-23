"""Test the pointing table API."""

import datetime
import json

import pytest

from sds_data_manager.lambda_code.SDSCode.api_lambdas import pointing_table_api
from sds_data_manager.lambda_code.SDSCode.database.models import PointingTable


@pytest.fixture
def pointing_db(session):
    """Add two pointings, the latest of which hasn't ended yet."""
    session.add_all(
        [
            PointingTable(
                pointing_id=100,
                pointing_start_utc=datetime.datetime(2026, 2, 10, 12, 15, 0, 123456),
                pointing_end_utc=datetime.datetime(2026, 2, 11, 12, 15),
                repoint_start_utc=datetime.datetime(2026, 2, 11, 12, 0),
                repoint_end_utc=datetime.datetime(2026, 2, 11, 12, 15),
            ),
            # The latest pointing only has its start until the next repoint file.
            PointingTable(
                pointing_id=101,
                pointing_start_utc=datetime.datetime(2026, 2, 11, 12, 15),
            ),
        ]
    )
    session.commit()


def query(params):
    """Call the API with the given query parameters (None leaves them out)."""
    event = {"rawPath": "/pointing-table"}
    if params is not None:
        event["queryStringParameters"] = params
    return pointing_table_api.lambda_handler(event, {})


def test_pointing(pointing_db):
    """Return the row for the repoint number, with times in UTC."""
    response = query({"repoint_id": "100"})

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "pointing_id": 100,
        "pointing_start_utc": "2026-02-10T12:15:00.123456+00:00",
        "pointing_end_utc": "2026-02-11T12:15:00+00:00",
        "repoint_start_utc": "2026-02-11T12:00:00+00:00",
        "repoint_end_utc": "2026-02-11T12:15:00+00:00",
    }


def test_latest_pointing(pointing_db):
    """Times the table doesn't have yet come back as null."""
    response = query({"repoint_id": "101"})

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "pointing_id": 101,
        "pointing_start_utc": "2026-02-11T12:15:00+00:00",
        "pointing_end_utc": None,
        "repoint_start_utc": None,
        "repoint_end_utc": None,
    }


def test_unknown_repoint(pointing_db):
    """A repoint number that isn't in the table is a 404."""
    response = query({"repoint_id": "102"})

    assert response["statusCode"] == 404
    assert json.loads(response["body"]) == "No pointing found for repoint_id 102."


@pytest.mark.parametrize(
    ("params", "message"),
    [
        (None, "Missing required query parameter repoint_id."),
        ({}, "Missing required query parameter repoint_id."),
        ({"repoint_id": "abc"}, "Invalid value for repoint_id: abc."),
        ({"repoint_id": "repoint00100"}, "Invalid value for repoint_id"),
        ({"repoint_id": ""}, "Invalid value for repoint_id"),
        (
            {"repoint_id": "100", "start_date": "20260210"},
            "start_date is not a valid query parameter.",
        ),
    ],
)
def test_bad_request(pointing_db, params, message):
    """Reject a missing or non-integer repoint_id, and any other parameter."""
    response = query(params)

    assert response["statusCode"] == 400
    assert message in json.loads(response["body"])
