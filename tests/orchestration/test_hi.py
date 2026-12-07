"""Test the Hi Goodtimes custom job handler.

Hi Goodtimes needs L1B DE data from the N nearest repoints, not just its own
repoint's DE file. These tests cover the neighbor-repoint gating logic in
sds_data_manager/orchestration/custom_behavior/hi.py, which should:
  - skip (not crash) when a neighboring repoint's DE job is still INPROGRESS
  - skip when it doesn't have enough future neighbors and the pointing at the
    edge of its nominal window (target+4) is not yet in PointingTable
  - proceed when it doesn't have enough future neighbors, but the target+4
    pointing is in PointingTable, so there is nothing more to wait for

They also cover the goodtimes kickoff sensor, which widens a new L1B DE at
repoint N to the registered goodtimes partitions within the DE input's
`Knp` date_range.
"""

import datetime
from unittest.mock import MagicMock, patch

import pytest
from dagster import (
    AssetKey,
    AssetMaterialization,
    DagsterRunStatus,
    build_asset_context,
    build_sensor_context,
    instance_for_test,
)
from dagster._core.test_utils import create_run_for_test

from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.orchestration import imap_job
from sds_data_manager.orchestration.custom_behavior.hi import HiGoodtimesJob
from sds_data_manager.orchestration.dagster_utilities import (
    parse_dates_from_partition_key,
)
from sds_data_manager.orchestration.imap_dagster import defs, job_handlers

TARGET_REPOINT = 3
TARGET_PARTITION = "repoint3_2026-01-03T00:00:00_to_2026-01-03T23:59:59"
FORTYFIVE_SENSOR_GOODTIMES_JOB = "hi_l1b_45sensorgoodtimes_processing_job"
NINETY_SENSOR_GOODTIMES_JOB = "hi_l1b_90sensorgoodtimes_processing_job"
SENSOR_JOBS = [
    ("45sensor", FORTYFIVE_SENSOR_GOODTIMES_JOB),
    ("90sensor", NINETY_SENSOR_GOODTIMES_JOB),
]


def _hi_goodtimes_job(dagster_job_name: str):
    """Look up the registered Hi Goodtimes job handler by Dagster job name."""
    job = next(
        (j for j in job_handlers if j.dagster_job_name == dagster_job_name),
        None,
    )
    assert job is not None, f"{dagster_job_name} was not found in job_handlers"
    return job


def _repoint_partition(repoint: int) -> str:
    return (
        f"repoint{repoint}_2026-01-{repoint:02d}T00:00:00_"
        f"to_2026-01-{repoint:02d}T23:59:59"
    )


def _materialize(instance, asset_name: str, repoint: int, filename: str):
    """Simulate a science file having been materialized for a given repoint."""
    instance.report_runless_asset_event(
        asset_event=AssetMaterialization(
            asset_key=AssetKey(asset_name),
            partition=_repoint_partition(repoint),
            metadata={
                "file_names": [filename],
                "input_type": "science",
                "version": "v001",
                "start_date": "",
            },
        )
    )


def _de_filename(repoint: int, sensor: str = "45sensor") -> str:
    return f"imap_hi_l1b_{sensor}-de_2026010{repoint}-repoint{repoint:05d}_v001.cdf"


def _renamed_de_filename(repoint: int, sensor: str = "45sensor") -> str:
    """Return the `_de_filename` name after HiGoodtimesJob's version renaming.

    HiGoodtimesJob applies the same legacy-version-renaming regex as
    IMAPJobHandler.get_science_files_inputs (see hi.py), which rewrites the
    legacy single-number `vXXX.cdf` suffix into the `vMMM.mmmm.cdf` form.
    """
    return (
        f"imap_hi_l1b_{sensor}-de_2026010{repoint}-repoint{repoint:05d}_v001.0001.cdf"
    )


def _materialize_own_pointing_deps(instance, repoint: int, sensor: str = "45sensor"):
    """Materialize the diagfee/DE/hk files the base class needs for its own repoint.

    HiGoodtimesJob.get_science_files_inputs() calls super() first, which requires
    all of self.job_config.science_inputs (diagfee, DE, hk) to be found for the
    target repoint before our neighbor-repoint logic ever runs.
    """
    _materialize(
        instance,
        f"hi_l1a_{sensor}diagfee",
        repoint,
        f"imap_hi_l1a_{sensor}-diagfee_2026010{repoint}-repoint{repoint:05d}_v001.cdf",
    )
    _materialize(instance, f"hi_l1b_{sensor}de", repoint, _de_filename(repoint, sensor))
    _materialize(
        instance,
        f"hi_l1b_{sensor}hk",
        repoint,
        f"imap_hi_l1b_{sensor}-hk_2026010{repoint}-repoint{repoint:05d}_v001.cdf",
    )


@pytest.mark.parametrize(
    "dagster_job_name", [FORTYFIVE_SENSOR_GOODTIMES_JOB, NINETY_SENSOR_GOODTIMES_JOB]
)
def test_hi_goodtimes_registered(dagster_job_name):
    """The registry keys must match the YAML descriptors exactly.

    Regression test for a typo ("45-sensorgoodtimes"/"90-sensorgoodtimes" instead
    of "45sensor-goodtimes"/"90sensor-goodtimes") that silently disabled this
    override. Without it, Goodtimes falls back to the generic IMAPJobHandler and
    runs with only its own repoint's DE file, never checking neighbors.
    """
    job = _hi_goodtimes_job(dagster_job_name)
    assert isinstance(job, HiGoodtimesJob)


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_waits_when_future_pointing_unknown(
    mock_db_session,
    pointing_table_entries,
    ephemeral_instance,
    sensor,
    dagster_job_name,
):
    """Skip when there aren't enough future neighbors and target+4 is unknown."""
    job = _hi_goodtimes_job(dagster_job_name)
    target_repoint = 7
    partition = _repoint_partition(target_repoint)

    _materialize_own_pointing_deps(ephemeral_instance, target_repoint, sensor)
    # Only past neighbors have DE so far, so none of the nearest repoints found
    # are future ones.
    for repoint in (5, 6):
        _materialize(
            ephemeral_instance,
            f"hi_l1b_{sensor}de",
            repoint,
            _de_filename(repoint, sensor),
        )

    context = build_asset_context(partition_key=partition, instance=ephemeral_instance)
    target_start, target_end = parse_dates_from_partition_key(partition)

    # Pointing 11 (target+4) is not in PointingTable (the `pointing_table_entries`
    # fixture only creates 1-10), so we don't yet know whether more data is
    # coming. We should wait for it, and only for it.
    with pytest.raises(
        imap_job.MissingDependenciesError, match="pointing 11 does not exist yet"
    ):
        job.get_science_files_inputs(context, target_start, target_end)


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_proceeds_when_no_more_data_expected(
    mock_db_session,
    pointing_table_entries,
    ephemeral_instance,
    sensor,
    dagster_job_name,
):
    """Proceed once target+4 is in PointingTable, even if target+5..+8 are not."""
    job = _hi_goodtimes_job(dagster_job_name)
    target_repoint = 6
    partition = _repoint_partition(target_repoint)

    _materialize_own_pointing_deps(ephemeral_instance, target_repoint, sensor)
    for repoint in (4, 5):
        _materialize(
            ephemeral_instance,
            f"hi_l1b_{sensor}de",
            repoint,
            _de_filename(repoint, sensor),
        )

    # Pointing 10 (target+4) has been downlinked (it exists in PointingTable)
    # with no corresponding Hi L1B DE product -- Hi simply has no more data to
    # add for it, so we shouldn't keep waiting. Pointings 11-14 (target+5 to
    # target+8) don't exist yet, and must not hold the job back.
    existing_pointings = {
        pointing_id
        for (pointing_id,) in mock_db_session.query(models.PointingTable.pointing_id)
    }
    assert target_repoint + 4 in existing_pointings
    assert existing_pointings.isdisjoint(range(target_repoint + 5, target_repoint + 9))

    context = build_asset_context(partition_key=partition, instance=ephemeral_instance)
    target_start, target_end = parse_dates_from_partition_key(partition)

    result = job.get_science_files_inputs(context, target_start, target_end)

    neighbor_files = {
        f
        for science_input in result
        for f in science_input.filename_list
        if f"{sensor}-de" in f
    }
    assert _renamed_de_filename(4, sensor) in neighbor_files
    assert _renamed_de_filename(5, sensor) in neighbor_files


def test_hi_goodtimes_waits_for_inprogress_neighbor(
    mock_db_session, ephemeral_instance
):
    """Skip (not crash) when a neighboring repoint's DE job is INPROGRESS.

    Regression test for a bug where the None-check for this case was misplaced
    (checking metadata_list, which is never None, instead of repoint_list),
    which crashed with a TypeError instead of raising MissingDependenciesError.
    """
    job = _hi_goodtimes_job(FORTYFIVE_SENSOR_GOODTIMES_JOB)

    _materialize_own_pointing_deps(ephemeral_instance, TARGET_REPOINT)
    _materialize(ephemeral_instance, "hi_l1b_45sensorde", 1, _de_filename(1))
    mock_db_session.add(
        models.ProcessingJob(
            status=models.Status.INPROGRESS,
            instrument="hi",
            data_level="l1b",
            descriptor="45sensor-de",
            start_date=datetime.datetime(2026, 1, 2),
            major_version=1,
            minor_version=1,
            repointing=2,
            dependency_hash="deadbeef",
            container_command="",
            container_image_digest="sha256:test",
        )
    )
    mock_db_session.commit()

    context = build_asset_context(
        partition_key=TARGET_PARTITION, instance=ephemeral_instance
    )
    target_start, target_end = parse_dates_from_partition_key(TARGET_PARTITION)

    with pytest.raises(imap_job.MissingDependenciesError, match="in progress"):
        job.get_science_files_inputs(context, target_start, target_end)


def _run_goodtimes_sensor(instance, sensor: str) -> list[str]:
    """Run one tick of a goodtimes kickoff sensor and return requested partitions."""
    kickoff_sensor = defs.get_sensor_def(f"hi_l1b_{sensor}goodtimes_kickoff_sensor")
    mock_session = MagicMock()
    mock_session.query.return_value.filter.return_value.all.return_value = []
    with patch("sds_data_manager.orchestration.imap_job.db.Session") as session_factory:
        session_factory.return_value.__enter__.return_value = mock_session
        session_factory.return_value.__exit__.return_value = False
        requests = list(kickoff_sensor(build_sensor_context(instance=instance)))
    return sorted(request.partition_key for request in requests)


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_sensor_requests_registered_neighbor_window(
    sensor, dagster_job_name
):
    """A new DE at repoint N requests goodtimes for registered repoints N-8..N+8.

    Repoint 7 already has a successful goodtimes run, as a repoint that skipped
    while waiting for later DE does; it must still be requested.
    """
    with instance_for_test() as instance:
        instance.add_dynamic_partitions(
            "repoint_partitions", [_repoint_partition(n) for n in range(1, 20)]
        )
        create_run_for_test(
            instance,
            job_name=dagster_job_name,
            status=DagsterRunStatus.SUCCESS,
            tags={"dagster/partition": _repoint_partition(7)},
        )
        _materialize(instance, f"hi_l1b_{sensor}de", 10, _de_filename(10, sensor))

        requested = _run_goodtimes_sensor(instance, sensor)

    assert requested == sorted(_repoint_partition(n) for n in range(2, 19))


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_sensor_requests_overlapping_windows_once(
    sensor, dagster_job_name
):
    """Two new DE in one tick request each repoint in their windows once."""
    with instance_for_test() as instance:
        instance.add_dynamic_partitions(
            "repoint_partitions", [_repoint_partition(n) for n in range(1, 21)]
        )
        _materialize(instance, f"hi_l1b_{sensor}de", 10, _de_filename(10, sensor))
        _materialize(instance, f"hi_l1b_{sensor}de", 11, _de_filename(11, sensor))

        requested = _run_goodtimes_sensor(instance, sensor)

    assert requested == sorted(_repoint_partition(n) for n in range(2, 20))


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_sensor_skips_unregistered_neighbors(sensor, dagster_job_name):
    """Repoints in the window with no goodtimes partition are not requested."""
    with instance_for_test() as instance:
        instance.add_dynamic_partitions(
            "repoint_partitions", [_repoint_partition(n) for n in (6, 10, 12, 30)]
        )
        _materialize(instance, f"hi_l1b_{sensor}de", 10, _de_filename(10, sensor))

        requested = _run_goodtimes_sensor(instance, sensor)

    assert requested == sorted(_repoint_partition(n) for n in (6, 10, 12))


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_sensor_window_from_date_range(
    monkeypatch, sensor, dagster_job_name
):
    """A date_range of 12np widens the window to N-12..N+12."""
    de_input = next(
        dependency
        for dependency in _hi_goodtimes_job(dagster_job_name).job_config.inputs
        if dependency.descriptor == f"{sensor}-de"
    )
    monkeypatch.setattr(de_input, "dependency_query_time_range", ["12np"])
    with instance_for_test() as instance:
        instance.add_dynamic_partitions(
            "repoint_partitions", [_repoint_partition(n) for n in range(1, 28)]
        )
        _materialize(instance, f"hi_l1b_{sensor}de", 14, _de_filename(14, sensor))

        requested = _run_goodtimes_sensor(instance, sensor)

    assert requested == sorted(_repoint_partition(n) for n in range(2, 27))


@pytest.mark.parametrize(("sensor", "dagster_job_name"), SENSOR_JOBS)
def test_hi_goodtimes_sensor_input_without_date_range(sensor, dagster_job_name):
    """An input without a date_range requests only its own repoint."""
    with instance_for_test() as instance:
        instance.add_dynamic_partitions(
            "repoint_partitions", [_repoint_partition(n) for n in range(1, 20)]
        )
        _materialize(
            instance,
            f"hi_l1b_{sensor}hk",
            10,
            f"imap_hi_l1b_{sensor}-hk_20260110-repoint00010_v001.cdf",
        )

        requested = _run_goodtimes_sensor(instance, sensor)

    assert requested == [_repoint_partition(10)]


@pytest.mark.parametrize(
    ("partition_key", "expected"),
    [
        (_repoint_partition(12), 12),
        ("2026-01-12T00:00:00_to_2026-01-12T23:59:59", None),
        ("repointab_2026-01-12T00:00:00_to_2026-01-12T23:59:59", None),
    ],
)
def test_repoint_number(partition_key, expected):
    """Keys without a repoint number parse to None, so the sensor skips them."""
    from sds_data_manager.orchestration.custom_behavior.hi import (
        _repoint_number,
    )

    assert _repoint_number(partition_key) == expected
