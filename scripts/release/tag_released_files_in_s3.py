r"""Tag every released file's S3 object with ``released=true``.

The ``released`` column in the database is the only record of which science
files have been released, and a lost row loses it: the database synchronizer, for
example, adds deleted rows back unreleased. Since the release API started tagging
released files in S3, the tag keeps a copy on the object itself, which the data
bucket also replicates to its backup bucket, and the synchronizer restores
released rows from it.

This one-time script tags the files that were released before that, and can be
re-run to tag any file the release API couldn't. Files that already have the tag
are skipped, and no other tag is changed.

By default only science files are tagged, since only they start unreleased.
Ancillary files are released on ingestion; pass ``--table ancillary`` (alone or
alongside ``--table science``) to tag those too.

Run it from a machine that can reach the production database, with AWS
credentials for the production account::

    SECRET_NAME=sdp-database-cred \
        poetry run python -m scripts.release.tag_released_files_in_s3 --dry-run

``--dry-run`` lists the released files without tagging them. Drop it to tag. The
script exits with status 1 if any file couldn't be tagged.
"""

import argparse
import logging
import sys

import boto3

from scripts.release.copy_released_files_to_public_bucket import (
    SOURCE_BUCKET,
    TABLES,
    get_released_file_paths,
)
from sds_data_manager.lambda_code.SDSCode.release_tags import tag_all_released

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    """Tag released files from the command line.

    Parameters
    ----------
    argv : list[str], optional
        Command-line arguments. Defaults to sys.argv.

    Returns
    -------
    int
        Exit status: 0 on success, 1 if any file couldn't be tagged.
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--table",
        choices=sorted(TABLES),
        action="append",
        dest="tables",
        help="Table to tag released files from. Repeat for several. Default: science.",
    )
    parser.add_argument("--bucket", default=SOURCE_BUCKET)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List the released files without tagging them.",
    )
    parser.add_argument(
        "--workers", type=int, default=16, help="Number of files to tag at once."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    released = get_released_file_paths(args.tables or ["science"])
    logger.info(f"{len(released)} released files in the database")
    if args.dry_run:
        for file_path in released:
            logger.info(f"Would tag {file_path}")
        return 0

    tagged, failures = tag_all_released(
        boto3.client("s3"), args.bucket, released, workers=args.workers
    )
    logger.info(
        f"Tagged {len(tagged)} files; {len(released) - len(tagged) - len(failures)} "
        f"already had the tag; {len(failures)} failed"
    )
    for file_path, error in sorted(failures.items()):
        logger.error(f"Couldn't tag {file_path}: {error}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
