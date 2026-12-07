"""Test the I-ALiRT SSR archive lambda function."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from sds_data_manager.lambda_code.IAlirtCode.ialirt_ssr_archive import (
    INSTRUMENTS,
    cdf_exists,
    check_day,
    get_days,
    has_gap,
    lambda_handler,
    query_instrument,
)

MODULE = "sds_data_manager.lambda_code.IAlirtCode.ialirt_ssr_archive"
BUCKET = "test-data-bucket"
DAY = datetime(2026, 10, 20)
# Allow 7 hour gaps, so items at 06, 12 and 18 cover the day.
SEVEN_HOUR_GAPS = {instrument: timedelta(hours=7) for instrument in INSTRUMENTS}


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
        for hour in ["06:00:00", "12:00:00", "18:00:00"]
    ]
    for item in items:
        ssr_table.put_item(Item=item)

    return items


@patch.dict(f"{MODULE}.MAX_GAP", SEVEN_HOUR_GAPS)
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

    assert [item["time_utc"] for item in items] == [
        "2026-10-20T06:00:00",
        "2026-10-20T12:00:00",
        "2026-10-20T18:00:00",
    ]


def test_has_gap():
    """Test gaps between products and at the start and end of the day."""
    max_gap = timedelta(seconds=60)
    items = [
        {"time_utc": (DAY + timedelta(seconds=s)).isoformat()}
        for s in range(30, 86400, 60)
    ]

    assert not has_gap(items, DAY, max_gap)
    # A product skipped during processing leaves a 2 minute gap.
    assert has_gap(items[:100] + items[101:], DAY, max_gap)
    # Nothing in the second half of the day.
    assert has_gap(items[:700], DAY, max_gap)
    # Nothing at the start of the day.
    assert has_gap(items[50:], DAY, max_gap)


@patch.dict(f"{MODULE}.MAX_GAP", SEVEN_HOUR_GAPS)
def test_check_day(populate_ssr_table, setup_ssr_table):
    """Test that a complete day returns every instrument's items."""
    items = check_day(setup_ssr_table["ssr_table"], DAY)

    assert len(items) == len(populate_ssr_table)


@patch.dict(f"{MODULE}.MAX_GAP", SEVEN_HOUR_GAPS)
def test_check_day_missing(populate_ssr_table, setup_ssr_table, caplog):
    """Test that a day with a missing instrument is not returned."""
    ssr_table = setup_ssr_table["ssr_table"]
    for hour in ["06:00:00", "12:00:00", "18:00:00"]:
        ssr_table.delete_item(
            Key={
                "instrument_version": "codice_hi#v001",
                "time_utc": f"2026-10-20T{hour}",
            }
        )

    assert check_day(ssr_table, DAY) is None
    assert "NEEDS REVIEW 20261020: no items for ['codice_hi']" in caplog.text


@patch.dict(f"{MODULE}.MAX_GAP", SEVEN_HOUR_GAPS)
def test_check_day_gap(populate_ssr_table, setup_ssr_table, caplog):
    """Test that a day with a gap is not returned."""
    ssr_table = setup_ssr_table["ssr_table"]
    # Only the first MAG half finished.
    ssr_table.delete_item(
        Key={"instrument_version": "mag#v001", "time_utc": "2026-10-20T18:00:00"}
    )

    assert check_day(ssr_table, DAY) is None
    assert "NEEDS REVIEW 20261020: gaps in ['mag']" in caplog.text


def test_cdf_exists(s3_client):
    """Test that cdf_exists finds only CDFs that are in S3."""
    key = "recorded_archive/imap_ialirt_l1_recorded_20261020_v001.cdf"
    assert not cdf_exists(BUCKET, key)

    s3_client.put_object(Bucket=BUCKET, Key=key)

    assert cdf_exists(BUCKET, key)


def test_get_days_daily():
    """Test that the daily trigger returns the day LOOKBACK_DAYS ago."""
    assert get_days({}, datetime(2026, 12, 3, 12)) == [datetime(2026, 11, 3)]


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
