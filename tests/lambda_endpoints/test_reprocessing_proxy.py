"""Tests for the reprocessing proxy lambda."""

import json
import os
from pathlib import Path
from unittest import mock
from unittest.mock import Mock

from dagster.components.testing.test_cases import pytest

from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas import reprocessing_proxy


@pytest.fixture(autouse=True)
def mock_env():
    """Mock environment variables."""
    env_vars = {"AWS_REGION": "us-west-2", "QUEUE_URL": "test-queue"}
    with mock.patch.dict(os.environ, env_vars):
        yield


def test_reprocessing_proxy_returns_reprocess_id(monkeypatch):
    """Test that the SQS MessageId is returned as the reprocess_id."""
    mock_sqs_client = Mock()
    mock_sqs_client.send_message.return_value = {"MessageId": "test-id"}
    monkeypatch.setattr(reprocessing_proxy, "sqs_client", mock_sqs_client)

    params = {"instrument": "idex", "start_date": "20260101", "end_date": "20260101"}

    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["reprocess_id"] == "test-id"


def test_invalid_params():
    """Test that an invalid params returns a 400 status code."""
    # Test case #1: Descriptor is supplied but data_level is not.
    params = {
        "instrument": "swe",
        "descriptor": "sci",
        "start_date": "20260101",
        "end_date": "20260101",
    }
    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )
    assert response["statusCode"] == 400
    assert (
        json.loads(response["body"])["message"]
        == "Both data_level and descriptor must be provided or both omitted."
    )

    # Test case #2: Start date is missing
    params = {"instrument": "swe", "descriptor": "sci", "end_date": "20260101"}
    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )
    assert response["statusCode"] == 400
    assert json.loads(response["body"])["message"] == "Missing 'start_date' parameter."

    # Test case #3: Invalid instrument
    params = {"instrument": "invalid", "start_date": "20260101", "end_date": "20260101"}
    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )
    assert response["statusCode"] == 400
    assert (
        json.loads(response["body"])["message"]
        == "'invalid' is not a valid instrument."
    )

    # Test case #4: Not a valid reprocessing instrument. (ialirt is handled separately).
    params["instrument"] = "ialirt"
    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )
    assert response["statusCode"] == 400
    assert (
        json.loads(response["body"])["message"] == "'ialirt' is not a valid instrument."
    )

    # Test case #5: Not a valid data_level
    params = {
        "instrument": "swe",
        "descriptor": "sci",
        "end_date": "20260101",
        "start_date": "20260101",
        "data_level": "l4",
    }
    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )
    assert response["statusCode"] == 400
    assert json.loads(response["body"])["message"] == "'l4' is not a valid data level."


def test_descriptor_exists():
    """Test that the descriptor_exists function works correctly."""
    yaml_dir = Path("sds_data_manager/orchestration")

    # Test case #1: Check that a job with a known descriptor exists
    exists = reprocessing_proxy.descriptor_exists(yaml_dir, "idex", "l1a", "all")
    assert exists
    # Test case #2: Check that an output with a known descriptor exists
    exists = reprocessing_proxy.descriptor_exists(yaml_dir, "idex", "l1a", "sci-10days")
    assert exists

    # Test case #3: Check that a nonexistent combo returns false
    exists = reprocessing_proxy.descriptor_exists(yaml_dir, "idex", "l1a", "fake-desc")
    assert not exists
