"""Tests for the reprocessing proxy lambda."""

import json
import os
import shutil
from pathlib import Path
from unittest import mock
from unittest.mock import Mock

from dagster.components.testing.test_cases import pytest

from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas import reprocessing_proxy

# Source directory of the DependencyYamlsLayer asset in instrument_lambdas.py.
DEPENDENCY_LAYER_ASSET = (
    Path(__file__).parents[2] / "sds_data_manager" / "orchestration" / "dependencies"
)


@pytest.fixture
def opt_dir(tmp_path):
    """Recreate the deployed /opt layout of the dependency YAML layer.

    Lambda extracts a layer's asset contents directly into /opt, so the YAML
    files end up at /opt/imap_<instrument>_dependencies.yaml (no subdirectory).
    """
    opt = tmp_path / "opt"
    shutil.copytree(DEPENDENCY_LAYER_ASSET, opt)
    return opt


@pytest.fixture(autouse=True)
def mock_env(opt_dir):
    """Mock environment variables, matching the deployed lambda config."""
    env_vars = {
        "AWS_REGION": "us-west-2",
        "QUEUE_URL": "test-queue",
        "DEPENDENCY_DIR": str(opt_dir),
    }
    with mock.patch.dict(os.environ, env_vars):
        yield


@pytest.fixture
def mock_sqs_client(monkeypatch):
    """Replace the module SQS client with a mock."""
    client = Mock()
    client.send_message.return_value = {"MessageId": "test-id"}
    monkeypatch.setattr(reprocessing_proxy, "sqs_client", client)
    return client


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
    params = {
        "instrument": "swe",
        "descriptor": "sci",
        "data_level": "l1a",
        "end_date": "20260101",
    }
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


def test_opt_dir_matches_layer_layout(opt_dir):
    """The YAMLs sit directly in /opt, not under a dependencies/ subdirectory."""
    assert (opt_dir / "imap_idex_dependencies.yaml").is_file()
    assert not (opt_dir / "dependencies").exists()


@pytest.mark.parametrize("descriptor", ["all", "sci-10days"])
def test_lambda_handler_known_descriptor_is_queued(mock_sqs_client, descriptor):
    """A valid job node or output node descriptor is validated and enqueued."""
    params = {
        "instrument": "idex",
        "data_level": "l1a",
        "descriptor": descriptor,
        "start_date": "20260101",
        "end_date": "20260101",
    }

    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["reprocess_id"] == "test-id"
    mock_sqs_client.send_message.assert_called_once()
    assert json.loads(mock_sqs_client.send_message.call_args.kwargs["MessageBody"]) == (
        params
    )


def test_lambda_handler_unknown_descriptor_is_rejected(mock_sqs_client):
    """An unknown descriptor returns 400 and nothing is enqueued."""
    params = {
        "instrument": "idex",
        "data_level": "l1a",
        "descriptor": "fake-desc",
        "start_date": "20260101",
        "end_date": "20260101",
    }

    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )

    assert response["statusCode"] == 400
    assert json.loads(response["body"])["message"] == (
        "Unknown descriptor 'fake-desc' for instrument 'idex'."
    )
    mock_sqs_client.send_message.assert_not_called()


def test_lambda_handler_multiple_errors(mock_sqs_client):
    """All validation errors are reported together, one per line."""
    params = {
        "instrument": "idex",
        "data_level": "l1a",
        "descriptor": "all",
    }

    response = reprocessing_proxy.lambda_handler(
        {"queryStringParameters": params}, None
    )

    assert response["statusCode"] == 400
    assert json.loads(response["body"])["message"] == (
        "Missing 'start_date' parameter.\nMissing 'end_date' parameter."
    )
    mock_sqs_client.send_message.assert_not_called()


def test_node_exists(opt_dir):
    """Test that the node_exists function works correctly."""
    yaml_dir = opt_dir

    # Test case #1: Check that a job with a known descriptor exists
    exists = reprocessing_proxy.node_exists(yaml_dir, "idex", "l1a", "all")
    assert exists
    # Test case #2: Check that an output with a known descriptor exists
    exists = reprocessing_proxy.node_exists(yaml_dir, "idex", "l1a", "sci-10days")
    assert exists

    # Test case #3: Check that a nonexistent combo returns false
    exists = reprocessing_proxy.node_exists(yaml_dir, "idex", "l1a", "fake-desc")
    assert not exists
