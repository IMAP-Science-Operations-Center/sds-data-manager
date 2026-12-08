"""Tests for the indexer lambda."""

from datetime import datetime, timezone

from imap_data_access import Repoint, ScienceFilePath
from imap_data_access.io import IMAPDataAccessError

from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas import indexer
from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas.indexer import (
    send_event_from_indexer,
)
from sds_data_manager.lambda_code.SDSCode.release_tags import is_tagged_released


def test_s3_sci_event(session, s3_client, events_client):
    """Test s3 event."""
    filepath = "imap/hit/l0/2024/01/imap_hit_l0_sci-test_20240101_v001.0001.pkts"
    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test",
    )
    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }
    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Check that data was written to database by lambda
    result = session.query(models.ScienceFiles).all()
    assert len(result) == 1
    assert (
        result[0].file_path
        == "imap/hit/l0/2024/01/imap_hit_l0_sci-test_20240101_v001.0001.pkts"
    )
    assert result[0].data_level == "l0"
    assert result[0].instrument == "hit"
    assert result[0].extension == "pkts"
    assert result[0].major_version == 1
    assert result[0].minor_version == 1


def test_s3_cr_event(session, s3_client, events_client):
    """Test s3 event."""
    filepath = (
        "imap/glows/l3a/2024/01/imap_glows_l3a_sci-test_20240101-cr02025_v001.0001.cdf"
    )
    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test",
    )
    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }
    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Check that data was written to database by lambda
    result = session.query(models.ScienceFiles).all()
    assert len(result) == 1
    assert result[0].file_path == (
        "imap/glows/l3a/2024/01/imap_glows_l3a_sci-test_20240101-cr02025_v001.0001.cdf"
    )
    assert result[0].data_level == "l3a"
    assert result[0].instrument == "glows"
    assert result[0].extension == "cdf"
    assert result[0].cr == 2025
    assert result[0].major_version == 1
    assert result[0].minor_version == 1


def test_s3_anc_event(session, s3_client, events_client):
    """Test s3 event."""
    filepath = "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101_v001.cdf"
    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test",
    )
    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }
    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Check that data was written to database by lambda
    result = session.query(models.AncillaryFiles).all()
    assert len(result) == 1
    assert result[0].file_path == filepath
    assert result[0].instrument == "swe"
    assert result[0].extension == "cdf"
    assert is_tagged_released(s3_client, "test-data-bucket", filepath)


def test_s3_anc_repoint_event(session, s3_client, events_client):
    """Test s3 event for an ancillary file with a repointing number."""
    filepath = (
        "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101-repoint00002_v001.cdf"
    )
    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test",
    )
    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }
    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Check that the indexer parsed the repointing number from the filename and
    # splatted it into the AncillaryFiles model.
    result = session.query(models.AncillaryFiles).all()
    assert len(result) == 1
    assert result[0].file_path == filepath
    assert result[0].instrument == "swe"
    assert result[0].extension == "cdf"
    assert result[0].repointing == 2


def test_unknown_event(session):
    """Test for unknown event source."""
    event = {"source": "test"}
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 400
    assert returned_value["body"] == "Unknown event source"


def test_send_lambda_put_event(events_client):
    """Test the ``send_event_from_indexer`` function."""
    filename = "imap_swapi_l1_sci-1min_20230724_v001.0001.cdf"
    file_obj = ScienceFilePath(filename)

    result = send_event_from_indexer(file_obj)
    assert result["ResponseMetadata"]["HTTPStatusCode"] == 200


def test_s3_release_event(session, s3_client):
    """Test s3 event for release files.

    Release files should be written to ReleaseFiles table and return 200
    without sending an EventBridge event (no further pipeline processing).
    """
    filename = "imap_swe_early-release_20240101_20240201_v001.txt"
    filepath = f"imap/release/{filename}"

    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test release data",
    )

    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": filepath,
                "reason": "PutObject",
            },
        },
    }

    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Confirm written to ReleaseFiles, not AncillaryFiles
    release_result = session.query(models.ReleaseFiles).all()
    assert len(release_result) == 1
    assert release_result[0].file_path == filepath
    assert release_result[0].start_date == datetime.strptime("20240101", "%Y%m%d")
    assert release_result[0].end_date == datetime.strptime("20240201", "%Y%m%d")
    assert release_result[0].instrument == "swe"
    assert release_result[0].descriptor == "early-release"
    assert release_result[0].extension == "txt"
    assert not is_tagged_released(s3_client, "test-data-bucket", filepath)

    anc_result = session.query(models.AncillaryFiles).all()
    assert len(anc_result) == 0


def test_s3_quicklook_event(session, s3_client, events_client):
    """Test s3 event for quicklook files."""
    # Use a clearly identifiable quicklook file pattern
    filename = "imap_hit_l2_ql-survey_20240101_v001.0001.png"
    filepath = f"imap/hit/l2/ql/2024/01/{filename}"

    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test image data",
    )

    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }

    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200

    # Check that data was written to database by lambda
    result = session.query(models.QuicklookFiles).all()
    assert len(result) == 1
    assert result[0].file_path == filepath
    assert result[0].data_level == "l2"
    assert result[0].instrument == "hit"
    assert result[0].major_version == 1
    assert result[0].minor_version == 1
    assert result[0].extension == "png"
    assert result[0].descriptor == "ql-survey"


def test_idex_l0_event(session, s3_client, events_client):
    """Test s3 event for idex l0 files."""
    # Use a clearly identifiable IDEX L0 file pattern
    filename = "imap_idex_l0_raw_20250101_v001.0001.pkts"
    filepath = f"imap/idex/l0/{filename}"

    s3_client.put_object(
        Bucket="test-data-bucket",
        Key=filepath,
        Body=b"test image data",
    )

    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {
                "key": (filepath),
                "reason": "PutObject",
            },
        },
    }

    # Test for good event
    returned_value = indexer.lambda_handler(event=event, context={})
    assert returned_value["statusCode"] == 200
    assert returned_value["body"] == (
        "Received an IDEX L0 file"
        " imap_idex_l0_raw_20250101_v001.0001.pkts. This file will "
        "be indexed in a separate "
        "lambda. See idex-l0-file-indexer lambda for details."
    )


# File coverage (step 2c of the dependency-orchestration plan).


def _index(s3_client, filepath):
    """Put a file in the test bucket and index it."""
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"test")
    event = {
        "detail-type": "Object Created",
        "source": "aws.s3",
        "time": "2024-01-16T17:35:08Z",
        "detail": {
            "version": "0",
            "bucket": {"name": "test-data-bucket"},
            "object": {"key": filepath, "reason": "PutObject"},
        },
    }
    return indexer.lambda_handler(event=event, context={})


def _utc(value):
    """Return a stored timestamp in UTC; SQLite drops the timezone."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _coverage(row):
    return _utc(row.nominal_coverage_start), _utc(row.nominal_coverage_end)


def test_science_file_gets_its_days_coverage(session, s3_client, events_client):
    """A daily file covers the UTC day of its start date."""
    filepath = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240101_v001.cdf"
    assert _index(s3_client, filepath)["statusCode"] == 200

    [row] = session.query(models.ScienceFiles).all()
    assert _coverage(row) == (
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        datetime(2024, 1, 2, tzinfo=timezone.utc),
    )


def test_ancillary_file_coverage(session, s3_client, events_client):
    """An ancillary file with no end date is open-ended; a dated one isn't."""
    open_ended = "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101_v001.cdf"
    bounded = "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240201_20240203_v001.cdf"
    assert _index(s3_client, open_ended)["statusCode"] == 200
    assert _index(s3_client, bounded)["statusCode"] == 200

    rows = {row.file_path: row for row in session.query(models.AncillaryFiles)}
    assert _coverage(rows[open_ended]) == (
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        None,
    )
    # The end date is inclusive, so coverage ends at the following midnight.
    assert _coverage(rows[bounded]) == (
        datetime(2024, 2, 1, tzinfo=timezone.utc),
        datetime(2024, 2, 4, tzinfo=timezone.utc),
    )


def test_unknown_pointing_leaves_coverage_null(
    session, s3_client, events_client, repoint_lookup
):
    """A file whose pointing isn't in the repoint files yet is still indexed."""
    filepath = (
        "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101-repoint00002_v001.cdf"
    )
    assert _index(s3_client, filepath)["statusCode"] == 200

    [row] = session.query(models.AncillaryFiles).all()
    assert _coverage(row) == (None, None)
    repoint_lookup.assert_called_with(2)


def test_known_pointing_gives_its_window(
    session, s3_client, events_client, repoint_lookup
):
    """A file for a pointing covers that pointing, to the second and beyond."""
    pointing_start = datetime(2024, 1, 1, 1, 0, 12, 500000, tzinfo=timezone.utc)
    pointing_end = datetime(2024, 1, 2, 0, 30, tzinfo=timezone.utc)
    repoint_lookup.return_value = Repoint(
        repoint_id=2,
        repoint_start=datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc),
        repoint_end=pointing_start,
        pointing_start=pointing_start,
        pointing_end=pointing_end,
    )
    filepath = (
        "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101-repoint00002_v001.cdf"
    )
    assert _index(s3_client, filepath)["statusCode"] == 200

    [row] = session.query(models.AncillaryFiles).all()
    assert _coverage(row) == (pointing_start, pointing_end)


def test_coverage_failure_does_not_fail_indexing(
    session, s3_client, events_client, repoint_lookup
):
    """If the SDC API can't be reached, the file is indexed with NULL coverage."""
    repoint_lookup.side_effect = IMAPDataAccessError("connection refused")
    filepath = (
        "imap/ancillary/swe/imap_swe_l1b-in-flight-cal_20240101-repoint00002_v001.cdf"
    )
    assert _index(s3_client, filepath)["statusCode"] == 200

    [row] = session.query(models.AncillaryFiles).all()
    assert _coverage(row) == (None, None)
