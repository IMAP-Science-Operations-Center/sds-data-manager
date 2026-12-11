"""Tests for recording released files as a tag on their S3 objects."""

import pytest

from sds_data_manager.lambda_code.SDSCode.release_tags import (
    RELEASED_TAG,
    is_tagged_released,
    tag_all_released,
    tag_released,
)

BUCKET = "test-data-bucket"
KEY = "imap/hit/l2/2026/02/imap_hit_l2_summed-intensity_20260201_v001.0001.cdf"


@pytest.fixture
def s3(s3_client):
    """Return the mocked S3 client, with one untagged object in the bucket."""
    s3_client.put_object(Bucket=BUCKET, Key=KEY, Body=b"data")
    return s3_client


def _tags(s3, key=KEY):
    return s3.get_object_tagging(Bucket=BUCKET, Key=key)["TagSet"]


def test_tag_released(s3):
    """An untagged object gets the tag, and reads back as released."""
    assert not is_tagged_released(s3, BUCKET, KEY)
    assert tag_released(s3, BUCKET, KEY) is True
    assert _tags(s3) == [RELEASED_TAG]
    assert is_tagged_released(s3, BUCKET, KEY)


def test_tag_released_keeps_other_tags(s3):
    """Tagging replaces only the released tag, never the object's other tags."""
    s3.put_object_tagging(
        Bucket=BUCKET,
        Key=KEY,
        Tagging={
            "TagSet": [
                {"Key": "owner", "Value": "hit"},
                {"Key": "released", "Value": "false"},
            ]
        },
    )

    assert tag_released(s3, BUCKET, KEY) is True

    assert sorted(_tags(s3), key=lambda tag: tag["Key"]) == [
        {"Key": "owner", "Value": "hit"},
        RELEASED_TAG,
    ]


def test_tag_released_twice(s3):
    """An object that's already tagged is left alone."""
    tag_released(s3, BUCKET, KEY)
    assert tag_released(s3, BUCKET, KEY) is False
    assert _tags(s3) == [RELEASED_TAG]


def test_tag_all_released(s3):
    """Many objects are tagged; a missing one is reported, not raised."""
    tag_released(s3, BUCKET, KEY)
    other = KEY.replace("20260201", "20260202")
    s3.put_object(Bucket=BUCKET, Key=other, Body=b"data")
    missing = KEY.replace("20260201", "20260203")

    tagged, failures = tag_all_released(s3, BUCKET, [KEY, other, missing])

    assert tagged == [other]
    assert list(failures) == [missing]
    assert is_tagged_released(s3, BUCKET, other)
