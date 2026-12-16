"""I-ALiRT SSR archive lambda."""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import imap_data_access
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from ialirt_constants import DAY_PARTS
from imap_processing.cdf.utils import write_cdf
from imap_processing.ialirt.utils.create_xarray import create_xarray_from_records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

LOGICAL_SOURCE = "imap_ialirt_l1_recorded"
# Folder in the I-ALiRT bucket for the recorded CDFs.
ARCHIVE_PREFIX = "recorded_archive/"
# Version of the CDFs this Lambda writes.
DATA_VERSION = "001"
# The daily trigger checks this many days, ending yesterday, and writes any
# complete day that does not have a CDF yet.
LOOKBACK_DAYS = 30
INSTRUMENTS = [
    "mag",
    "swapi",
    "swe",
    "hit",
    "spacecraft",
    "codice_lo",
    "codice_hi",
]


def query_instrument(
    data_table, instrument: str, start_iso: str, end_iso: str
) -> list[dict]:
    """Query database and handles pagination.

    Parameters
    ----------
    data_table : ddb.Table
        SSR database table.
    instrument : str
        Instrument name.
    start_iso : str
        Start date of query.
    end_iso : str
        End date of query.

    Returns
    -------
    items : list
        Items queried for the instrument.
    """
    items: list[dict] = []
    last_key = None

    while True:
        kwargs = dict(
            KeyConditionExpression=(
                Key("instrument_version").eq(f"{instrument}#v001")
                & Key("time_utc").between(start_iso, end_iso)
            ),
        )
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key

        resp = data_table.query(**kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break

    return items


def missing_part(items: list[dict], day: datetime, parts: int) -> bool:
    """Check if any part of the day has no items.

    Parameters
    ----------
    items : list[dict]
        One instrument's items for the day.
    day : datetime
        Day being checked.
    parts : int
        Number of equal parts the day is processed in.

    Returns
    -------
    bool
        True if any part of the day has no items.
    """
    times = [item["time_utc"] for item in items]
    length = timedelta(days=1) / parts
    for i in range(parts):
        start = (day + i * length).isoformat()
        end = (day + (i + 1) * length).isoformat()
        if not any(start <= time < end for time in times):
            return True
    return False


def check_day(data_table, day: datetime) -> list[dict] | None:
    """Return the day's items if every instrument covers the whole day.

    Parameters
    ----------
    data_table : ddb.Table
        SSR database table.
    day : datetime
        The day to check.

    Returns
    -------
    all_items : list[dict] or None
        Items for every instrument, or None if the day should not be written.
    """
    date = day.strftime("%Y%m%d")
    start_iso = day.isoformat()
    end_iso = (day + timedelta(days=1) - timedelta(milliseconds=1)).isoformat(
        timespec="milliseconds"
    )
    all_items = []
    missing = []
    gaps = []
    for inst in INSTRUMENTS:
        inst_items = query_instrument(data_table, inst, start_iso, end_iso)
        logger.info("%s %s: %d items", date, inst, len(inst_items))
        if not inst_items:
            missing.append(inst)
            continue
        # Any part of a split day can be missing.
        if inst in DAY_PARTS and missing_part(inst_items, day, DAY_PARTS[inst]):
            gaps.append(inst)
        all_items.extend(inst_items)

    if missing:
        # Either still being processed, or processing produced nothing.
        logger.error(
            "NEEDS REVIEW %s: no items for %s (may still be processing)",
            date,
            missing,
        )
        return None
    if gaps:
        logger.error("NEEDS REVIEW %s: missing part of day for %s", date, gaps)
        return None
    return all_items


def cdf_exists(bucket: str, key: str) -> bool:
    """Check if the CDF is already in S3.

    Parameters
    ----------
    bucket : str
        S3 bucket name.
    key : str
        S3 key of the CDF.

    Returns
    -------
    bool
        True if the CDF exists.
    """
    try:
        boto3.client("s3").head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
            return False
        raise
    return True


def get_days(detail: dict, now: datetime) -> list[datetime]:
    """Return the days to write.

    Parameters
    ----------
    detail : dict
        The event detail. Empty for the daily trigger, or
        {"start_date": "YYYYMMDD", "end_date": "YYYYMMDD"} (both inclusive)
        for a manual run.
    now : datetime
        The current time.

    Returns
    -------
    days : list[datetime]
        The days to write, oldest first.
    """
    if "start_date" in detail:
        start = datetime.strptime(detail["start_date"], "%Y%m%d")
        end = datetime.strptime(detail["end_date"], "%Y%m%d")
        if end < start:
            raise ValueError(f"end_date {end} is before start_date {start}")
    else:
        end = datetime(now.year, now.month, now.day) - timedelta(days=1)
        start = end - timedelta(days=LOOKBACK_DAYS - 1)
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def lambda_handler(event, context):
    """Query database and generate a cdf for each complete day.

    Parameters
    ----------
    event : dict
        The JSON formatted document with the data required for the
        lambda function to process
    context : LambdaContext
        This object provides methods and properties that provide
        information about the invocation, function,
        and runtime environment.
    """
    logger.info("Received event: %s", json.dumps(event))

    imap_data_access.config["DATA_DIR"] = Path("/tmp")  # noqa: S108

    data_table_name = os.environ.get("TABLE")
    dynamodb = boto3.resource("dynamodb")
    data_table = dynamodb.Table(data_table_name)
    bucket = os.environ.get("S3_BUCKET")
    region = os.environ.get("AWS_REGION")

    for day in get_days(event.get("detail", {}), datetime.now(timezone.utc)):
        date = day.strftime("%Y%m%d")
        output_key = f"{ARCHIVE_PREFIX}{LOGICAL_SOURCE}_{date}_v{DATA_VERSION}.cdf"
        # Prevents duplicate cdfs.
        if cdf_exists(bucket, output_key):
            continue

        all_items = check_day(data_table, day)
        if all_items is None:
            continue

        dataset = create_xarray_from_records(all_items, LOGICAL_SOURCE)
        dataset.attrs["Data_version"] = DATA_VERSION
        dataset.attrs["Start_date"] = date
        cdf_path = write_cdf(
            dataset, istp=True, compression=None, auto_fix_depends=False
        )

        s3_client = boto3.client("s3", region_name=region)
        s3_client.upload_file(
            Filename=str(cdf_path),
            Bucket=bucket,
            Key=output_key,
            ExtraArgs={"ContentType": "application/x-cdf"},
        )
        # One run can write many days, so free /tmp.
        cdf_path.unlink()
        logger.info(f"Uploaded archive file to s3://{bucket}/{output_key}")
