"""Synchronize the file tables in the database with the files in the S3 bucket.

The synchronizer lists every file under ``imap/`` in the data bucket and compares
the list with the file tables. A file in S3 with no row gets a row, and a row whose
file isn't in S3 is deleted.

**It's a dry run unless asked otherwise.** Invoke it with ``{"dry_run": false}`` to
change the database; any other event only reports what it would do. Run a dry run
first and check the report: deleting a row loses its ``released`` flag.

A science file that's added back is released if its S3 object has the
``released=true`` tag, which the release API adds (see ``release_tags.py``).
Otherwise it starts unreleased, and stays private until the release that covered
it is run again.

It refuses to change anything if the S3 listing is empty, so a wrong bucket or a
permissions problem can't empty the file tables.
"""

import logging
import os
from datetime import datetime

import boto3
import imap_data_access
from sqlalchemy import delete, select

from ..pipeline_lambdas import spice_indexer
from ..pipeline_lambdas.coverage_fill import coverage_columns
from ..release_tags import is_tagged_released
from . import database as db
from . import models

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# The tables kept in step with S3. Quicklook files and dependency files aren't
# indexed by this Lambda.
SYNCED_TABLES = (
    models.ScienceFiles,
    models.AncillaryFiles,
    models.ReleaseFiles,
    models.SPICEFiles,
    models.SmallForcesFile,
    models.SpinFiles,
    models.RepointFiles,
)
# S3 keys containing these aren't indexed into the file tables.
IGNORED_KEYS = ("dependency/", "quicklook/")
# How many file paths of each kind to include in the returned report. Every path is
# logged.
REPORT_EXAMPLES = 20


def lambda_handler(event, context):
    """Synchronize the file tables with the S3 bucket.

    Parameters
    ----------
    event : dict
        ``{"dry_run": false}`` to change the database. With no event, or any other
        ``dry_run`` value, it only reports what it would do.
    context : LambdaContext
        Not used.

    Returns
    -------
    dict
        What was (or would be) added and deleted, by kind and table, with example
        file paths.
    """
    dry_run = _dry_run(event)
    logger.info(f"Synchronizing the database with S3 (dry run: {dry_run})")

    bucket = os.getenv("S3_BUCKET")
    s3_client = boto3.client("s3")
    s3_files = _list_s3_files(s3_client, bucket)
    if not s3_files:
        message = (
            "The S3 listing is empty, so nothing was changed. Check the S3_BUCKET "
            "setting and the Lambda's permissions."
        )
        logger.error(message)
        return {"dry_run": dry_run, "error": message}

    with db.Session() as session:
        db_files = {
            table: set(session.scalars(select(table.file_path)).all())
            for table in SYNCED_TABLES
        }
    in_db = set().union(*db_files.values())

    # Files to add, grouped by what kind of row they'd become
    to_add: dict[str, list[tuple[str, object]]] = {}
    for file_path in sorted(set(s3_files) - in_db):
        imap_file = _parse(file_path)
        kind = _kind(imap_file)
        to_add.setdefault(kind, []).append((file_path, imap_file))
    to_delete = {
        table: sorted(paths - s3_files.keys()) for table, paths in db_files.items()
    }
    # Science files are unreleased by default, so check which ones were released
    # before their rows were lost.
    released, tag_errors = _released_by_tag(
        s3_client, bucket, [path for path, _ in to_add.get("science", [])]
    )

    report = _report(dry_run, len(s3_files), to_add, to_delete)
    report["science_released_from_tags"] = len(released)
    report["science_tag_read_errors"] = len(tag_errors)
    if released:
        logger.info(
            f"Science files to add as released, from their S3 tag "
            f"[{len(released)}]: {sorted(released)}"
        )
    if dry_run:
        logger.info("Dry run: nothing was changed")
        return report

    _apply(s3_files, to_add, to_delete, released)
    return report


def _dry_run(event) -> bool:
    """Return whether this is a dry run. Only ``"dry_run": false`` changes data."""
    value = (event or {}).get("dry_run", True)
    if not isinstance(value, bool):
        raise ValueError(f"dry_run must be true or false, not {value!r}")
    return value


def _list_s3_files(s3_client, bucket: str) -> dict:
    """Return ``{key: LastModified}`` for every file to index under ``imap/``."""
    paginator = s3_client.get_paginator("list_objects_v2")
    files = {}
    for page in paginator.paginate(Bucket=bucket, Prefix="imap/"):
        for obj in page.get("Contents", []):
            if not any(ignored in obj["Key"] for ignored in IGNORED_KEYS):
                files[obj["Key"]] = obj["LastModified"]
    return files


def _released_by_tag(s3_client, bucket: str, keys: list[str]):
    """Return the keys tagged released, and ``{key: error}`` for unreadable tags.

    A file whose tag can't be read is treated as unreleased, so a problem here can
    never make a file public.
    """
    released, errors = set(), {}
    for key in keys:
        try:
            if is_tagged_released(s3_client, bucket, key):
                released.add(key)
        except Exception as error:
            errors[key] = str(error)
            logger.warning(f"Couldn't read the tags of {key}: {error}")
    return released, errors


def _parse(file_path: str):
    """Return the file's IMAP file path object, or None if its name isn't valid."""
    filename = os.path.basename(file_path)
    try:
        return imap_data_access.file_validation.generate_imap_file_path(filename)
    except ValueError as error:
        logger.warning(f"Skipping {file_path}: {error}")
        return None


def _kind(imap_file) -> str:
    """Return the kind of row a file becomes, or "skipped"."""
    # Release manifests are ancillary file paths, so check for them first.
    if isinstance(imap_file, imap_data_access.ReleaseFilePath):
        return "release"
    if isinstance(imap_file, imap_data_access.AncillaryFilePath):
        return "ancillary"
    if isinstance(imap_file, imap_data_access.ScienceFilePath):
        return "science"
    if isinstance(imap_file, imap_data_access.SPICEFilePath):
        return f"spice: {imap_file.spice_metadata['type']}"
    return "skipped"


def _report(dry_run, s3_count, to_add, to_delete) -> dict:
    """Log what will change, and return it as a summary."""
    for kind, files in to_add.items():
        paths = [path for path, _ in files]
        logger.info(f"S3 files to add as {kind} [{len(paths)}]: {paths}")
    for table, paths in to_delete.items():
        if paths:
            logger.info(
                f"{table.__tablename__} rows to delete, with no file in S3 "
                f"[{len(paths)}]: {paths}"
            )
    return {
        "dry_run": dry_run,
        "s3_files": s3_count,
        "to_add": {kind: len(files) for kind, files in to_add.items()},
        "to_delete": {
            table.__tablename__: len(paths)
            for table, paths in to_delete.items()
            if paths
        },
        "examples": {
            "to_add": {
                kind: [path for path, _ in files[:REPORT_EXAMPLES]]
                for kind, files in to_add.items()
            },
            "to_delete": {
                table.__tablename__: paths[:REPORT_EXAMPLES]
                for table, paths in to_delete.items()
                if paths
            },
        },
    }


def _apply(s3_files, to_add, to_delete, released) -> None:
    """Add the missing rows and delete the rows with no file in S3."""
    # The SPICE indexer writes its own rows, in its own transactions.
    for kind, files in to_add.items():
        if kind.startswith("spice: "):
            for file_path, imap_file in files:
                _index_spice_file(file_path, imap_file.spice_metadata["type"])

    records = []
    for kind, files in to_add.items():
        if kind in ("science", "ancillary", "release"):
            records.extend(
                _new_row(
                    kind,
                    file_path,
                    imap_file,
                    s3_files[file_path],
                    released=file_path in released,
                )
                for file_path, imap_file in files
            )

    with db.Session() as session:
        session.add_all(records)
        for table, paths in to_delete.items():
            if paths:
                session.execute(delete(table).where(table.file_path.in_(paths)))
        session.commit()
    logger.info("The database now matches S3")


def _index_spice_file(file_path: str, spice_type: str) -> None:
    """Index a SPICE, spin, small forces or repoint file into its tables."""
    if spice_type == "repoint":
        spice_indexer.index_pointing_data(file_path)
        spice_indexer.index_repoint_file(file_path)
    elif spice_type in spice_indexer.LEGACY_TABLE_INDEXERS:
        # TODO: Remove this branch in #1737 so the else branch indexes these files.
        logger.info(f"Indexing {file_path} to SPICE and {spice_type} tables")
        spice_indexer.index_spin_or_small_forces_file(file_path, spice_type)
    else:
        spice_indexer.index_spice_file(file_path)


def _new_row(kind: str, file_path: str, imap_file, ingestion_date, released=False):
    """Build the row for a science, ancillary or release file.

    ``released`` marks a science file whose S3 object is tagged released.
    """
    filename = os.path.basename(file_path)
    params = imap_file.extract_filename_components(filename)
    params.pop("mission")
    params["start_date"] = datetime.strptime(params.pop("start_date"), "%Y%m%d")
    if params.get("end_date"):
        params["end_date"] = datetime.strptime(params.pop("end_date"), "%Y%m%d")
    params["file_path"] = file_path
    params["ingestion_date"] = ingestion_date
    # "released" is left to each table's default (unreleased for science files,
    # released for ancillary files and release manifests), except for a science
    # file whose S3 object is tagged released.
    if released:
        params["released"] = True

    if kind == "release":
        return models.ReleaseFiles(**params)

    # This Lambda has no internet access, so it can't look up pointing times.
    # Coverage for files without a pointing comes from the name alone. Files with
    # one get NULL coverage, which the SPICE indexer fills in when it indexes the
    # next repoint file.
    if params.get("repointing") is None:
        params.update(coverage_columns(filename))
    if kind == "ancillary":
        return models.AncillaryFiles(**params)
    return models.ScienceFiles(**params)
