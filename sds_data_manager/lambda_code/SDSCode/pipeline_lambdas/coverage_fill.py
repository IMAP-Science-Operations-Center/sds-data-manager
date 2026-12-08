"""Fill in nominal coverage for file rows that don't have it yet.

The indexers work out each file's nominal coverage when they insert its row, but
some rows are left NULL:

- the file covers a pointing that hadn't ended, or wasn't in the SDC's repoint
  files yet, when it was indexed
- the database synchronizer inserted the row; it runs without internet access
- the row is older than the coverage columns

:func:`fill_missing_coverage` fills them in:

- the SPICE indexer calls it after indexing a new repoint file, for rows that cover
  a pointing
- the backfill script (``scripts/coverage/backfill_nominal_coverage.py``) runs it
  over every row, after the columns are added or to repair rows later

:func:`coverage_columns` works out one file's coverage without failing, for code
that inserts rows, such as the database synchronizer.

See "File coverage" in docs/imap-architecture.md.
"""

import logging
import os
import time
from collections import Counter
from dataclasses import dataclass, field

from imap_data_access.dependencies import (
    CoverageError,
    PointingNotFoundError,
    nominal_coverage,
)
from sqlalchemy import case, select, update

from ..database import database as db
from ..database import models

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# The tables whose rows record nominal coverage.
FILE_TABLES = (models.ScienceFiles, models.QuicklookFiles, models.AncillaryFiles)

# Rows read and updated per transaction.
BATCH_SIZE = 500

# Outcomes counted for each row.
FILLED = "filled"
POINTING_NOT_FOUND = "pointing not found"
NO_COVERAGE = "no coverage applies"
ERROR = "error"


@dataclass
class FillResult:
    """What :func:`fill_missing_coverage` did.

    Attributes
    ----------
    counts : Counter
        Rows by table name and outcome, e.g. ``counts["science_files", "filled"]``.
    finished : bool
        False if it stopped at its deadline before looking at every row.
    """

    counts: Counter = field(default_factory=Counter)
    finished: bool = True

    def summary(self) -> dict[str, dict[str, int]]:
        """Return the counts as ``{table: {outcome: rows}}``."""
        tables: dict[str, dict[str, int]] = {}
        for (table, outcome), rows in sorted(self.counts.items()):
            tables.setdefault(table, {})[outcome] = rows
        return tables


def _work_out(file_path: str) -> tuple[dict | None, str, Exception | None]:
    """Return a file's coverage columns, or None, with the outcome and any error."""
    try:
        coverage = nominal_coverage(os.path.basename(file_path))
    except PointingNotFoundError as error:
        return None, POINTING_NOT_FOUND, error
    except CoverageError as error:
        return None, NO_COVERAGE, error
    except Exception as error:
        return None, ERROR, error
    columns = {
        "nominal_coverage_start": coverage.start,
        "nominal_coverage_end": coverage.end,
    }
    return columns, FILLED, None


def coverage_columns(file_path: str) -> dict:
    """Return the nominal coverage columns for a file's row, or NULLs.

    This never raises. A file whose coverage can't be worked out gets NULL
    coverage, which :func:`fill_missing_coverage` can fill in later.

    Parameters
    ----------
    file_path : str
        The file's S3 key, or just its name.

    Returns
    -------
    dict
        ``nominal_coverage_start`` and ``nominal_coverage_end``, each a datetime in
        UTC or None.
    """
    columns, outcome, error = _work_out(file_path)
    if columns is not None:
        return columns
    if outcome == ERROR:
        logger.error(f"Couldn't work out the coverage of {file_path}: {error!r}")
    else:
        logger.info(f"No coverage for {file_path} yet ({outcome}): {error}")
    return {"nominal_coverage_start": None, "nominal_coverage_end": None}


def fill_missing_coverage(
    *,
    pointing_files_only: bool = False,
    deadline: float | None = None,
    tables=FILE_TABLES,
    instrument: str | None = None,
    data_level: str | None = None,
    descriptor: str | None = None,
    dry_run: bool = False,
) -> FillResult:
    """Work out and store nominal coverage for rows that don't have it.

    A row needs coverage when ``nominal_coverage_start`` is NULL. An open-ended
    ancillary file has a start and a NULL end, and is left alone.

    Parameters
    ----------
    pointing_files_only : bool, optional
        Only look at rows with a repointing: the ones a new repoint file can fill.
    deadline : float, optional
        A ``time.monotonic()`` value. No new batch starts after it, and the result
        says the run didn't finish. Rows not reached are picked up by a later run.
    tables : sequence of models, optional
        The tables to fill, from :data:`FILE_TABLES`. Defaults to all of them.
    instrument, data_level, descriptor : str, optional
        Only look at rows with these values. Ancillary rows have no data level, so
        giving one leaves the ancillary table out.
    dry_run : bool, optional
        Work out every row's coverage, and count the outcomes, without storing
        anything. "filled" then means "would be filled".

    Returns
    -------
    FillResult
        Rows by table and outcome, and whether every row was looked at.
    """
    filters = {
        column: value
        for column, value in (
            ("instrument", instrument),
            ("data_level", data_level),
            ("descriptor", descriptor),
        )
        if value is not None
    }
    result = FillResult()
    for table in tables:
        if any(not hasattr(table, column) for column in filters):
            continue
        if not _fill_table(
            table, result, pointing_files_only, deadline, filters, dry_run
        ):
            result.finished = False
            break

    logger.info(
        f"Coverage fill ({'pointing files' if pointing_files_only else 'all rows'}"
        f"{f', only {filters}' if filters else ''}{', dry run' if dry_run else ''}, "
        f"{'finished' if result.finished else 'stopped at its deadline'}): "
        f"{result.summary()}"
    )
    return result


def _fill_table(
    table,
    result: FillResult,
    pointing_files_only: bool,
    deadline: float | None,
    filters: dict,
    dry_run: bool,
) -> bool:
    """Fill one table's rows, counting them in ``result``.

    Returns False if it stopped at the deadline before looking at every row.
    """
    name = table.__tablename__
    first_error = None
    last_path = None
    finished = True
    looked_at = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            finished = False
            break
        # Page through the rows by file_path, so rows that can't be filled (or
        # aren't stored, in a dry run) don't hold up the rest.
        query = select(table.file_path).where(table.nominal_coverage_start.is_(None))
        if pointing_files_only:
            query = query.where(table.repointing.is_not(None))
        for column, value in filters.items():
            query = query.where(getattr(table, column) == value)
        if last_path is not None:
            query = query.where(table.file_path > last_path)
        query = query.order_by(table.file_path).limit(BATCH_SIZE)
        with db.Session() as session:
            paths = session.scalars(query).all()
        if not paths:
            break
        last_path = paths[-1]

        # Work out the coverage outside any transaction: it can mean looking up a
        # pointing through the SDC API.
        updates = {}
        for path in paths:
            columns, outcome, error = _work_out(path)
            result.counts[name, outcome] += 1
            if columns is not None:
                updates[path] = columns
            elif outcome == ERROR and first_error is None:
                first_error = (path, error)
        if updates and not dry_run:
            _store(table, updates)
        looked_at += len(paths)
        logger.info(f"{name}: looked at {looked_at} rows so far")

    if first_error is not None:
        path, error = first_error
        logger.error(
            f"Couldn't work out the coverage of {result.counts[name, ERROR]} {name} "
            f"rows. The first was {path}: {error!r}",
            exc_info=error,
        )
    return finished


def _store(table, updates: dict[str, dict]) -> None:
    """Store a batch's coverage in one UPDATE statement.

    One statement per batch, rather than one per row, matters when the database is
    far away, as it is for the backfill script run from outside AWS. Each column is
    set with ``CASE file_path WHEN ... THEN ... ELSE <column> END``; the ELSE gives
    the expression the column's type, which Postgres needs when every value in a
    batch is NULL (open-ended ancillary files).
    """

    def column_value(column):
        return case(
            {path: columns[column] for path, columns in updates.items()},
            value=table.file_path,
            else_=getattr(table, column),
        )

    with db.Session() as session, session.begin():
        session.execute(
            update(table)
            .where(table.file_path.in_(list(updates)))
            .values(
                nominal_coverage_start=column_value("nominal_coverage_start"),
                nominal_coverage_end=column_value("nominal_coverage_end"),
            )
        )
