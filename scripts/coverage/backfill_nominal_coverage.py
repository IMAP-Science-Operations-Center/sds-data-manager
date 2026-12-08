r"""Fill in nominal coverage for file rows that don't have it, then report on it.

The indexers have worked out each new file's nominal coverage since the
``nominal_coverage_start`` and ``nominal_coverage_end`` columns were added (see
"File coverage" in docs/imap-architecture.md). Rows indexed before then are NULL,
and overlap queries miss them. This script fills them in, using the same function
as the SPICE indexer (``coverage_fill.fill_missing_coverage``), then reports on
every row it was asked about.

It's safe to stop and re-run: each batch of 500 rows is committed on its own, and
only rows whose ``nominal_coverage_start`` is still NULL are looked at, so a
re-run picks up where the last one stopped. Run it again by hand whenever rows
need repairing.

Run it after the Alembic migration that adds the columns, from a machine that can
reach the database, with AWS credentials for the same account. Pointings are
looked up through the SDC API: production's by default, or set
``IMAP_DATA_ACCESS_URL`` to use another environment's::

    SECRET_NAME=sdp-database-cred \
        poetry run python -m scripts.coverage.backfill_nominal_coverage --dry-run

    # Against dev:
    SECRET_NAME=sdp-database-cred \
    IMAP_DATA_ACCESS_URL=https://api.dev.imap-mission.com \
        poetry run python -m scripts.coverage.backfill_nominal_coverage

``--dry-run`` works out every NULL row's coverage and counts the outcomes without
storing anything. ``--table``, ``--instrument``, ``--data-level`` and
``--descriptor`` narrow the run, to backfill one product at a time.

The fill counts each row it looks at as one of:

- **filled**: coverage stored (or, in a dry run, would be)
- **pointing not found**: the file covers a pointing that isn't in the SDC's
  repoint files yet, or hasn't ended. The SPICE indexer fills these after the
  next repoint file.
- **no coverage applies**: the file's name doesn't say what it covers, for
  example a product no job in the dependency YAML makes
- **error**: anything else. The first is logged with its traceback.

The report then covers every row in scope, by table, instrument, data level and
descriptor:

- **no coverage**: ``nominal_coverage_start`` is NULL
- **bad span**: the coverage doesn't end after it starts
- **other day**: the coverage starts on a different UTC day than ``start_date``,
  the date in the file name. Expected for some pointing files, whose pointing can
  start the day before or after the date in their name; anything else needs a
  look.

The script exits with status 1 if any row's coverage failed with an error or any
row has a bad span.
"""

import argparse
import csv
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import literal, select

from sds_data_manager.lambda_code.SDSCode.database import database as db
from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas import coverage_fill

logger = logging.getLogger(__name__)

TABLES = {
    "science": models.ScienceFiles,
    "quicklook": models.QuicklookFiles,
    "ancillary": models.AncillaryFiles,
}

# Problems the report counts, with a few example file paths of each.
NO_COVERAGE = "no coverage"
BAD_SPAN = "bad span"
OTHER_DAY = "other day"
PROBLEMS = (NO_COVERAGE, BAD_SPAN, OTHER_DAY)
EXAMPLES = 3

# Rows read at a time for the report.
REPORT_BATCH = 10_000


@dataclass
class ProductReport:
    """The report for one product: rows, problem counts and example paths."""

    rows: int = 0
    counts: dict = field(default_factory=lambda: dict.fromkeys(PROBLEMS, 0))
    examples: dict = field(default_factory=lambda: {p: [] for p in PROBLEMS})

    def add(self, problem: str, file_path: str) -> None:
        """Count a problem, keeping the first few file paths."""
        self.counts[problem] += 1
        if len(self.examples[problem]) < EXAMPLES:
            self.examples[problem].append(file_path)


def _utc(value: datetime | None) -> datetime | None:
    """Return a timestamp in UTC. A naive one (SQLite drops zones) is UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def build_report(tables, filters: dict) -> dict[tuple, ProductReport]:
    """Check every row in scope, by product.

    Parameters
    ----------
    tables : sequence of models
        The tables to report on.
    filters : dict
        Column values a row must have, e.g. ``{"instrument": "swe"}``. A table
        without one of the columns (ancillary has no data level) is left out.

    Returns
    -------
    dict
        ``{(table name, instrument, data level or "", descriptor): ProductReport}``
    """
    report: dict[tuple, ProductReport] = {}
    for table in tables:
        if any(not hasattr(table, column) for column in filters):
            continue
        # Ancillary files have no data level; report theirs as "".
        query = select(
            table.file_path,
            table.instrument,
            table.data_level if hasattr(table, "data_level") else literal(""),
            table.descriptor,
            table.start_date,
            table.nominal_coverage_start,
            table.nominal_coverage_end,
        )
        for column, value in filters.items():
            query = query.where(getattr(table, column) == value)
        with db.Session() as session:
            rows = session.execute(query.execution_options(yield_per=REPORT_BATCH))
            for path, instrument, level, descriptor, start_date, *coverage in rows:
                key = (table.__tablename__, str(instrument), str(level), descriptor)
                product = report.setdefault(key, ProductReport())
                product.rows += 1
                start, end = (_utc(value) for value in coverage)
                if start is None:
                    product.add(NO_COVERAGE, path)
                    continue
                if end is not None and end <= start:
                    product.add(BAD_SPAN, path)
                if start.date() != start_date.date():
                    product.add(OTHER_DAY, path)
    return report


def log_report(report: dict[tuple, ProductReport]) -> None:
    """Log totals by table, then every product with a problem."""
    totals: dict[str, ProductReport] = {}
    for (table, *_), product in report.items():
        total = totals.setdefault(table, ProductReport())
        total.rows += product.rows
        for problem in PROBLEMS:
            total.counts[problem] += product.counts[problem]
    for table, total in totals.items():
        counts = ", ".join(f"{p}: {total.counts[p]}" for p in PROBLEMS)
        logger.info(f"{table}: {total.rows} rows; {counts}")

    for key, product in sorted(report.items()):
        if not any(product.counts.values()):
            continue
        name = " ".join(part for part in key if part)
        counts = ", ".join(
            f"{p}: {product.counts[p]}" for p in PROBLEMS if product.counts[p]
        )
        logger.info(f"{name}: {product.rows} rows; {counts}")
        for problem in PROBLEMS:
            for path in product.examples[problem]:
                logger.info(f"    {problem}: {path}")


def write_csv(report: dict[tuple, ProductReport], path: Path) -> None:
    """Write one line per product, with its row count and problem counts."""
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["table", "instrument", "data_level", "descriptor", "rows", *PROBLEMS]
        )
        for key, product in sorted(report.items()):
            writer.writerow(
                [*key, product.rows, *(product.counts[p] for p in PROBLEMS)]
            )


def main(argv: list[str] | None = None) -> int:
    """Fill coverage and report on it, from the command line.

    Parameters
    ----------
    argv : list[str], optional
        Command-line arguments. Defaults to sys.argv.

    Returns
    -------
    int
        Exit status: 0 on success, 1 if any row's coverage failed with an error
        or any row has a bad span.
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--table",
        choices=sorted(TABLES),
        action="append",
        dest="tables",
        help="Table to fill. Repeat for several. Default: all three.",
    )
    parser.add_argument("--instrument", help="Only rows for this instrument.")
    parser.add_argument(
        "--data-level",
        help="Only rows at this data level. Leaves out ancillary files.",
    )
    parser.add_argument("--descriptor", help="Only rows with this descriptor.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Work out coverage and count the outcomes without storing anything.",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Don't fill anything; only report on the rows as they are.",
    )
    parser.add_argument(
        "--csv", type=Path, help="Also write the report, one line per product."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    tables = [TABLES[name] for name in (args.tables or TABLES)]
    filters = {
        column: value
        for column, value in (
            ("instrument", args.instrument),
            ("data_level", args.data_level),
            ("descriptor", args.descriptor),
        )
        if value is not None
    }
    status = 0

    if not args.report_only:
        result = coverage_fill.fill_missing_coverage(
            tables=tables, dry_run=args.dry_run, **filters
        )
        logger.info(
            f"{'Dry run, nothing stored. ' if args.dry_run else ''}"
            f"Rows looked at, by outcome: {result.summary()}"
        )
        if any(outcome == coverage_fill.ERROR for _, outcome in result.counts):
            status = 1
        if args.dry_run:
            return status

    report = build_report(tables, filters)
    log_report(report)
    if args.csv:
        write_csv(report, args.csv)
        logger.info(f"Wrote the report to {args.csv}")
    if any(product.counts[BAD_SPAN] for product in report.values()):
        status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
