"""Tests for ancillary file functionality."""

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


class TestTriggerAncillaryFileUploads:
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


class TestTriggerAncillaryFileQuerying:
    """Verifies the logic for gathering ancillary file dependencies."""

    def test_get_ancillary_files_inputs(self, mock_db_session):
        """Tests the query logic for ancillary file dependencies."""
        job_handler = IMAPJobHandler(
            dependency_config._config[("mag", "l1b", "burst-mago")]
        )

        # Add a few ancillary files to the mock database.

        record1 = models.AncillaryFiles(
            file_path="imap/ancillary/mag/imap_mag_l1b-calibration_20250101_20250102_v001.csv",
            instrument="mag",
            descriptor="l1b-calibration",
            start_date=datetime.datetime(2025, 1, 1),
            end_date=datetime.datetime(2025, 1, 2),
            version=1,
            extension="zip",
            released=False,
            ingestion_date=datetime.datetime(2025, 1, 1),
        )
        record2 = models.AncillaryFiles(
            file_path="imap/ancillary/mag/imap_mag_l1b-calibration_20250102_20250103_v001.csv",
            instrument="mag",
            descriptor="l1b-calibration",
            start_date=datetime.datetime(2025, 1, 2),
            end_date=datetime.datetime(2025, 1, 3),
            version=1,
            extension="zip",
            released=False,
            ingestion_date=datetime.datetime(2025, 1, 2),
        )
        record3 = models.AncillaryFiles(
            file_path="imap/ancillary/mag/imap_mag_l1b-calibration_20250104_v001.csv",
            instrument="mag",
            descriptor="l1b-calibration",
            start_date=datetime.datetime(2025, 1, 4),
            end_date=None,
            version=1,
            extension="zip",
            released=False,
            ingestion_date=datetime.datetime(2025, 1, 2),
        )

        mock_db_session.add_all(
            [
                record1,
                record2,
                record3,
            ]
        )
        mock_db_session.commit()

        # Query for ancillary files that cover a specific time range.
        target_start = datetime.datetime(2025, 1, 1)
        target_end = datetime.datetime(2025, 1, 2)
        ancillary_files = job_handler.get_ancillary_files_inputs(
            mock_db_session,
            target_start,
            target_end,
        )

        # Verify that the correct ancillary files are returned.
        assert len(ancillary_files) == 1
        assert ancillary_files[0].filename_list[0] == record1.file_path.split("/")[-1]

        # Query for ancillary files where the query end date is on the same
        # day as the ancillary end date.
        target_start = datetime.datetime(2025, 1, 2)
        target_end = datetime.datetime(2025, 1, 3, 12)
        ancillary_files = job_handler.get_ancillary_files_inputs(
            mock_db_session,
            target_start,
            target_end,
        )

        # Verify that the correct ancillary files are returned.
        assert len(ancillary_files) == 1
        assert ancillary_files[0].filename_list[0] == record2.file_path.split("/")[-1]

        # Query for the ancillary file with no end date.
        target_start = datetime.datetime(2026, 1, 2)
        target_end = datetime.datetime(2026, 1, 3)
        ancillary_files = job_handler.get_ancillary_files_inputs(
            mock_db_session,
            target_start,
            target_end,
        )

        # Verify that the correct ancillary files are returned.
        assert len(ancillary_files) == 1
        assert ancillary_files[0].filename_list[0] == record3.file_path.split("/")[-1]
