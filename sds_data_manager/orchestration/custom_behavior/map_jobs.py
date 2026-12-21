"""Override behavior for l2 and l3 map processing."""

import datetime
import logging

from dagster import (
    RunRequest,
    SensorEvaluationContext,
    sensor,
)

from sds_data_manager.orchestration import (
    imap_job,
    spice,
)
from sds_data_manager.orchestration.job_handler_registry import JobBuilderRegistry
from sds_data_manager.orchestration.maps_utils import (
    _CADENCE_TYPES,
    get_map_partition_names,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


CADENCE_PATTERN = rf"{'|'.join([desc for desc in _CADENCE_TYPES])}"


class MapJob(imap_job.IMAPJobHandler):
    """Overriding parts of the processing pipeline for L2 and L3 maps."""

    def __init__(self, job, allowed_days: list[int], allowed_hours: list[int]):
        """Initialize the handler, overriding sensor and run parameters.

        The sensor will request a run for every combination of the allowed
        days and hours.

        allowed_days: list of integer weekday numbers when the job will run
            (Monday is day 0)
        allowed_hours: list of integer hours when the job will run
            (Midnight is hour 0)
        """
        super().__init__(job)

        self.allowed_days = allowed_days
        self.allowed_hours = allowed_hours
        # Poll every 30 minutes so we reliably catch the hour
        # window (see build_sensor), without missing it due to daemon tick
        # drift. The weekday/hour guard in build_sensor is what actually
        # restricts kickoffs to only the allowed days.
        self.sensor_run_frequency = 1800

    def get_spin_files_inputs(
        self, session, target_start: datetime.datetime, target_end: datetime.datetime
    ) -> list[str]:
        """Return the spin files for a map window, clipped while it is still open.

        A progressive (still open) map window ends in the future, and spin
        files are only delivered some days after the fact.
        While the window is open, require spin coverage only from the window
        start up to where the delivered spin ends (at most now). Any gap before
        that still skips the job. A closed window must be fully covered.
        """
        now = datetime.datetime.now(datetime.timezone.utc)
        if not self.job_config.spin_input.required or target_end <= now:
            return super().get_spin_files_inputs(session, target_start, target_end)

        clipped_end = now
        _, gaps = spice.get_upstream_dependency_inputs_spin(
            target_start, clipped_end, require_coverage=True
        )
        if gaps:
            # Gaps come back sorted, in seconds past J2000. Only a gap running
            # up to the clipped end is the not-yet-delivered tail.
            start_et = spice._seconds_since_j2000(target_start)
            end_et = spice._seconds_since_j2000(clipped_end)
            tail_start, tail_end = gaps[-1]
            # Stop 1 s short of the delivered spin: converting back to a
            # datetime rounds to the microsecond and can land just past it,
            # which the next query would report as a gap at the window edge.
            if tail_end >= end_et and tail_start - start_et > 1:
                clipped_end = target_start + datetime.timedelta(
                    seconds=tail_start - start_et - 1
                )
        logger.info(
            f"Open map window {target_start} to {target_end}: requiring spin "
            f"coverage only up to {clipped_end}"
        )
        return super().get_spin_files_inputs(session, target_start, clipped_end)

    def build_sensor(self):
        """Return a Dagster sensor monitoring for new cadence partitions.

        Note that this does not perform all dependency checks.
        That job is part of the @asset's job.
        This job simply alerts the asset if there is the *potential* to start.

        1) Only proceed if it's currently an allowed day and time, according
           to this class's instance variables.  The sensor itself
           polls more often than that (see sensor_run_frequency) purely so it
           doesn't miss the window.
        2) Check for any new partitions since last sensor tick.
        3) Yield a RunRequest for each new partition key.
        """
        sensor_name = f"{self.job_config.to_dagster_name()}_kickoff_sensor"

        @sensor(
            name=sensor_name,
            job=self.dagster_job,
            minimum_interval_seconds=self.sensor_run_frequency,
        )
        def _sensor(context: SensorEvaluationContext):
            now = datetime.datetime.now(datetime.timezone.utc)
            # Only kick off maps on prescribed days and hours. Monday == weekday 0.
            if (
                now.weekday() not in self.allowed_days
                or now.hour not in self.allowed_hours
            ):
                context.log.info("Not the right day or time to kick off a new run.")
                return

            cadence_str = self.job_config.partition

            # Find all map windows for this job's cadence.
            # Partitions come back oldest-first, so the last one is the open window.
            # This open window partition gets progressively re-processed every tick
            # with new available science data.
            partitions = get_map_partition_names(cadence_str, include_open=True)
            if not partitions:
                context.log.info(f"No active {cadence_str} map partition found.")
                return

            partition_name = partitions[-1]

            # add_cadence_map_partitions registers new partitions once a day, so
            # there can be a lag before Dagster knows about this window. Only
            # trigger runs for partitions that have actually been registered.
            existing_partitions = context.instance.get_dynamic_partitions(
                self.partitions_def.name
            )
            if partition_name not in existing_partitions:
                context.log.info(
                    f"Partition {partition_name} not yet registered, skipping."
                )
                return

            # Date-only (not time-of-day) suffix: if this sensor ticks more
            # than once during the Monday 6am UTC hour, every tick produces
            # the same run_key, so Dagster's run_key deduplication prevents
            # duplicate runs for the same week.
            job_suffix = now.strftime("%Y-%m-%d")
            run_key = "_".join(
                [
                    self.job_config.to_dagster_name(),
                    partition_name,
                    job_suffix,
                ]
            )
            context.log.info(
                f"Yielding a run request with ID: {run_key} "
                f"on partition {partition_name}."
            )
            # Kicks off the job by requesting a run in Dagster
            yield RunRequest(run_key=run_key, partition_key=partition_name)

            context.update_cursor(partition_name)

        return _sensor


@JobBuilderRegistry.register_descriptor_pattern("ultra", "l2", CADENCE_PATTERN)
@JobBuilderRegistry.register_descriptor_pattern("hi", "l2", CADENCE_PATTERN)
@JobBuilderRegistry.register_descriptor_pattern("lo", "l2", CADENCE_PATTERN)
class L2MapJob(MapJob):
    """Overriding parts of the processing pipeline for L2 maps."""

    def __init__(self, job):
        """Initialize the handler, setting the allowed days and hours."""
        super().__init__(
            job,
            allowed_days=[0],  # run on Monday only
            allowed_hours=[6],  # run at 6am UTC
        )


@JobBuilderRegistry.register_descriptor_pattern(
    "lo", "l3", "enasbs-h-hf-sp-ram-hae-6deg-6mo"
)
@JobBuilderRegistry.register_descriptor_pattern(
    "lo", "l3", r"l\d\d\d-enasbsMsk-h-hf-sp-ram-hae-6deg-6mo"
)
class L3MapJob(MapJob):
    """Overriding parts of the processing pipeline for L3 maps."""

    def __init__(self, job):
        """Initialize the handler, setting the allowed days and hours."""
        super().__init__(
            job,
            allowed_days=[0],  # run on Monday only
            allowed_hours=[9],
        )


@JobBuilderRegistry.register_descriptor_pattern(
    "lo", "l3", r"ilo-enasbsMsk-h-hf-sp-ram-hae-6deg-6mo"
)
class L3CombinedMapJob(MapJob):
    """Overriding parts of the processing pipeline for L3 combined maps."""

    def __init__(self, job):
        """Initialize the handler, setting the allowed days and hours."""
        super().__init__(
            job,
            allowed_days=[0],  # run on Monday only
            allowed_hours=[11],
        )
