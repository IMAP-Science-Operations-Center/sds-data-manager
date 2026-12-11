"""Tests for classes in types.py."""

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from dagster import (
    AssetExecutionContext,
)

from sds_data_manager.orchestration.maps_utils import (
    _CADENCE_TYPES,
    FIRST_MAP_START_DATE,
)
from sds_data_manager.orchestration.types import DependencyNode, MapWindow

#### Test for BaseENAMapPartition class #####


@pytest.mark.parametrize("cadence_str", ["3mo", "6mo", "1yr"])
def test_get_current_windows(cadence_str):
    """Test that the get_current_windows method returns the correct window."""
    cadence_type = _CADENCE_TYPES.get(cadence_str)
    current_time = datetime(2026, 1, 10, tzinfo=timezone.utc)
    window = cadence_type(current_time).get_current_window()
    assert isinstance(window, MapWindow)
    assert window.cadence == cadence_str
    # The current_time is between a year rollover
    # Ensure that the start year is 2025 and the end year is 2026
    assert window.start.year == 2025
    assert window.end.year == 2026
    assert window.start < current_time <= window.end


@pytest.mark.parametrize("cadence_str", ["3mo", "6mo", "1yr"])
def test_get_windows_since(cadence_str):
    """Test that the get_windows_since method returns the correct windows."""
    cadence_type = _CADENCE_TYPES.get(cadence_str)
    current_time = datetime(2026, 1, 10, tzinfo=timezone.utc)
    # get all the windows since the first map through the current time
    windows = cadence_type(current_time).get_windows_since(FIRST_MAP_START_DATE)
    # The first window should always start on dec 25th 2024
    assert windows[0].start == datetime(2024, 12, 25, tzinfo=timezone.utc)

    # The last window should be through the next year
    assert windows[-1].end.year == 2027

    for window in windows:
        assert window.cadence == cadence_str
        # The start and end should always fall on the 25th of whatever month
        assert window.start.day == 25
        assert window.end.day == 25


def test_get_materialized_partitions_ignores_missing_dynamic_partitions():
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

    materialized_partitions = node.get_materialized_partitions(context)

    assert materialized_partitions == {"fresh_partition_key"}
    context.instance.get_dynamic_partitions.assert_called_once_with(
        "repoint_partitions"
    )


def test_get_materialized_partitions_works_for_asset_without_materializations():
    node = DependencyNode(source="lo", data_type="l1b", descriptor="goodtimes")

    context = Mock(AssetExecutionContext)
    context.instance.get_materialized_partitions.return_value = set()
    assert node.get_materialized_partitions(context) == set()
    context.instance.get_dynamic_partitions.assert_not_called()


def test_get_all_files_by_repoint_numbers_ignores_stale_partitions():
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

    metadata = node.get_all_files_by_repoint_numbers(context, [100, 101])

    assert metadata == [{"file_names": "fresh_file.cdf"}]
    context.instance.get_event_records.assert_called_once()
    event_filter = context.instance.get_event_records.call_args.kwargs[
        "event_records_filter"
    ]
    assert event_filter.asset_partitions == ["repoint00101"]
