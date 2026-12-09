"""Tests for ancillary file triggers."""

import datetime

import pytest
from dagster import DagsterInstance, build_sensor_context

from sds_data_manager.lambda_code.SDSCode.database import models
from sds_data_manager.orchestration.imap_dagster import dependency_config
from sds_data_manager.orchestration.imap_job import IMAPJobHandler


def _codice_job_handler():
    """Return a job handler with ancillary dependencies."""
    return IMAPJobHandler(dependency_config._config[("codice", "l2", "lo-sw-species")])


partition_keys = [
    "daily_2024-12-31T00:00:00_to_2025-01-01T00:00:00",
    "daily_2025-01-01T00:00:00_to_2025-01-02T00:00:00",
    "daily_2025-01-02T00:00:00_to_2025-01-03T00:00:00",
    "daily_2025-01-03T00:00:00_to_2025-01-04T00:00:00",
]


class TestTriggerFromNewNonScienceInputsWiring:
    """Verifies the generic sensor logic for new ancillary files."""

    @pytest.mark.parametrize(
        "start_date, end_date, expected_partitions",  # noqa: PT006
        [
            (
                datetime.datetime(2025, 1, 1),
                None,
                partition_keys[1:],
            ),
            (
                datetime.datetime(2025, 1, 1),
                datetime.datetime(2025, 1, 2),
                partition_keys[1:-1],
            ),
        ],
    )
    def test_ancillary_file_upload(
        self, mock_db_session, start_date, end_date, expected_partitions
    ):
        """Tests the trigger logic for ancillary file uploads with no end date."""
        instance = DagsterInstance.ephemeral()
        instance.add_dynamic_partitions(
            "daily_partitions",
            partition_keys,
        )
        context = build_sensor_context(instance=instance)

        job_handler = _codice_job_handler()
        dependency = next(
            d
            for d in job_handler.job_config.ancillary_inputs
            if d.descriptor == "l2-lo-efficiency"
        )

        # To simulate a new ancillary file, ensure that the last sensor curser
        # is older than the new files ingestion date.
        latest_curser = "2024-01-01T00:00:00"
        new_ingestion_date = start_date

        mock_db_session.add(
            models.AncillaryFiles(
                file_path="imap/ancillary/codice/imap_codice_l2-lo-efficiency_20250101_v001.csv",
                instrument="codice",
                descriptor="l2-lo-efficiency",
                start_date=start_date,
                end_date=end_date,
                version=1,
                extension="zip",
                released=False,
                ingestion_date=new_ingestion_date,
            )
        )
        mock_db_session.commit()

        cursors = {dependency.to_dagster_name(): latest_curser}

        partitions = job_handler.trigger_from_new_non_science_inputs(
            context,
            dependency,
            cursors,
            models.AncillaryFiles,
            models.AncillaryFiles.instrument,
            models.AncillaryFiles.descriptor,
        )
        # All partitions should be returned except the first one,
        # which is before the new file's start date.
        assert sorted(partitions) == expected_partitions
