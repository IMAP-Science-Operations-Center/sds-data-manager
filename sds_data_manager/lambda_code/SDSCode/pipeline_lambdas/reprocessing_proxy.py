"""Forward reprocessing events to Dagster."""

import json
import logging
import os
from pathlib import Path

import boto3
import yaml

from ..utils.reprocessing_utils import validate_reprocess_params

sqs_client = boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-west-2"))
# Logger setup
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def strip_key(key: str):
    """Normalize job node key."""
    # Calling split with the default sep will split and trim
    # any white space.
    return "".join(key.split())


def node_exists(yaml_dir: Path, instrument, data_level, descriptor) -> bool:
    """Check if a descriptor exists in the dependency config file.

    ``yaml_dir`` is the directory that directly contains the
    ``imap_<instrument>_dependencies.yaml`` files. In the deployed lambda this is
    ``/opt``, where the dependency YAML layer extracts its contents flat.
    """
    yaml_file = yaml_dir / f"imap_{instrument}_dependencies.yaml"
    if not yaml_file.exists():
        raise FileNotFoundError(
            f"Dependency configuration file not found for '{instrument}' at {yaml_file}"
        )

    with open(yaml_file) as f:
        instrument_config = yaml.safe_load(f)

    if not instrument_config:
        raise ValueError(
            f"Dependency content is empty for '{instrument}' in {yaml_file}"
        )
    key_to_check = f"({data_level},{descriptor})"

    for key_str, value in instrument_config.items():
        # Skip any anchor definitions (common dependency groups).
        if not key_str.startswith("("):
            continue

        # Users can request reprocessing by specifying an output node e.g.
        # (swe, l1a, sci) or the job node its self e.g. (swe, l1a, all) so
        # check both jobs nodes and output nodes.
        if key_to_check == strip_key(key_str):
            return True
        outputs_list = value.get("outputs") or []
        if any(
            [
                (
                    output["descriptor"] == descriptor
                    and output["data_type"] == data_level
                )
                for output in outputs_list
            ]
        ):
            return True

    return False


def lambda_handler(event, context):
    """Forward events to a reprocessing queue."""
    params = event.get("queryStringParameters", {})

    logger.info(
        f"Received event: {json.dumps(event, indent=2)}. Sending to reprocessing queue"
    )
    instrument = params.get("instrument")
    data_level = params.get("data_level")
    descriptor = params.get("descriptor")
    start_date = params.get("start_date")
    end_date = params.get("end_date")
    # Validate input params.
    error = validate_reprocess_params(
        instrument, data_level, descriptor, start_date, end_date
    )

    if error:
        return {
            "statusCode": 400,
            "body": json.dumps({"message": error}),
        }
    if descriptor:
        # Validate that the DependencyNode exists in the YAML file.
        dependency_yaml_dir = Path(os.environ["DEPENDENCY_DIR"])
        exits = node_exists(dependency_yaml_dir, instrument, data_level, descriptor)
        if not exits:
            return {
                "statusCode": 400,
                "body": json.dumps(
                    {
                        "message": f"Unknown descriptor '{descriptor}' for "
                        f"instrument '{instrument}'."
                    }
                ),
            }
    response = sqs_client.send_message(
        QueueUrl=os.environ["QUEUE_URL"],
        MessageBody=json.dumps(params),
        MessageGroupId="reprocess",
    )
    reprocess_id = response["MessageId"]
    logger.info(f"Queued reprocessing request with reprocess_id={reprocess_id}")

    return {
        "statusCode": 200,
        "body": json.dumps(
            {"message": "Reprocess job queued", "reprocess_id": reprocess_id}
        ),
    }
