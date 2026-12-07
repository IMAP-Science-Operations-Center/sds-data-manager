"""Tests for the dependency node helpers in dagster_utilities.py."""

from unittest.mock import Mock

from dagster import AssetExecutionContext, AssetKey
from imap_data_access.dependencies import DependencyNode, ProcessingJobNode

from sds_data_manager.orchestration.dagster_utilities import (
    get_all_files_by_repoint_numbers,
    get_materialized_partitions,
    to_dagster_asset,
    to_dagster_name,
)


def test_to_dagster_name_removes_dashes():
    """Asset names join source, data type and descriptor, without dashes."""
    node = DependencyNode("hi", "l1b", "45sensor-goodtimes")
    assert to_dagster_name(node) == "hi_l1b_45sensorgoodtimes"
    assert to_dagster_asset(node) == AssetKey("hi_l1b_45sensorgoodtimes")


def test_to_dagster_name_for_a_job_node():
    """Job nodes are named the same way as dependency nodes."""
    job = ProcessingJobNode(
        source="swe",
        data_type="l1a",
        descriptor="all",
        inputs=[],
        outputs=[],
        partition="daily",
    )
    assert to_dagster_name(job) == "swe_l1a_all"
    assert to_dagster_asset(job) == AssetKey("swe_l1a_all")


def test_get_materialized_partitions_ignores_missing_dynamic_partitions():
    """Materialized partitions that were deleted from a dynamic partition set drop."""
    node = DependencyNode(source="lo", data_type="l1b", descriptor="goodtimes")

    context = Mock(AssetExecutionContext)
    context.instance.get_materialized_partitions.return_value = {
        "stale_partition_key",
        "fresh_partition_key",
    }
    context.instance.get_dynamic_partitions.return_value = [
        "fresh_partition_key",
        "unmaterialized_partition_key",
    ]

    materialized_partitions = get_materialized_partitions(node, context)

    assert materialized_partitions == {"fresh_partition_key"}
    context.instance.get_dynamic_partitions.assert_called_once_with(
        "repoint_partitions"
    )


def test_get_materialized_partitions_works_for_asset_without_materializations():
    """An asset with no materializations returns an empty set."""
    node = DependencyNode(source="lo", data_type="l1b", descriptor="goodtimes")

    context = Mock(AssetExecutionContext)
    context.instance.get_materialized_partitions.return_value = set()
    assert get_materialized_partitions(node, context) == set()
    context.instance.get_dynamic_partitions.assert_not_called()


def test_get_all_files_by_repoint_numbers_ignores_stale_partitions():
    """A wiped repoint partition contributes no files."""
    node = DependencyNode(source="lo", data_type="l1b", descriptor="goodtimes")

    context = Mock(AssetExecutionContext)
    context.instance.get_materialized_partitions.return_value = {
        "repoint00100",
        "repoint00101",
    }
    # repoint00100 was wiped, so only repoint00101 is still a dynamic partition
    context.instance.get_dynamic_partitions.return_value = ["repoint00101"]
    mat_event = Mock()
    mat_event.asset_materialization.metadata = {"file_names": "fresh_file.cdf"}
    context.instance.get_event_records.return_value = [mat_event]

    metadata = get_all_files_by_repoint_numbers(node, context, [100, 101])

    assert metadata == [{"file_names": "fresh_file.cdf"}]
    context.instance.get_event_records.assert_called_once()
    event_filter = context.instance.get_event_records.call_args.kwargs[
        "event_records_filter"
    ]
    assert event_filter.asset_partitions == ["repoint00101"]
