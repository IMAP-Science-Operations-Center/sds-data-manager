"""Tests for filling in nominal coverage that the indexers couldn't work out."""

import time
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from imap_data_access import Repoint
from imap_data_access.dependencies import CoverageError, nominal_coverage

from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.lambda_code.SDSCode.pipeline_lambdas import (
    coverage_fill,
    spice_indexer,
)

UTC = timezone.utc
INGESTED = datetime(2024, 1, 10, tzinfo=UTC)

# A daily science file: its coverage needs no pointing lookup.
DAILY = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240101_v001.cdf"
# Ancillary files for pointings 2 (known) and 3 (not in the repoint files yet).
POINTING_2 = "imap/ancillary/swe/imap_swe_l1b-cal_20240101-repoint00002_v001.cdf"
POINTING_3 = "imap/ancillary/swe/imap_swe_l1b-cal_20240102-repoint00003_v001.cdf"
# An open-ended ancillary file: a start and no end is complete coverage.
OPEN_ENDED = "imap/ancillary/swe/imap_swe_l1b-cal_20240101_v001.cdf"
# Quicklooks whose coverage fails in the two other ways (see _nominal_coverage).
NO_COVERAGE = "imap/swe/l1b/2024/01/imap_swe_l1b_sci-plot_20240101_v001.png"
BROKEN = "imap/swe/l1b/2024/01/imap_swe_l1b_sci-plot_20240102_v001.png"

POINTING_2_START = datetime(2024, 1, 1, 1, 0, 12, 500000, tzinfo=UTC)
POINTING_2_END = datetime(2024, 1, 2, 0, 30, tzinfo=UTC)


def _utc(value):
    """Return a stored timestamp in UTC; SQLite drops the timezone."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _nominal_coverage(filename):
    """Real coverage, except for the two quicklooks set up to fail."""
    if filename == NO_COVERAGE.rsplit("/", maxsplit=1)[-1]:
        raise CoverageError("no job makes this product")
    if filename == BROKEN.rsplit("/", maxsplit=1)[-1]:
        raise RuntimeError("the SDC API is down")
    return nominal_coverage(filename)


def _science(path, **columns):
    return models.ScienceFiles(
        file_path=path,
        instrument="swe",
        data_level="l1b",
        descriptor="sci",
        start_date=datetime(2024, 1, 1),
        extension="cdf",
        ingestion_date=INGESTED,
        **columns,
    )


def _ancillary(path, repointing=None, **columns):
    return models.AncillaryFiles(
        file_path=path,
        instrument="swe",
        descriptor="l1b-cal",
        start_date=datetime(2024, 1, 1),
        repointing=repointing,
        version="v001",
        extension="cdf",
        ingestion_date=INGESTED,
        **columns,
    )


def _quicklook(path):
    return models.QuicklookFiles(
        file_path=path,
        instrument="swe",
        data_level="l1b",
        descriptor="sci-plot",
        start_date=datetime(2024, 1, 1),
        extension="png",
        ingestion_date=INGESTED,
    )


@pytest.fixture
def rows(session, repoint_lookup):
    """Rows of every kind, and pointing 2 in the repoint files."""
    already = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240105_v001.cdf"
    session.add_all(
        [
            _science(DAILY),
            _science(
                already,
                nominal_coverage_start=datetime(2000, 1, 1, tzinfo=UTC),
                nominal_coverage_end=datetime(2000, 1, 2, tzinfo=UTC),
            ),
            _ancillary(POINTING_2, repointing=2),
            _ancillary(POINTING_3, repointing=3),
            _ancillary(
                OPEN_ENDED, nominal_coverage_start=datetime(2024, 1, 1, tzinfo=UTC)
            ),
            _quicklook(NO_COVERAGE),
            _quicklook(BROKEN),
        ]
    )
    session.commit()

    def lookup(repoint_id):
        if repoint_id != 2:
            return None
        return Repoint(
            repoint_id=2,
            repoint_start=datetime(2024, 1, 1, tzinfo=UTC),
            repoint_end=POINTING_2_START,
            pointing_start=POINTING_2_START,
            pointing_end=POINTING_2_END,
        )

    repoint_lookup.side_effect = lookup
    with patch.object(coverage_fill, "nominal_coverage", side_effect=_nominal_coverage):
        yield session


def _coverage(session, table, path):
    row = session.get(table, path)
    return _utc(row.nominal_coverage_start), _utc(row.nominal_coverage_end)


def test_fill_everything(rows):
    """Every fillable row is filled, and the rest are counted by reason."""
    result = coverage_fill.fill_missing_coverage()

    assert result.finished
    assert result.summary() == {
        "science_files": {"filled": 1},
        "quicklook_files": {"error": 1, "no coverage applies": 1},
        "ancillary_files": {"filled": 1, "pointing not found": 1},
    }
    assert _coverage(rows, models.ScienceFiles, DAILY) == (
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 2, tzinfo=UTC),
    )
    assert _coverage(rows, models.AncillaryFiles, POINTING_2) == (
        POINTING_2_START,
        POINTING_2_END,
    )
    assert _coverage(rows, models.AncillaryFiles, POINTING_3) == (None, None)
    assert _coverage(rows, models.QuicklookFiles, BROKEN) == (None, None)


def test_rows_with_coverage_are_left_alone(rows):
    """Filled rows, and open-ended ancillary files, aren't looked at again."""
    coverage_fill.fill_missing_coverage()

    already = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240105_v001.cdf"
    assert _coverage(rows, models.ScienceFiles, already) == (
        datetime(2000, 1, 1, tzinfo=UTC),
        datetime(2000, 1, 2, tzinfo=UTC),
    )
    assert _coverage(rows, models.AncillaryFiles, OPEN_ENDED) == (
        datetime(2024, 1, 1, tzinfo=UTC),
        None,
    )


def test_fill_pointing_files_only(rows):
    """After a new repoint file, only rows with a repointing are looked at."""
    result = coverage_fill.fill_missing_coverage(pointing_files_only=True)

    assert result.summary() == {
        "ancillary_files": {"filled": 1, "pointing not found": 1},
    }
    assert _coverage(rows, models.ScienceFiles, DAILY) == (None, None)
    assert _coverage(rows, models.AncillaryFiles, POINTING_2) == (
        POINTING_2_START,
        POINTING_2_END,
    )


def test_fill_stops_at_its_deadline(rows):
    """A run past its deadline stops, says so, and leaves rows for the next run."""
    result = coverage_fill.fill_missing_coverage(deadline=time.monotonic() - 1)

    assert not result.finished
    assert result.summary() == {}
    assert _coverage(rows, models.ScienceFiles, DAILY) == (None, None)


def test_dry_run_stores_nothing(rows):
    """A dry run counts what it would fill, and leaves every row as it was."""
    result = coverage_fill.fill_missing_coverage(dry_run=True)

    assert result.summary()["science_files"] == {"filled": 1}
    assert result.summary()["ancillary_files"] == {
        "filled": 1,
        "pointing not found": 1,
    }
    assert _coverage(rows, models.ScienceFiles, DAILY) == (None, None)
    assert _coverage(rows, models.AncillaryFiles, POINTING_2) == (None, None)


def test_fill_one_product(rows):
    """Tables and column values narrow the fill to one product."""
    result = coverage_fill.fill_missing_coverage(
        tables=[models.ScienceFiles, models.AncillaryFiles],
        instrument="swe",
        descriptor="l1b-cal",
    )

    assert result.summary() == {
        "ancillary_files": {"filled": 1, "pointing not found": 1},
    }
    assert _coverage(rows, models.ScienceFiles, DAILY) == (None, None)


def test_a_data_level_leaves_out_ancillary_files(rows):
    """Ancillary rows have no data level, so giving one skips their table."""
    result = coverage_fill.fill_missing_coverage(data_level="l1b")

    assert set(result.summary()) == {"science_files", "quicklook_files"}
    assert _coverage(rows, models.AncillaryFiles, POINTING_2) == (None, None)


def test_open_ended_files_get_a_null_end(rows):
    """A batch can store a start with a NULL end, for an open-ended file."""
    unfilled = "imap/ancillary/swe/imap_swe_l1b-cal_20240201_v001.cdf"
    rows.add(_ancillary(unfilled))
    rows.commit()

    coverage_fill.fill_missing_coverage(tables=[models.AncillaryFiles])

    assert _coverage(rows, models.AncillaryFiles, unfilled) == (
        datetime(2024, 2, 1, tzinfo=UTC),
        None,
    )
    assert _coverage(rows, models.AncillaryFiles, POINTING_2) == (
        POINTING_2_START,
        POINTING_2_END,
    )


def test_fill_pages_through_batches(rows):
    """Small batches still reach every row, including after unfillable ones."""
    with patch.object(coverage_fill, "BATCH_SIZE", 1):
        result = coverage_fill.fill_missing_coverage()

    assert result.summary()["ancillary_files"] == {
        "filled": 1,
        "pointing not found": 1,
    }
    assert _coverage(rows, models.ScienceFiles, DAILY) == (
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 2, tzinfo=UTC),
    )


def test_errors_are_logged_once_per_table(rows, caplog):
    """An unexpected error is logged once, with a count, not once per row."""
    coverage_fill.fill_missing_coverage()

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "1 quicklook_files rows" in errors[0].getMessage()
    assert BROKEN in errors[0].getMessage()


def test_coverage_columns_never_fails(rows):
    """Code that inserts rows gets coverage, or NULLs, and never an exception."""
    assert coverage_fill.coverage_columns(DAILY) == {
        "nominal_coverage_start": datetime(2024, 1, 1, tzinfo=UTC),
        "nominal_coverage_end": datetime(2024, 1, 2, tzinfo=UTC),
    }
    for path in (POINTING_3, NO_COVERAGE, BROKEN):
        assert coverage_fill.coverage_columns(path) == {
            "nominal_coverage_start": None,
            "nominal_coverage_end": None,
        }


def test_spice_indexer_fills_rows_waiting_on_pointings():
    """After a repoint file, the SPICE indexer fills only rows with a repointing."""
    with patch.object(spice_indexer, "fill_missing_coverage") as fill:
        spice_indexer.fill_coverage_waiting_on_pointings(context=None)

    fill.assert_called_once()
    assert fill.call_args.kwargs["pointing_files_only"] is True


def test_spice_indexer_ignores_fill_failures():
    """Filling coverage never makes indexing a repoint file fail."""
    with patch.object(
        spice_indexer, "fill_missing_coverage", side_effect=RuntimeError("down")
    ):
        spice_indexer.fill_coverage_waiting_on_pointings(context=None)
