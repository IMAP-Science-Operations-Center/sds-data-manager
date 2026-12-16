"""Test the I-ALiRT SSR archive lambda function."""

# ruff: noqa: E402
import sys
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from sds_data_manager.lambda_code.IAlirtCode import ialirt_constants

# The Lambda imports ialirt_constants by its plain name.
sys.modules["ialirt_constants"] = ialirt_constants

from sds_data_manager.lambda_code.IAlirtCode.ialirt_ssr_archive import (
    INSTRUMENTS,
    cdf_exists,
    check_day,
    get_days,
    lambda_handler,
    missing_part,
    query_instrument,
)

MODULE = "sds_data_manager.lambda_code.IAlirtCode.ialirt_ssr_archive"
BUCKET = "test-data-bucket"
DAY = datetime(2026, 10, 20)
# One item in each quarter of the day, so every part of a split day is covered.
HOURS = ["03:00:00", "09:00:00", "15:00:00", "21:00:00"]


@pytest.fixture
def populate_ssr_table(setup_ssr_table):
    """Populate the SSR table with test entries for one day."""
    ssr_table = setup_ssr_table["ssr_table"]

    items = [
        {
            "instrument_version": f"{instrument}#v001",
            "time_utc": f"2026-10-20T{hour}",
            "instrument": instrument,
        }
        for instrument in INSTRUMENTS
        for hour in HOURS
    ]
    for item in items:
        ssr_table.put_item(Item=item)

    return items


@patch(f"{MODULE}.create_xarray_from_records")
@patch(f"{MODULE}.write_cdf")
def test_archive_lambda_handler(
    mock_write_cdf, mock_create, populate_ssr_table, tmp_path
):
    """Test archive_lambda_handler function."""
    mock_path = tmp_path / "mock_output.cdf"
    mock_path.touch()
    mock_write_cdf.return_value = mock_path

    lambda_handler({"detail": {"start_date": "20261020", "end_date": "20261020"}}, {})

    records, logical_source = mock_create.call_args.args
    assert len(records) == len(populate_ssr_table)
    assert logical_source == "imap_ialirt_l1_recorded"


@patch(f"{MODULE}.create_xarray_from_records")
def test_archive_lambda_handler_cdf_exists(mock_create, populate_ssr_table, s3_client):
    """Test that a day that already has a CDF is skipped."""
    s3_client.put_object(
        Bucket=BUCKET, Key="recorded_archive/imap_ialirt_l1_recorded_20261020_v001.cdf"
    )

    lambda_handler({"detail": {"start_date": "20261020", "end_date": "20261020"}}, {})

    mock_create.assert_not_called()


def test_query_instrument(populate_ssr_table, setup_ssr_table):
    """Test that only the instrument's items for the day are returned."""
    ssr_table = setup_ssr_table["ssr_table"]
    ssr_table.put_item(
        Item={"instrument_version": "mag#v001", "time_utc": "2026-10-21T00:00:00"}
    )

    items = query_instrument(
        ssr_table, "mag", "2026-10-20T00:00:00", "2026-10-20T23:59:59.999"
    )

    assert [item["time_utc"] for item in items] == [f"2026-10-20T{h}" for h in HOURS]


def test_missing_part():
    """Test that a part of the day with no items is found."""
    items = [
        {"time_utc": (DAY + timedelta(hours=h)).isoformat()} for h in [3, 9, 15, 21]
    ]

    assert not missing_part(items, DAY, 2)
    assert not missing_part(items, DAY, 4)
    # Only the morning.
    assert missing_part(items[:2], DAY, 2)
    # Only the afternoon.
    assert missing_part(items[2:], DAY, 2)
    # No items from 06:00 to 12:00.
    assert not missing_part([items[0], *items[2:]], DAY, 2)
    assert missing_part([items[0], *items[2:]], DAY, 4)


def test_check_day(populate_ssr_table, setup_ssr_table):
    """Test that a complete day returns every instrument's items."""
    items = check_day(setup_ssr_table["ssr_table"], DAY)

    assert len(items) == len(populate_ssr_table)


def test_check_day_missing(populate_ssr_table, setup_ssr_table, caplog):
    """Test that a day with a missing instrument is not returned."""
    ssr_table = setup_ssr_table["ssr_table"]
    for hour in HOURS:
        ssr_table.delete_item(
            Key={
                "instrument_version": "codice_hi#v001",
                "time_utc": f"2026-10-20T{hour}",
            }
        )

    assert check_day(ssr_table, DAY) is None
    assert "NEEDS REVIEW 20261020: no items for ['codice_hi']" in caplog.text


def test_check_day_gap(populate_ssr_table, setup_ssr_table, caplog):
    """Test that a day with a missing part is not returned."""
    ssr_table = setup_ssr_table["ssr_table"]
    # Only the first MAG half finished.
    for hour in HOURS[2:]:
        ssr_table.delete_item(
            Key={"instrument_version": "mag#v001", "time_utc": f"2026-10-20T{hour}"}
        )
    # The second SWAPI quarter is missing.
    ssr_table.delete_item(
        Key={"instrument_version": "swapi#v001", "time_utc": "2026-10-20T09:00:00"}
    )

    assert check_day(ssr_table, DAY) is None
    assert (
        "NEEDS REVIEW 20261020: missing part of day for ['mag', 'swapi']" in caplog.text
    )


def test_cdf_exists(s3_client):
    """Test that cdf_exists finds only CDFs that are in S3."""
    key = "recorded_archive/imap_ialirt_l1_recorded_20261020_v001.cdf"
    assert not cdf_exists(BUCKET, key)

    s3_client.put_object(Bucket=BUCKET, Key=key)

    assert cdf_exists(BUCKET, key)


def test_get_days_daily():
    """Test that the daily trigger returns the LOOKBACK_DAYS ending yesterday."""
    days = get_days({}, datetime(2026, 12, 3, 12))

    assert len(days) == 30
    assert days[0] == datetime(2026, 11, 3)
    assert days[-1] == datetime(2026, 12, 2)


def test_get_days_manual():
    """Test that a manual range includes the start and end dates."""
    detail = {"start_date": "20260930", "end_date": "20261002"}

    assert get_days(detail, datetime(2026, 12, 3, 12)) == [
        datetime(2026, 9, 30),
        datetime(2026, 10, 1),
        datetime(2026, 10, 2),
    ]


def test_get_days_end_before_start():
    """Test that an end date before the start date raises."""
    detail = {"start_date": "20261002", "end_date": "20260930"}

    with pytest.raises(ValueError, match="before start_date"):
        get_days(detail, datetime(2026, 12, 3, 12))
