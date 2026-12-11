"""Tests for the one-time script that tags released files in S3."""

from datetime import datetime

import boto3
import pytest
from moto import mock_s3

from scripts.release import tag_released_files_in_s3 as tag_script
from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.lambda_code.SDSCode.release_tags import (
    is_tagged_released,
    tag_released,
)
from tests.conftest import in_memory_session

BUCKET = "test-data-bucket"
RELEASED_V1 = "imap/hit/l2/2026/02/imap_hit_l2_summed-intensity_20260201_v001.0001.cdf"
RELEASED_V2 = "imap/hit/l2/2026/02/imap_hit_l2_summed-intensity_20260201_v002.0001.cdf"
UNRELEASED = "imap/hit/l2/2026/02/imap_hit_l2_summed-intensity_20260202_v002.0001.cdf"
ANCILLARY = "imap/ancillary/hit/imap_hit_l1b-cal_20260101_v001.cdf"


@pytest.fixture(autouse=True)
def _set_env(monkeypatch):
    """Use fake AWS credentials for the mocked bucket."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def s3_client():
    """Mock S3 with a data bucket holding every file, none of them tagged."""
    with mock_s3():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        for key in (RELEASED_V1, RELEASED_V2, UNRELEASED, ANCILLARY):
            client.put_object(Bucket=BUCKET, Key=key, Body=key.encode())
        yield client


@pytest.fixture
def session():
    """Create a test database with released and unreleased files."""
    with in_memory_session() as session:
        for file_path, major_version, start_date, released in (
            (RELEASED_V1, 1, "20260201", True),
            (RELEASED_V2, 2, "20260201", True),
            (UNRELEASED, 2, "20260202", False),
        ):
            session.add(
                models.ScienceFiles(
                    file_path=file_path,
                    instrument="hit",
                    data_level="l2",
                    descriptor="summed-intensity",
                    start_date=datetime.strptime(start_date, "%Y%m%d"),
                    major_version=major_version,
                    minor_version=1,
                    extension="cdf",
                    released=released,
                )
            )
        session.add(
            models.AncillaryFiles(
                file_path=ANCILLARY,
                instrument="hit",
                descriptor="l1b-cal",
                start_date=datetime(2026, 1, 1),
                version="v001",
                extension="cdf",
            )
        )
        session.commit()
        yield session


def _tagged(s3_client):
    return {
        key
        for key in (RELEASED_V1, RELEASED_V2, UNRELEASED, ANCILLARY)
        if is_tagged_released(s3_client, BUCKET, key)
    }


def test_dry_run_tags_nothing(session, s3_client):
    """A dry run lists the released files and leaves every object untagged."""
    assert tag_script.main(["--bucket", BUCKET, "--dry-run"]) == 0
    assert _tagged(s3_client) == set()


def test_tags_every_released_science_version(session, s3_client):
    """Every released science version is tagged; unreleased files aren't."""
    assert tag_script.main(["--bucket", BUCKET]) == 0
    assert _tagged(s3_client) == {RELEASED_V1, RELEASED_V2}


def test_ancillary_files_on_request(session, s3_client):
    """Ancillary files are tagged only when their table is asked for."""
    args = ["--bucket", BUCKET, "--table", "science", "--table", "ancillary"]
    assert tag_script.main(args) == 0
    assert _tagged(s3_client) == {RELEASED_V1, RELEASED_V2, ANCILLARY}


def test_rerunning_skips_tagged_files(session, s3_client):
    """Files that already have the tag are left alone, so it's safe to re-run."""
    tag_released(s3_client, BUCKET, RELEASED_V1)
    assert tag_script.main(["--bucket", BUCKET]) == 0
    assert tag_script.main(["--bucket", BUCKET]) == 0
    assert _tagged(s3_client) == {RELEASED_V1, RELEASED_V2}


def test_exit_status_when_a_file_cant_be_tagged(session, s3_client):
    """A released file missing from S3 is reported, and the exit status is 1."""
    s3_client.delete_object(Bucket=BUCKET, Key=RELEASED_V2)
    assert tag_script.main(["--bucket", BUCKET]) == 1
    # The other released file is still tagged.
    assert is_tagged_released(s3_client, BUCKET, RELEASED_V1)
