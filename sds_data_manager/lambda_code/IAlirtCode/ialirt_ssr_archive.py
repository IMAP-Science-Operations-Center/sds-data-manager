"""I-ALiRT SSR archive lambda."""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import imap_data_access
import numpy as np
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from imap_processing.cdf.utils import write_cdf
from imap_processing.ialirt.utils.create_xarray import create_xarray_from_records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

LOGICAL_SOURCE = "imap_ialirt_l1_recorded"
# Folder in the I-ALiRT bucket for the recorded CDFs.
ARCHIVE_PREFIX = "recorded_archive/"
# The daily trigger writes the day this many days ago, once L0 has had time
# to arrive and be processed.
LOOKBACK_DAYS = 30
# The I-ALiRT cadence (https://imap-mission.com/ialirt/api) plus ~1 s.
# CoDICE-Hi has a 1 min cadence but is stored as one item every 4 min.
# SWE items are every ~31 s.
MAX_GAP = {
    "mag": timedelta(seconds=5),
    "swapi": timedelta(seconds=13),
    "swe": timedelta(seconds=32),
    "hit": timedelta(seconds=61),
    "spacecraft": timedelta(seconds=61),
    "codice_lo": timedelta(minutes=4, seconds=1),
    "codice_hi": timedelta(minutes=4, seconds=1),
}
INSTRUMENTS = list(MAX_GAP)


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


def has_gap(items: list[dict], day: datetime, max_gap: timedelta) -> bool:
    """Check for a gap longer than max_gap, counting midnight at both ends.

    Parameters
    ----------
    items : list[dict]
        One instrument's items for the day, sorted by time_utc.
    day : datetime
        Day being checked.
    max_gap : timedelta
        Largest time allowed between products.

    Returns
    -------
    bool
        True if there is a gap.
    """
    times = [day, *(item["time_utc"] for item in items), day + timedelta(days=1)]
    return bool(np.any(np.diff(np.array(times, dtype="datetime64[ms]")) > max_gap))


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
        if has_gap(inst_items, day, MAX_GAP[inst]):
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
        logger.error("NEEDS REVIEW %s: gaps in %s", date, gaps)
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
        start = end = datetime(now.year, now.month, now.day) - timedelta(
            days=LOOKBACK_DAYS
        )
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
        output_key = f"{ARCHIVE_PREFIX}{LOGICAL_SOURCE}_{date}_v001.cdf"
        # Prevents duplicate cdfs.
        if cdf_exists(bucket, output_key):
            continue

        all_items = check_day(data_table, day)
        if all_items is None:
            continue

        dataset = create_xarray_from_records(all_items, LOGICAL_SOURCE)
        dataset.attrs["Data_version"] = "001"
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
