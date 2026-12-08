# IMAP Science Data System Architecture

This repository manages the AWS cloud infrastructure (CDK, Lambdas, Batch, API Gateway) and Dagster orchestration for a science data system for NASA's IMAP mission.

## Infrastructure (CDK)

`app.py` reads `account_name` from the `cdk.json` context (`dev` is the default, plus `prod` and `backup`) and delegates to `sds_data_manager/utils/stackbuilder.py`, which composes every stack:

- **`NetworkingStack`** — VPC and shared networking.
- **`HostedZoneCertificateStack`** — Route 53 hosted zone and ACM certificates.
- **`WebsiteStack`** — the static mission website (deployed to `us-east-1`).
- **`SDCStack`** — the bulk of the system: buckets, database, API gateway, indexer, and batch/processing.
- **`IalirtStack`** — real-time telemetry (I-ALiRT), largely independent of the rest.
- **`IalirtSsrStack`** — I-ALiRT SSR processing.
- **`DagsterStack`** — the Dagster ECS Fargate deployment.
- **`BackupStack`** — cross-account backups.

CDK constructs are defined under `sds_data_manager/constructs/`.

`poetry run cdk synth` is the main "does the infrastructure still build" check, and CI runs it. Never suggest `cdk deploy` — deploys happen through GitHub Actions.

**Relevant Files/Directories:**
- `app.py`, `cdk.json`
- `sds_data_manager/utils/stackbuilder.py`
- `sds_data_manager/constructs/`

## Data Types

- **L0 Raw Telemetry**: Arrives broken up by instrument (e.g., `{instrument}_l0_raw`), separated by day (midnight to midnight UTC) or by repoint number.
- **Science Files**: Generated via AWS Batch jobs based on L0 and other files. Identified by instrument, processing level, and a descriptor (e.g., "glows_l1a_hist"). Divided by day, repoint number, or longer intervals (10 day, 30 day, 3/6 month, 1 year). Includes start date, major and minor version numbers.
- **Ancillary Files**: Any format, uploaded by instrument teams, needed for processing.
- **SPICE Files**: Contain geometry info (location, attitude, spacecraft clock, leapseconds). Used primarily for min/max dates and time conversions. Delivered directly by the Mission Operations Center. What each type is, and how often it arrives, is in [spice-files.md](spice-files.md).
- **Spin Files**: Information about the spacecraft's rotation rate and rotation number.
- **Small Forces Files (SFF)**: A continuous history of thruster activity, attitude and delta-V, delivered by the MOC.
  Their SPICE type is `thruster`.
- **Repoint Files**: Define repointing maneuvers adjusting the spacecraft axis. Data taken during the maneuver itself is typically discarded.
- **L1 Constellation Files (`l1const`)**: Not an IMAP instrument. `l1const` is a pseudo-instrument for files containing data from multiple spacecraft at the Sun-Earth L1 point, which the SDC was asked to host so they can be queried and downloaded through the normal data-access APIs. The SDC does not process these files — there are no Dagster jobs or dependency YAML for `l1const` — it only indexes, stores, and serves them.

### SPICE dependency resolution

SPICE dependencies are resolved by the metakernel builder (`metakernel_builder` in `spice_utilities.py`, served by the
`/metakernel` API). For each requested category it fills the query window with the highest-priority files, and reports
any time left uncovered as a gap. `require_coverage=true` fails with the gaps when any requested category has one.
Categories that weren't requested aren't checked.

Only the latest version of each file name is considered. Among files with different names, the latest ingested file has
the highest priority. Versions can't rank those files, since they restart with each new file name: a growing attitude
kernel's newest file is often `_001` while older ones are `_002`. Ingestion time comes from S3 in whole seconds, so a
batch delivery can tie. Ties go to the file whose coverage starts later, then ends later; for ephemeris, the later start
is the newer orbit determination (`SPICE_FILE_PRIORITY` in `spice_utilities.py`).

Coverage dates and orbit determination (OD) numbers can't replace ingestion time. Nominal ephemeris end dates don't
increase with each delivery, OD numbers were dropped from nominal and reconstructed file names early in the mission,
and a reprocessed attitude kernel can end before the file it replaces. Because ingestion time is the S3 upload time,
re-copying files into S3 (e.g. when recovering the SDC) would scramble the order; restore the database instead.

Within a category, subtypes are loaded in the order they're listed, and an earlier subtype always wins. Spacecraft
ephemeris goes reconstructed, then predicted, then nominal.

Spin (`spin`) and small forces (`thruster`) files are indexed into `spice_files` too, but they aren't SPICE kernels, so
their categories are **opt-in**: they're only included when named in `file_types`. A default metakernel never lists
them. They also have a **seam tolerance**: each file is one piece of a continuous record, and adjacent files can overlap
or gap by up to 20 ms. Gaps of up to `SEAM_GAP_TOLERANCE` (1 s) between files are ignored. A real spin gap is at least
one spin, about 15 s. A gap at the start or end of the query window is never ignored, however short, since no file is
on the other side of it.

Since they aren't kernels, both can only be requested with `list_files=true`, and are never written into a metakernel.
Dependency resolution always lists files, so a job that needs small forces files can still declare them like any other
SPICE input, with `data_type: spice` and `source: thruster`. imap_processing then receives the files as a `SPICEInput`
and has to read them itself; furnishing one is harmless, since SPICE loads it as a text kernel with no data. Spin files
keep their own `data_type: spin`, and jobs receive them as a `SpinInput`.

Jobs resolve a spin input through the same metakernel query, in process (`spice.get_upstream_dependency_inputs_spin`),
over the partition's exact window. A required spin input sets `require_coverage`, so any gap over the seam tolerance, or
any gap at either edge of the window, skips the job (`MissingDependenciesError`) until a later spin delivery fills it. A
daily job therefore needs spin past both midnights. An optional spin input gets whatever spin files exist. The kickoff
sensor triggers spin consumers from new `spice_files` rows with kernel type `spin`.

The query window is converted from UTC to ephemeris time in orchestration (`spice._seconds_since_j2000`) without
furnishing a leapseconds kernel: it adds a fixed 5 s (`_LEAP_SECONDS_SINCE_J2000`), the leap seconds since J2000, which
holds for every time after 2016 and would need updating if a new leap second were ever scheduled.

**Relevant Files/Directories:**
- `sds_data_manager/lambda_code/SDSCode/spice_utilities.py`
- `sds_data_manager/orchestration/repoint_file.py`
- `sds_data_manager/orchestration/spice.py`

## AWS Pipeline (Ingest & Event Flow)

1. **Ingest**: Files arrive via the upload API or are pulled by a scheduled Lambda function (packet downloader). They are placed in an S3 bucket with strict naming conventions defined in the `imap-data-access` library.
2. **EventBridge & Indexer**: When new files arrive in S3, EventBridge triggers the Indexer Lambda.
3. **Database Insertion**: The Indexer extracts metadata from the file and inserts it into the appropriate database table depending on the data type.

**Relevant Files/Directories:**
- **Packet Downloader Lambda**: `sds_data_manager/lambda_code/SDSCode/pipeline_lambdas/packet_downloader.py`
- **Indexer Lambda**: `sds_data_manager/lambda_code/SDSCode/pipeline_lambdas/indexer.py`
- **Indexer CDK Construct**: `sds_data_manager/constructs/indexer_lambda_construct.py`
- **Database Constructs/Models**: `sds_data_manager/constructs/database_construct.py`, `sds_data_manager/lambda_code/SDSCode/database/`

## Database

PostgreSQL in AWS, modeled with SQLAlchemy in `sds_data_manager/lambda_code/SDSCode/database/models.py`:
`ScienceFiles`, `QuicklookFiles`, `SPICEFiles`, `AncillaryFiles`, `ReleaseFiles`, `SpinFiles`, `RepointFiles`, `SmallForcesFile`, `PointingTable`, `ProcessingJob`, `IDEXL0Files`, and `Version`.

The `db-synchronizer` Lambda (`database/synchronizer.py`) repairs the file tables from the data bucket. It adds a row for every file under `imap/` that has none, and deletes every row whose file isn't in S3. It's a dry run unless invoked with `{"dry_run": false}`, and it refuses to change anything if the S3 listing is empty. It restores a science file as released when its S3 object has the `released=true` tag; read [Released Tags in S3](public-releases.md#released-tags-in-s3) before running it for real.

Schema changes are managed with Alembic; migrations live in `alembic/versions/` and `alembic/env.py` requires `DATABASE_URL` to be set in the environment. `alembic/versions/*.py` is exempt from all ruff rules.

Tests under `tests/orchestration/` run against a real `postgres:15-alpine` container via `testcontainers` (so Docker is required). Most unit tests use in-memory SQLite (`tests/conftest.py`) with `moto` mocks for AWS, while `tests/integration/` targets live development AWS resources and is marked `network`.

### File coverage

`science_files`, `quicklook_files` and `ancillary_files` record the time span each file nominally covers, in `nominal_coverage_start` and `nominal_coverage_end`:

- **Half-open and in UTC:** a file covers `[nominal_coverage_start, nominal_coverage_end)`.
- **Nominal, not measured:** it's the file's processing window (a UTC day, a pointing, an IDEX 10-day window or an ENA map window), worked out from the file name. It isn't read from the data, and it isn't part of the file's identity: `start_date` still is.
- **NULL means different things.** On science and quicklook rows, NULL means "not worked out yet". On an ancillary row, a NULL `nominal_coverage_end` with a `nominal_coverage_start` means the file states no end date, and that's permanent. A bounded ancillary file's `nominal_coverage_end` is the midnight after its inclusive `end_date`; the column isn't called `end_date` because ancillary files already use that name.
- **Where it comes from:** `imap_data_access.dependencies.nominal_coverage()`. It uses the producing job's partition from the dependency YAML. For a file that covers a pointing, it looks up the pointing's times in the SDC's repoint files through the SDC API.
- **Who fills it:** the indexer and the IDEX L0 indexer, when they insert a row. If coverage can't be worked out then (most often a pointing that hasn't ended yet), the row gets NULL coverage. The database synchronizer has no internet access, so it fills in coverage only for files without a repointing, which comes from the name alone, and leaves pointing files NULL.
- **Filling NULL rows later** (`pipeline_lambdas/coverage_fill.py::fill_missing_coverage`, which looks only at rows whose `nominal_coverage_start` is NULL, in batches of 500, and logs the rows by table and by reason: filled, pointing not found, no coverage applies, error):
  - **After a new repoint file:** once the SPICE indexer has committed the file's pointings and its `repoint_files` row, it fills the rows that have a repointing. This is how a file indexed before its pointing ended gets coverage. It stops before the Lambda's 15-minute timeout and never fails the indexing; anything left waits for the next repoint file.
  - **Backfill and repairs:** the backfill script runs the same function over every row, once after these columns were added, and again by hand if rows ever need repairing. There's no scheduled sweep: after the backfill, the only rows left NULL are pointing files waiting for a repoint file, and rows no coverage applies to.
- **Network:** because of the pointing lookups, the indexer, the IDEX L0 indexer and the SPICE indexer run in `PRIVATE_WITH_EGRESS` subnets and get `IMAP_DATA_ACCESS_URL` for their own environment's API. imap-data-access's requests have no timeout yet, so a Lambda without internet access would hang on a pointing file until it timed out.
- **In `/query`:** results include `nominal_coverage_start` and `nominal_coverage_end` as ISO 8601 timestamps in UTC (for example `2025-11-07T03:12:00.421900+00:00`), or null. They aren't accepted as equality filters. Instead, for the science, quicklook and ancillary tables (not SPICE), two parameters select files by overlap:
  - `overlap_start` and `overlap_end` each take a `YYYYMMDD` date (midnight UTC) or an ISO 8601 timestamp; a timestamp without an offset is UTC. Either can be given alone.
  - A file matches when `[nominal_coverage_start, nominal_coverage_end)` overlaps `[overlap_start, overlap_end)`, so spans that only touch don't match. A NULL `nominal_coverage_end` has no end. A row whose `nominal_coverage_start` is NULL never matches, so a file appears in overlap queries only once its coverage is worked out.
  - A value that can't be parsed, or an `overlap_start` that isn't before `overlap_end`, returns `400`.
  - For science files, the latest-version ranking runs after the filters, as it does for every other parameter.
- **Planned: `start_date` and `end_date` will select by coverage.** The long-term goal, agreed in December 2026, is for these two parameters to behave like `overlap_start` and `overlap_end`, and then to retire the overlap parameters. A date would mean the whole UTC day, with `end_date` inclusive, and ISO timestamps would be accepted too. For now they keep filtering on the file's `start_date` (the date in its name), until these are settled:
  - **Rows without coverage** would drop out of date queries unless they fall back to the file-name day. webpoda's L0 check (used by the packet downloader and the L0 gap filler) and the I-ALiRT SSR L0 lookup (`ialirt_ssr_utils.py`) both find a day's file with `start_date` equal to `end_date`.
  - **Open-ended ancillary files** would match every later range, superseded ones included. Either document that the file in effect is the one with the latest start, or add an "in effect" option.
  - **`start_date` on its own** would mean "covers anything after", not "starts on or after". Anyone using it to find new files should use `ingestion_start_date`; check how the SPDF pulls data.
  - **imap-data-access** accepts only `YYYYMMDD` dates for these parameters, and its `query()` docs and CLI help describe start-date matching. The change is server-side, so every client version gets it at once: announce it to users.
  - **Releases** select science files by `start_date`, so "released for a range" and "covers a range" would disagree. A map starting December 25, for example, goes out with a release ending in December. Decide whether releases should go by coverage too.
  - **Other endpoints:** `/spice-query` already selects by overlap, while `/spin-table`, `/repoint-table` and `/small-forces-table` require a file to lie entirely inside the range. Align them.
  - **The `start_date` column stays.** It's part of file identity and versioning, and Dagster's partitions use it; only its use as a filter changes.

Each of these rows also has `dependency_file` and `dependency_hash`: the dependency file, and its hash, of the job that made the file. They're NULL for files no job made, and stay NULL until the batch jobs pass them through the upload.

**Relevant Files/Directories:**
- `sds_data_manager/lambda_code/SDSCode/database/models.py`
- `sds_data_manager/lambda_code/SDSCode/pipeline_lambdas/coverage_fill.py`
- `sds_data_manager/constructs/database_construct.py`
- `alembic/`

## Dagster Orchestration

Dagster is deployed in one ECS Fargate cluster with separate services for the Daemon, Web Server, and Read-Only Web Server.

### Everything is generated from YAML config

Jobs and assets are **not** hand-written per data product — they are generated from configuration:

1. `imap_{instrument}_dependencies.yaml` declares each job under a `(data_type, descriptor)` key with `partition`, `inputs`, and `outputs`. These files ship with **`imap-data-access`**, in `imap_data_access/dependencies/config_files/` (`imap_data_access.dependencies.DEPENDENCY_CONFIG_DIR`), not in this repository.
2. `imap_data_access.dependencies.DependencyConfigReader()` loads all of those files into `{(source, data_type, descriptor): ProcessingJobNode}`. The node types (`Node`, `DependencyNode`, `ProcessingJobNode`) come from the same module.
3. `imap_dagster.py` (the entrypoint that builds `defs`) walks every config key, sends jobs to `JobBuilderRegistry` and unproduced inputs to `FileBuilderRegistry`, then assembles the assets and sensors.
4. The registries return the default handler — `imap_job.py::IMAPJobHandler` or `imap_file.py::IMAPScienceFileHandler` — unless a subclass in `custom_behavior/` registered itself for that key via `@JobBuilderRegistry.register(source, data_type, descriptor)` (or `register_descriptor_pattern`). `imap_dagster.load_all_builders()` imports every `custom_behavior/` module at import time so those decorators fire.

**To change behavior for one product, subclass the handler in `custom_behavior/` and register it — do not special-case inside the generic handler.** Existing examples: `mag.py`, `hi.py`, `idex.py`, `spacecraft.py`, `l3_jobs.py`, `map_jobs.py`.

**The dependency YAML, the node types and the YAML reader all live in `imap-data-access`, which knows nothing about Dagster.** Changing a job's dependencies, outputs, partition or major version is a pull request to `imap-data-access`, plus a release and a bump of the `imap-data-access` pin in this repository's `pyproject.toml`; editing YAML here has no effect. `imap-data-access`'s CI validates each version of the YAML on its own: a job's outputs that share a descriptor must share a major version, every job needs an output at its own data level, and a downstream job with a lower major version than its upstream job only gets a warning. Nothing compares two versions, so a major version that goes down between releases isn't caught. On deploy, `deploy.yml` runs `scripts/dependency/reprocess_jobs_for_major_version_bump.py` with a checkout of the last deployed commit; it reads that commit's YAML from the `imap-data-access` pinned in its `poetry.lock` and requests reprocessing for jobs that are new or whose output major version went up. It ignores a major version that went down. The IDEX 10-day window CSV ships with `imap-data-access` too (`IDEX_10_DAY_RANGES_PATH`). Anything that connects a node to Dagster goes in `dagster_utilities.py` as a function that takes the node: `to_dagster_name(node)`, `to_dagster_asset(node)`, `get_materialized_partitions(node, context)` (which drops partitions deleted from a dynamic partition set), `get_all_files_in_time_range(node, ...)` and `get_all_files_by_repoint_numbers(node, ...)`. `imap_data_access.dependencies.SPICE_SOURCES` copies `KernelCollection().file_types` from `spice_utilities.py`, so a new SPICE type has to be added to both; `tests/orchestration/test_dependency.py` checks that they match.

### Runtime model

- **Kickoff Sensors & Assets**: Each processing job has a "kickoff" sensor that monitors upstream asset materializations/dependency tables and yields a `RunRequest` when enough new data has arrived to attempt a run. Dependencies are complex, so a run is easily triggered but reports an `AssetObservation` (not a failure) if data actually turns out to be missing. When an upstream science asset shares the target's dynamic partition definition, its event stays unconsumed until that exact partition is registered, allowing the partition-maintenance sensor to catch up without losing the kickoff. Interval fallback matching uses strict overlap, so partitions that only meet at a boundary are adjacent, not matches.
- **Batch Processing**: If sufficient data exists, the asset op submits a job to AWS Batch, writes to the `processing_jobs` table, and monitors the job status. Once the job finishes, the op looks up its outputs in `science_files` (`IMAPJobHandler.find_outputs`) and materializes them with `MaterializeResult`, including the `inputs` that produced them. If the job was skipped because a job with the same dependencies was already submitted, the op materializes nothing and reports an `AssetObservation` with status `Skipped - Duplicated Job` for each output; the run that did the processing owns the materialization. If that run never materializes its outputs, `job_output_backup_materialization_sensor` can recover them, but only within its ingestion-age window and partition rules (see below). It also reports an `AssetObservation` when dependencies are missing and raises `Failure` when the Batch job fails.
- **Materialization Sensors**: Assets are materialized in three ways. Batch job outputs are materialized by the job's own op (see above), and those are the only materializations that carry `inputs`. The other two ways are sensors that poll the `science_files` table and report runless materializations (`SensorResult(asset_events=...)`) for the matching asset/partition. Every one of these goes through `dagster_utilities.get_materialization`, which skips a file if an equal or newer version is already materialized for that partition. Re-reading rows is therefore harmless.
  - **Per-file sensors** (`imap_file.py::IMAPScienceFileHandler.build_sensor`) are the **primary** path for file-only assets, e.g. raw L0 files with no associated Batch job. `imap_dagster.py` calls `build_sensor()` on every file handler, so each file-only asset gets its own sensor, named `{source}_{data_type}_{descriptor}_sensor` (dashes removed), which runs every 300s. It queries only its own `(instrument, data_level, descriptor)` rows with `ingestion_date >=` the cursor. It keeps the highest version per `(start_date, repointing)` using `DISTINCT ON`, maps each file to its partition, and stores the latest `ingestion_date` seen as a plain ISO-timestamp cursor. Repoint-partitioned assets use the file's `repointing` to find the matching `PointingTable` row, and every other asset uses the partition containing the file's `start_date`. These materializations carry no `materialized_by` tag. To use a different sensor for one product, override `build_sensor` in a `custom_behavior/` subclass. `idex.py` does this for `idex_l0_raw`: its sensor polls `IDEXL0Files` and yields `RunRequest`s for the asset instead of runless materializations.
  - **`job_output_backup_materialization_sensor`** (`backup_checker.py`, `materialized_by: backup_sensor`) is a **backup** for everything above. Despite its name, it scans *all* of `science_files`, not only job outputs. It maps each row to the asset key `{instrument}_{data_level}_{descriptor}` (skipping rows with no matching asset in `defs`) and materializes any file that the op or the per-file sensor never recorded. It never overwrites a wanted materialization: it only writes to a partition that has never been materialized, or whose latest materialization is exactly one file with the same name apart from the version (and `get_materialization` still rejects older versions). Partitions holding several files (e.g. `idex_l0_raw`) or a different file are left alone, because downstream jobs read their inputs from the latest materialization's `file_names`. Examples are a run interrupted after its Batch job succeeded, a slow indexer, or a row committed after a per-file sensor's cursor had already moved past its `ingestion_date`. That last case can happen because `ingestion_date` is the S3 `LastModified` time, which comes before the indexer commits the row. To avoid racing the primary paths, it only considers files ingested more than `config.BACKUP_MATERIALIZATION_MIN_AGE` (1 hour) ago, and never files ingested more than `config.BACKUP_MATERIALIZATION_MAX_AGE` (2 hours) ago, so a reset cursor or Dagster instance cannot re-materialize the whole history. A file missed while the sensor was down for longer than that window is not recovered. and it logs a warning for every file it materializes. Frequent backup materializations mean a primary path is broken. If a primary path and the backup materialize the same file at once, the result is a harmless duplicate event, because downstream job submission is deduplicated by the `processing_jobs` unique index.
  - The backup sensor pages through `science_files` using keyset pagination on `(ingestion_date, file_path)`, with a JSON cursor (a bare ISO timestamp is also accepted). It processes at most `MAX_RECORDS_PER_TICK` (500) rows per evaluation and only materializes the highest version of each logical file in a batch. A missing or older cursor is clamped to the start of the max-age window, and a large burst of ingests inside that window is worked through over several ticks instead of timing out. Per-file sensors have no per-tick limit. Renaming any sensor resets its cursor.
- **L0 Data Gap Filler**: `data_gap_filler.py` is a weekly backstop for the packet downloader Lambda, which downloads L0 data every 6 hours. Its sensor (`l0_data_gap_fill_sensor`) is evaluated at most once a week (a one-week minimum interval, `config.DATA_GAP_FILLER_INTERVAL`) and yields one `RunRequest` per evaluation, with a run key encoding the window end for deduplication. The `l0_data_gap_fill` asset then queries WebPODA by spacecraft time (`imap_data_access.webpoda` with `query_by_ert=False`, imap-data-access >= 1.3.0) for the month of data ending one week earlier; the library compares the result against the latest L0 file and uploads a new minor version only when the data changed. Credentials mirror the Lambda: the `webpoda-token` secret from Secrets Manager and the API key from SSM (`SSM_API_KEY_PARAMETER` is already in the Dagster environment).
- **Partitions**: Assets are partitioned dynamically using custom names with start and end times (daily, repoint, 10-day, 30-day, 3/6-month, 1-year) — see `custom_partitions.py` and `config.py` (`MISSION_START_TIME`, `CadenceDays`). The web UI acts as a dashboard for scientists to monitor product statuses.
- **Storage scope**: Dagster currently *only* orchestrates science files (omitting ancillary and SPICE files due to arbitrary times).

**Relevant Files/Directories:**
- **Dagster Logic & Customs**: `sds_data_manager/orchestration/` (including `imap_dagster.py`, `imap_job.py`, `imap_file.py`, `backup_checker.py`, `config.py`)
- **Per-product overrides**: `sds_data_manager/orchestration/custom_behavior/`
- **YAML job config**: in the `imap-data-access` repository, `imap_data_access/dependencies/config_files/imap_{instrument}_dependencies.yaml`. To read the version this repository runs with, use the installed copy: `poetry run python -c "import imap_data_access.dependencies as d; print(d.DEPENDENCY_CONFIG_DIR)"` (large — grep for the `(data_type, descriptor)` key rather than reading whole files)
- **Custom Partitions**: `sds_data_manager/orchestration/custom_partitions.py`
- **Dagster CDK Construct**: `sds_data_manager/constructs/dagster_construct.py`

## APIs and Data Distribution

We provide APIs to query databases and download specific data products.
- **API Gateway**: Handles incoming requests for file queries, downloads, and uploads.
- **Pointing lookup** (`pointing_table_api.py`): `GET /pointing-table?repoint_id=100` returns that pointing's `PointingTable` row as a JSON object (`pointing_id`, `pointing_start_utc`, `pointing_end_utc`, `repoint_start_utc`, `repoint_end_utc`). Times are ISO 8601 strings in UTC, or null until a repoint file gives them. It returns `404` if the table doesn't have the pointing yet.
  - The pointing runs from the end of maneuver `repoint_id` to the end of the next maneuver. `repoint_start_utc` and `repoint_end_utc` are the times of that next maneuver, not of maneuver `repoint_id`. `imap_data_access.Repoint` uses similar names (`repoint_start`, `repoint_end`) for maneuver `repoint_id`'s own times, so don't map one onto the other.
  - `/repoint-table` is a different endpoint. It lists repoint files, and imap-data-access uses it to find the newest one.
- **Authentication**: Managed via API keys distributed to users.
- **`imap-data-access`**: An external maintained Python library summarizing API integrations for end users.

Note: There is also a static mission website stored in S3 and served through CloudFront, with DNS managed by Route 53. This repository provides its infrastructure but no deployable HTML/JS code.

**Relevant Files/Directories:**
- **API Lambdas (Query, Download, Upload)**: `sds_data_manager/lambda_code/SDSCode/api_lambdas/`
- **API Gateway CDK Constructs**: `sds_data_manager/constructs/api_gateway_construct.py`, `sds_data_manager/constructs/sds_api_manager_construct.py`
- **Authorization Code**: `sds_data_manager/lambda_code/authorization/lambda_api_key_authorizer.py`, `scripts/authorization/manage_api_keys.py`
