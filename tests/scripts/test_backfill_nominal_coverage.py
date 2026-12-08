"""Tests for the script that backfills nominal coverage and reports on it."""

import csv
import logging
from datetime import datetime, timezone

import pytest

from scripts.coverage import backfill_nominal_coverage as backfill
from sds_data_manager.lambda_code.SDSCode.database import models
from tests.conftest import in_memory_session

UTC = timezone.utc

# Daily science files: their coverage needs no pointing lookup.
DAILY = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240101_v001.cdf"
DAILY_2 = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240102_v001.cdf"
# Rows already filled, one with a span that doesn't end after it starts, and one
# whose coverage starts on another day than its file name says.
BAD_SPAN = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240103_v001.cdf"
OTHER_DAY = "imap/swe/l1b/2024/01/imap_swe_l1b_sci_20240104_v001.cdf"
# An ancillary file for a pointing that isn't in the repoint files.
POINTING = "imap/ancillary/swe/imap_swe_l1b-cal_20240101-repoint00003_v001.cdf"


def _science(path, start_date, **columns):
    return models.ScienceFiles(
        file_path=path,
        instrument="swe",
        data_level="l1b",
        descriptor="sci",
        start_date=start_date,
        extension="cdf",
        **columns,
    )


@pytest.fixture
def session(repoint_lookup):
    """Set up rows to fill, and rows already filled, some of them wrongly."""
    with in_memory_session() as session:
        session.add_all(
            [
                _science(DAILY, datetime(2024, 1, 1)),
                _science(DAILY_2, datetime(2024, 1, 2)),
                _science(
                    BAD_SPAN,
                    datetime(2024, 1, 3),
                    nominal_coverage_start=datetime(2024, 1, 3, tzinfo=UTC),
                    nominal_coverage_end=datetime(2024, 1, 3, tzinfo=UTC),
                ),
                _science(
                    OTHER_DAY,
                    datetime(2024, 1, 4),
                    nominal_coverage_start=datetime(2024, 1, 3, 23, tzinfo=UTC),
                    nominal_coverage_end=datetime(2024, 1, 5, tzinfo=UTC),
                ),
                models.AncillaryFiles(
                    file_path=POINTING,
                    instrument="swe",
                    descriptor="l1b-cal",
                    start_date=datetime(2024, 1, 1),
                    repointing=3,
                    version="v001",
                    extension="cdf",
                ),
            ]
        )
        session.commit()
        yield session


def _start(session, table, path):
    start = session.get(table, path).nominal_coverage_start
    return start if start is None else start.replace(tzinfo=UTC)


def _report_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == backfill.__name__]


def test_backfill_fills_and_reports(session, caplog, tmp_path):
    """Rows are filled, then every product is reported, with a CSV copy."""
    report_csv = tmp_path / "report.csv"
    with caplog.at_level(logging.INFO):
        status = backfill.main(["--csv", str(report_csv)])

    # BAD_SPAN fails the run; the pointing file is left for the SPICE indexer.
    assert status == 1
    assert _start(session, models.ScienceFiles, DAILY) == datetime(
        2024, 1, 1, tzinfo=UTC
    )
    assert _start(session, models.ScienceFiles, DAILY_2) == datetime(
        2024, 1, 2, tzinfo=UTC
    )
    assert _start(session, models.AncillaryFiles, POINTING) is None

    lines = _report_lines(caplog)
    assert any(
        "science_files: 4 rows; no coverage: 0, bad span: 1, other day: 1" in line
        for line in lines
    )
    assert any(
        "ancillary_files: 1 rows; no coverage: 1, bad span: 0, other day: 0" in line
        for line in lines
    )
    assert any(f"bad span: {BAD_SPAN}" in line for line in lines)
    assert any(f"other day: {OTHER_DAY}" in line for line in lines)
    assert any(f"no coverage: {POINTING}" in line for line in lines)

    with report_csv.open() as file:
        products = list(csv.DictReader(file))
    assert products == [
        {
            "table": "ancillary_files",
            "instrument": "swe",
            "data_level": "",
            "descriptor": "l1b-cal",
            "rows": "1",
            "no coverage": "1",
            "bad span": "0",
            "other day": "0",
        },
        {
            "table": "science_files",
            "instrument": "swe",
            "data_level": "l1b",
            "descriptor": "sci",
            "rows": "4",
            "no coverage": "0",
            "bad span": "1",
            "other day": "1",
        },
    ]


def test_dry_run_stores_nothing_and_skips_the_report(session, caplog):
    """A dry run counts outcomes only."""
    with caplog.at_level(logging.INFO):
        status = backfill.main(["--dry-run"])

    assert status == 0
    assert _start(session, models.ScienceFiles, DAILY) is None
    lines = _report_lines(caplog)
    assert any("Dry run, nothing stored" in line for line in lines)
    assert not any("rows; no coverage" in line for line in lines)


def test_report_only_fills_nothing(session):
    """--report-only reports on the rows as they are."""
    status = backfill.main(["--report-only"])

    assert status == 1  # BAD_SPAN
    assert _start(session, models.ScienceFiles, DAILY) is None


def test_one_product_at_a_time(session):
    """Narrowing the run leaves other products alone, in the fill and the report."""
    status = backfill.main(["--table", "ancillary", "--descriptor", "l1b-cal"])

    # The science rows, including BAD_SPAN, are out of scope.
    assert status == 0
    assert _start(session, models.ScienceFiles, DAILY) is None


def test_a_data_level_leaves_out_ancillary_files(session, tmp_path):
    """Ancillary files have no data level, so they drop out of the report too."""
    report_csv = tmp_path / "report.csv"
    backfill.main(["--data-level", "l1b", "--csv", str(report_csv)])

    with report_csv.open() as file:
        tables = {row["table"] for row in csv.DictReader(file)}
    assert tables == {"science_files"}


def test_an_error_fails_the_run(session, monkeypatch):
    """A row whose coverage fails with an error makes the script exit with 1."""

    def broken(filename):
        raise RuntimeError("the SDC API is down")

    monkeypatch.setattr(
        "sds_data_manager.lambda_code.SDSCode.pipeline_lambdas.coverage_fill."
        "nominal_coverage",
        broken,
    )
    assert backfill.main(["--table", "ancillary"]) == 1
