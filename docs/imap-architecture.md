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

Schema changes are managed with Alembic; migrations live in `alembic/versions/` and `alembic/env.py` requires `DATABASE_URL` to be set in the environment. `alembic/versions/*.py` is exempt from all ruff rules.

Tests under `tests/orchestration/` run against a real `postgres:15-alpine` container via `testcontainers` (so Docker is required). Most unit tests use in-memory SQLite (`tests/conftest.py`) with `moto` mocks for AWS, while `tests/integration/` targets live development AWS resources and is marked `network`.

### File coverage

`science_files`, `quicklook_files` and `ancillary_files` have columns for the time span each file nominally covers, `nominal_coverage_start` and `nominal_coverage_end` (migration `6d2d14fb0603`):

- **Half-open and in UTC:** a file covers `[nominal_coverage_start, nominal_coverage_end)`.
- **Nominal, not measured:** it's the file's processing window (a UTC day, a pointing, an IDEX 10-day window or an ENA map window), worked out from the file name. It isn't read from the data, and it isn't part of the file's identity: `start_date` still is.
- **NULL means different things.** On science and quicklook rows, NULL means "not worked out yet". On an ancillary row, a NULL `nominal_coverage_end` with a `nominal_coverage_start` means the file states no end date, and that's permanent. A bounded ancillary file's `nominal_coverage_end` is the midnight after its inclusive `end_date`; the column isn't called `end_date` because ancillary files already use that name.
- **Not filled in yet:** nothing writes these columns yet, so every row has NULL coverage. The indexers will fill them in, and a script will backfill existing rows, in a later change.
- **Deploying:** run the migration (`alembic upgrade head`) before deploying code with these columns. The models select every column, so the new code fails against a database without them, while the old code ignores the extra columns.

Each of these rows also has `dependency_file` and `dependency_hash`: the dependency file, and its hash, of the job that made the file. They're NULL for files no job made, and stay NULL until the batch jobs pass them through the upload.

**Relevant Files/Directories:**
- `sds_data_manager/lambda_code/SDSCode/database/models.py`
- `sds_data_manager/constructs/database_construct.py`
- `alembic/`

## Dagster Orchestration

Dagster is deployed in one ECS Fargate cluster with separate services for the Daemon, Web Server, and Read-Only Web Server.

### Everything is generated from YAML config

Jobs and assets are **not** hand-written per data product — they are generated from configuration:

1. `dependencies/imap_{instrument}_dependencies.yaml` declares each job under a `(data_type, descriptor)` key with `partition`, `inputs`, and `outputs`.
2. `dependency.py::DependencyConfigReader` loads all of those files into `{(source, data_type, descriptor): ProcessingJobNode}`.
3. `imap_dagster.py` (the entrypoint that builds `defs`) walks every config key, sends jobs to `JobBuilderRegistry` and unproduced inputs to `FileBuilderRegistry`, then assembles the assets and sensors.
4. The registries return the default handler — `imap_job.py::IMAPJobHandler` or `imap_file.py::IMAPScienceFileHandler` — unless a subclass in `custom_behavior/` registered itself for that key via `@JobBuilderRegistry.register(source, data_type, descriptor)` (or `register_descriptor_pattern`). `imap_dagster.load_all_builders()` imports every `custom_behavior/` module at import time so those decorators fire.

**To change behavior for one product, subclass the handler in `custom_behavior/` and register it — do not special-case inside the generic handler.** Existing examples: `mag.py`, `hi.py`, `idex.py`, `spacecraft.py`, `l3_jobs.py`, `map_jobs.py`.

### Runtime model

- **Kickoff Sensors & Assets**: Each processing job has a "kickoff" sensor that monitors upstream asset materializations/dependency tables and yields a `RunRequest` when enough new data has arrived to attempt a run. Dependencies are complex, so a run is easily triggered but reports an `AssetObservation` (not a failure) if data actually turns out to be missing. When an upstream science asset shares the target's dynamic partition definition, its event stays unconsumed until that exact partition is registered, allowing the partition-maintenance sensor to catch up without losing the kickoff. Interval fallback matching uses strict overlap, so partitions that only meet at a boundary are adjacent, not matches. The Hi L1B goodtimes sensors (`hi.py::HiGoodtimesJob`) widen a new L1B DE at repoint N to every registered goodtimes partition from N-K to N+K, K being the DE input's `["Knp",]` date_range, because goodtimes for a repoint reads its neighbors' DE.
- **Waiting on upstream runs**: Before gathering dependencies, `IMAPJobHandler.run_job` calls `_check_for_running_dependencies`. If any job producing an *ancestor* asset (not only a direct input) has a queued, starting or started run whose partition overlaps this run's partition, the op raises `RetryRequested`. It polls every `UPSTREAM_WAIT_SECONDS` (5 minutes) for up to `UPSTREAM_WAIT_MAX_RETRIES` (60), about 5 hours in total, and then the run fails. Once the upstream run ends, whether it succeeded or failed, the next retry proceeds with whatever inputs exist. The total must outlast the slowest upstream job plus its queue time. The longest case is MAG: L1D (about 3 hours) and L2 (about 2 hours) are both built from L1C, and L2 finishing first triggers the CoDICE, SWAPI, SWE and HIT jobs, which then wait for L1D. A waiting run holds a `max_concurrent_runs` slot (`dagster.yaml`) the whole time. If a large reprocess fills every slot with waiting runs, the upstream runs they wait on stay queued until the waiters run out of retries. `MagL1CJob` reuses the same retry count to stop waiting for the previous day's L1C on its last retry.
- **Batch Processing**: If sufficient data exists, the asset op submits a job to AWS Batch, writes to the `processing_jobs` table, and monitors the job status. Once the job finishes, the op looks up its outputs in `science_files` (`IMAPJobHandler.find_outputs`) and materializes them with `MaterializeResult`, including the `inputs` that produced them. If the job was skipped because a job with the same dependencies was already submitted, the op materializes nothing and reports an `AssetObservation` with status `Skipped - Duplicated Job` for each output; the run that did the processing owns the materialization. If that run never materializes its outputs, `job_output_backup_materialization_sensor` can recover them, but only within its ingestion-age window and partition rules (see below). It also reports an `AssetObservation` when dependencies are missing and raises `Failure` when the Batch job fails.
- **Materialization Sensors**: Assets are materialized in three ways. Batch job outputs are materialized by the job's own op (see above), and those are the only materializations that carry `inputs`. The other two ways are sensors that poll the `science_files` table and report runless materializations (`SensorResult(asset_events=...)`) for the matching asset/partition. Every one of these goes through `dagster_utilities.get_materialization`, which skips a file if an equal or newer version is already materialized for that partition. Re-reading rows is therefore harmless.
  - **Per-file sensors** (`imap_file.py::IMAPScienceFileHandler.build_sensor`) are the **primary** path for file-only assets, e.g. raw L0 files with no associated Batch job. `imap_dagster.py` calls `build_sensor()` on every file handler, so each file-only asset gets its own sensor, named `{source}_{data_type}_{descriptor}_sensor` (dashes removed), which runs every 300s. It queries only its own `(instrument, data_level, descriptor)` rows with `ingestion_date >=` the cursor. It keeps the highest version per `(start_date, repointing)` using `DISTINCT ON`, maps each file to its partition, and stores the latest `ingestion_date` seen as a plain ISO-timestamp cursor. Repoint-partitioned assets use the file's `repointing` to find the matching `PointingTable` row, and every other asset uses the partition containing the file's `start_date`. These materializations carry no `materialized_by` tag. To use a different sensor for one product, override `build_sensor` in a `custom_behavior/` subclass. `idex.py` does this for `idex_l0_raw`: its sensor polls `IDEXL0Files` and yields `RunRequest`s for the asset instead of runless materializations.
  - **`job_output_backup_materialization_sensor`** (`backup_checker.py`, `materialized_by: backup_sensor`) is a **backup** for everything above. Despite its name, it scans *all* of `science_files`, not only job outputs. It maps each row to the asset key `{instrument}_{data_level}_{descriptor}` (skipping rows with no matching asset in `defs`) and materializes any file that the op or the per-file sensor never recorded. It never overwrites a wanted materialization: it only writes to a partition that has never been materialized, or whose latest materialization is exactly one file with the same name apart from the version (and `get_materialization` still rejects older versions). Partitions holding several files (e.g. `idex_l0_raw`) or a different file are left alone, because downstream jobs read their inputs from the latest materialization's `file_names`. Examples are a run interrupted after its Batch job succeeded, a slow indexer, or a row committed after a per-file sensor's cursor had already moved past its `ingestion_date`. That last case can happen because `ingestion_date` is the S3 `LastModified` time, which comes before the indexer commits the row. To avoid racing the primary paths, it only considers files ingested more than `config.BACKUP_MATERIALIZATION_MIN_AGE` (1 hour) ago, and never files ingested more than `config.BACKUP_MATERIALIZATION_MAX_AGE` (2 hours) ago, so a reset cursor or Dagster instance cannot re-materialize the whole history. A file missed while the sensor was down for longer than that window is not recovered. and it logs a warning for every file it materializes. Frequent backup materializations mean a primary path is broken. If a primary path and the backup materialize the same file at once, the result is a harmless duplicate event, because downstream job submission is deduplicated by the `processing_jobs` unique index.
  - The backup sensor pages through `science_files` using keyset pagination on `(ingestion_date, file_path)`, with a JSON cursor (a bare ISO timestamp is also accepted). It processes at most `MAX_RECORDS_PER_TICK` (500) rows per evaluation and only materializes the highest version of each logical file in a batch. A missing or older cursor is clamped to the start of the max-age window, and a large burst of ingests inside that window is worked through over several ticks instead of timing out. Per-file sensors have no per-tick limit. Renaming any sensor resets its cursor.
- **L0 Data Gap Filler**: `data_gap_filler.py` is a weekly backstop for the packet downloader Lambda, which downloads L0 data every 6 hours. Its sensor (`l0_data_gap_fill_sensor`) is evaluated at most once a week (a one-week minimum interval, `config.DATA_GAP_FILLER_INTERVAL`) and yields one `RunRequest` per evaluation, with a run key encoding the window end for deduplication. The `l0_data_gap_fill` asset then queries WebPODA by spacecraft time (`imap_data_access.webpoda` with `query_by_ert=False`, imap-data-access >= 1.3.0) for the month of data ending one week earlier; the library compares the result against the latest L0 file and uploads a new minor version only when the data changed. Credentials mirror the Lambda: the `webpoda-token` secret from Secrets Manager and the API key from SSM (`SSM_API_KEY_PARAMETER` is already in the Dagster environment).
- **Partitions**: Assets are partitioned dynamically using custom names with start and end times (daily, repoint, 10-day, 30-day, 3/6-month, 1-year) — see `custom_partitions.py` and `config.py` (`MISSION_START_TIME`, `CadenceDays`). The web UI acts as a dashboard for scientists to monitor product statuses.
- **Storage scope**: Dagster currently *only* orchestrates science files (omitting ancillary and SPICE files due to arbitrary times).

**Relevant Files/Directories:**
- **Dagster Logic & Customs**: `sds_data_manager/orchestration/` (including `imap_dagster.py`, `imap_job.py`, `imap_file.py`, `backup_checker.py`, `dependency.py`, `config.py`)
- **Per-product overrides**: `sds_data_manager/orchestration/custom_behavior/`
- **YAML job config**: `sds_data_manager/orchestration/dependencies/imap_{instrument}_dependencies.yaml` (large — grep for the `(data_type, descriptor)` key rather than reading whole files)
- **Custom Partitions**: `sds_data_manager/orchestration/custom_partitions.py`
- **Dagster CDK Construct**: `sds_data_manager/constructs/dagster_construct.py`

## APIs and Data Distribution

We provide APIs to query databases and download specific data products.
- **API Gateway**: Handles incoming requests for file queries, downloads, and uploads.
- **Authentication**: Managed via API keys distributed to users.
- **`imap-data-access`**: An external maintained Python library summarizing API integrations for end users.

Note: There is also a static mission website stored in S3 and served through CloudFront, with DNS managed by Route 53. This repository provides its infrastructure but no deployable HTML/JS code.

**Relevant Files/Directories:**
- **API Lambdas (Query, Download, Upload)**: `sds_data_manager/lambda_code/SDSCode/api_lambdas/`
- **API Gateway CDK Constructs**: `sds_data_manager/constructs/api_gateway_construct.py`, `sds_data_manager/constructs/sds_api_manager_construct.py`
- **Authorization Code**: `sds_data_manager/lambda_code/authorization/lambda_api_key_authorizer.py`, `scripts/authorization/manage_api_keys.py`
