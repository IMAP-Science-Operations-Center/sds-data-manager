"""Testing the database synchronizer."""

import datetime

import pytest

from sds_data_manager.lambda_code.SDSCode.database import models, synchronizer
from sds_data_manager.lambda_code.SDSCode.release_tags import tag_released


def cleanup_bucket(s3_client):
    """Remove all objects from the test bucket."""
    items = s3_client.list_objects_v2(Bucket="test-data-bucket")
    for item in items.get("Contents", []):
        s3_client.delete_object(Bucket="test-data-bucket", Key=item["Key"])


# Make the synchronizer change the database; with no event it's a dry run.
APPLY = {"dry_run": False}
OTHER_FILE = "imap/ancillary/glows/imap_glows_l3b-archive-zip_20100326_v012.cdf"


def put_other_file(s3_client):
    """Put an unrelated file in the bucket, so the S3 listing isn't empty.

    The synchronizer refuses to change anything when the listing is empty.
    """
    s3_client.put_object(Bucket="test-data-bucket", Key=OTHER_FILE, Body=b"")


def test_synchronizer_extra_s3(session, s3_client):
    """An s3 file not in the database already, gets added as expected."""
    cleanup_bucket(s3_client)

    filepath = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    with session.begin():
        nfiles = session.query(models.ScienceFiles).count()
    assert nfiles == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        files = session.query(models.ScienceFiles).all()
    assert len(files) == 1

    item = files[0]
    assert item.file_path == filepath
    assert item.instrument == "hit"
    assert item.data_level == "l0"
    assert item.descriptor == "raw"
    assert item.start_date == datetime.datetime(2025, 11, 7)
    assert item.major_version == 1
    assert item.minor_version == 1
    assert item.extension == "pkts"


def test_synchronizer_extra_db(session, s3_client):
    """A database entry gets removed if it isn't in s3."""
    cleanup_bucket(s3_client)
    put_other_file(s3_client)
    filepath = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    metadata_params = {
        "file_path": filepath,
        "instrument": "hit",
        "data_level": "l0",
        "descriptor": "raw",
        "start_date": datetime.datetime.strptime("20251107", "%Y%m%d"),
        "major_version": 1,
        "minor_version": 1,
        "extension": "pkts",
        "ingestion_date": datetime.datetime.strptime(
            "2025-11-07 10:13:12+00:00", "%Y-%m-%d %H:%M:%S%z"
        ),
    }

    # # Add data to the file catalog and return the session
    with session.begin():
        session.add(models.ScienceFiles(**metadata_params))

    with session.begin():
        nfiles = session.query(models.ScienceFiles).count()
    assert nfiles == 1

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        nfiles = session.query(models.ScienceFiles).count()
    assert nfiles == 0


def test_ancillary(session, s3_client):
    """An s3 file not in the database already, gets added as expected."""
    cleanup_bucket(s3_client)

    filepath = "imap/ancillary/glows/imap_glows_l3b-archive-zip_20100326_v012.cdf"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    with session.begin():
        nfiles = session.query(models.ScienceFiles).count()
    assert nfiles == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        files = session.query(models.AncillaryFiles).all()
    assert len(files) == 1

    item = files[0]
    assert item.file_path == filepath
    assert item.instrument == "glows"
    assert item.descriptor == "l3b-archive-zip"
    assert item.start_date == datetime.datetime(2010, 3, 26)
    assert item.version == "v012"
    assert item.extension == "cdf"


def test_synchronizer_spice_file_added(session, s3_client):
    """A SPICE file in S3 but not in the database gets added as expected."""
    cleanup_bucket(s3_client)

    filepath = "imap/spice/lsk/naif0012.tls"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    with session.begin():
        nfiles = session.query(models.SPICEFiles).count()
    assert nfiles == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        files = session.query(models.SPICEFiles).all()
    assert len(files) == 1

    item = files[0]
    assert item.file_path == filepath
    assert item.file_name == "naif0012.tls"
    assert item.kernel_type == "leapseconds"
    assert item.version == 12
    assert item.file_root == "naif.tls"


def test_synchronizer_spice_file_removed(session, s3_client):
    """A SPICE database entry gets removed if it isn't in S3."""
    cleanup_bucket(s3_client)
    put_other_file(s3_client)
    filepath = "imap/spice/lsk/naif0012.tls"
    metadata_params = {
        "file_path": filepath,
        "file_name": "naif0012.tls",
        "ingestion_date": datetime.datetime.strptime(
            "2025-01-01 10:00:00+00:00", "%Y-%m-%d %H:%M:%S%z"
        ),
        "file_root": "naif.tls",
        "kernel_type": "leapseconds",
        "version": 12,
    }

    # Add data to the file catalog and return the session
    with session.begin():
        session.add(models.SPICEFiles(**metadata_params))

    with session.begin():
        nfiles = session.query(models.SPICEFiles).count()
    assert nfiles == 1

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        nfiles = session.query(models.SPICEFiles).count()
    assert nfiles == 0


def test_synchronizer_spin_file_added(session, s3_client):
    """A spin file in S3 but not in the database gets added as expected."""
    cleanup_bucket(s3_client)

    filepath = "imap/spice/spin/imap_2026_267_2026_267_01.spin.csv"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    with session.begin():
        nfiles = session.query(models.SpinFiles).count()
    assert nfiles == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        files = session.query(models.SpinFiles).all()
    assert len(files) == 1

    item = files[0]
    assert item.file_path == filepath
    assert item.start_date == datetime.datetime(2026, 9, 24)
    assert item.end_date == datetime.datetime(2026, 9, 24)
    assert item.version == "01"

    # The empty file has no coverage, so it is only indexed into the spin table
    assert session.query(models.SPICEFiles).count() == 0


def test_synchronizer_spin_file_removed(session, s3_client):
    """A spin database entry gets removed if it isn't in S3."""
    cleanup_bucket(s3_client)
    put_other_file(s3_client)
    filepath = "imap/spice/spin/imap_2026_267_2026_267_01.spin.csv"
    metadata_params = {
        "file_path": filepath,
        "start_date": datetime.datetime(2026, 9, 24),
        "end_date": datetime.datetime(2026, 9, 24),
        "version": "01",
        "ingestion_date": datetime.datetime.strptime(
            "2025-01-01 10:00:00+00:00", "%Y-%m-%d %H:%M:%S%z"
        ),
    }

    with session.begin():
        session.add(models.SpinFiles(**metadata_params))

    with session.begin():
        nfiles = session.query(models.SpinFiles).count()
    assert nfiles == 1

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        nfiles = session.query(models.SpinFiles).count()
    assert nfiles == 0


def test_synchronizer_small_forces_file_added(session, s3_client):
    """A small forces file in S3 but not in the database gets added as expected."""
    cleanup_bucket(s3_client)

    filepath = "imap/spice/activities/imap_2025_100_2025_110_hist_01.sff"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    with session.begin():
        nfiles = session.query(models.SmallForcesFile).count()
    assert nfiles == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        files = session.query(models.SmallForcesFile).all()
    assert len(files) == 1

    item = files[0]
    assert item.file_path == filepath
    assert item.start_date == datetime.datetime(2025, 4, 10)
    assert item.end_date == datetime.datetime(2025, 4, 20)
    assert item.version == "01"

    # The empty file has no coverage, so it is only indexed into its own table
    assert session.query(models.SPICEFiles).count() == 0


def test_synchronizer_small_forces_file_removed(session, s3_client):
    """A small forces database entry gets removed if it isn't in S3."""
    cleanup_bucket(s3_client)
    put_other_file(s3_client)
    filepath = "imap/spice/activities/imap_2025_100_2025_110_hist_01.sff"
    metadata_params = {
        "file_path": filepath,
        "start_date": datetime.datetime(2025, 4, 10),
        "end_date": datetime.datetime(2025, 4, 20),
        "version": "01",
        "ingestion_date": datetime.datetime.strptime(
            "2025-01-01 10:00:00+00:00", "%Y-%m-%d %H:%M:%S%z"
        ),
    }

    with session.begin():
        session.add(models.SmallForcesFile(**metadata_params))

    with session.begin():
        nfiles = session.query(models.SmallForcesFile).count()
    assert nfiles == 1

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        nfiles = session.query(models.SmallForcesFile).count()
    assert nfiles == 0


def test_synchronizer_fills_coverage_without_a_pointing(session, s3_client):
    """Coverage from the file name alone is filled in when the row is added."""
    cleanup_bucket(s3_client)
    filepath = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        [item] = session.query(models.ScienceFiles).all()
    # SQLite returns the timestamps without their timezone.
    assert item.nominal_coverage_start.replace(tzinfo=None) == datetime.datetime(
        2025, 11, 7
    )
    assert item.nominal_coverage_end.replace(tzinfo=None) == datetime.datetime(
        2025, 11, 8
    )


def test_synchronizer_leaves_pointing_coverage_null(session, s3_client, repoint_lookup):
    """Pointing files aren't looked up: the synchronizer can't reach the SDC API."""
    cleanup_bucket(s3_client)
    filepath = (
        "imap/hi/l1b/2025/11/imap_hi_l1b_45sensor-de_20251107-repoint00123_v001.cdf"
    )
    s3_client.put_object(Bucket="test-data-bucket", Key=filepath, Body=b"")

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        [item] = session.query(models.ScienceFiles).all()
    assert item.repointing == 123
    assert item.nominal_coverage_start is None
    assert item.nominal_coverage_end is None
    repoint_lookup.assert_not_called()


def test_dry_run_by_default(session, s3_client):
    """With no event, nothing changes, and the report says what would."""
    cleanup_bucket(s3_client)
    put_other_file(s3_client)
    removed = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    with session.begin():
        session.add(
            models.ScienceFiles(
                file_path=removed,
                instrument="hit",
                data_level="l0",
                descriptor="raw",
                start_date=datetime.datetime(2025, 11, 7),
                extension="pkts",
                released=True,
            )
        )

    report = synchronizer.lambda_handler(event={}, context={})

    assert report["dry_run"] is True
    assert report["to_add"] == {"ancillary": 1}
    assert report["to_delete"] == {"science_files": 1}
    assert report["examples"]["to_delete"]["science_files"] == [removed]
    with session.begin():
        assert session.query(models.AncillaryFiles).count() == 0
        assert session.get(models.ScienceFiles, removed).released is True


def test_empty_s3_listing_changes_nothing(session, s3_client):
    """An empty listing could be a wrong bucket, so no rows are deleted."""
    cleanup_bucket(s3_client)
    filepath = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    with session.begin():
        session.add(
            models.ScienceFiles(
                file_path=filepath,
                instrument="hit",
                data_level="l0",
                descriptor="raw",
                start_date=datetime.datetime(2025, 11, 7),
                extension="pkts",
            )
        )

    report = synchronizer.lambda_handler(event=APPLY, context={})

    assert "S3 listing is empty" in report["error"]
    with session.begin():
        assert session.query(models.ScienceFiles).count() == 1


def test_added_rows_take_each_tables_released_default(session, s3_client):
    """Ancillary files are added released, and science files unreleased."""
    cleanup_bucket(s3_client)
    science = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    s3_client.put_object(Bucket="test-data-bucket", Key=science, Body=b"")
    put_other_file(s3_client)

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        assert session.get(models.AncillaryFiles, OTHER_FILE).released is True
        assert session.get(models.ScienceFiles, science).released is False


def test_release_manifests_go_to_release_files(session, s3_client):
    """A release manifest gets a release_files row, not an ancillary_files row."""
    cleanup_bucket(s3_client)
    manifest = "imap/release/imap_glows_data-release-002_20260501_20260731_v001.txt"
    s3_client.put_object(Bucket="test-data-bucket", Key=manifest, Body=b"")

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        [row] = session.query(models.ReleaseFiles).all()
        assert session.query(models.AncillaryFiles).count() == 0
    assert row.file_path == manifest
    assert row.descriptor == "data-release-002"
    assert row.end_date == datetime.datetime(2026, 7, 31)

    # A second run sees the manifest's row and leaves it alone.
    report = synchronizer.lambda_handler(event=APPLY, context={})
    assert report["to_add"] == {}
    assert report["to_delete"] == {}


@pytest.mark.parametrize("value", ["false", 0, None])
def test_dry_run_must_be_a_boolean(session, value):
    """A dry_run that isn't true or false is an error, not a guess."""
    with pytest.raises(ValueError, match="dry_run must be true or false"):
        synchronizer.lambda_handler(event={"dry_run": value}, context={})


def test_invalid_file_names_are_skipped(session, s3_client):
    """A file whose name isn't valid is reported and skipped, not a crash."""
    cleanup_bucket(s3_client)
    s3_client.put_object(Bucket="test-data-bucket", Key="imap/notes.txt", Body=b"")
    put_other_file(s3_client)

    report = synchronizer.lambda_handler(event=APPLY, context={})

    assert report["to_add"] == {"ancillary": 1, "skipped": 1}
    with session.begin():
        assert session.query(models.AncillaryFiles).count() == 1


def test_science_files_tagged_released_come_back_released(session, s3_client):
    """A lost science row whose S3 object is tagged released is restored released."""
    cleanup_bucket(s3_client)
    tagged = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251107_v001.0001.pkts"
    untagged = "imap/hit/l0/2025/11/imap_hit_l0_raw_20251108_v001.0001.pkts"
    for key in (tagged, untagged):
        s3_client.put_object(Bucket="test-data-bucket", Key=key, Body=b"")
    tag_released(s3_client, "test-data-bucket", tagged)

    dry_run = synchronizer.lambda_handler(event={}, context={})
    assert dry_run["science_released_from_tags"] == 1
    assert dry_run["science_tag_read_errors"] == 0

    synchronizer.lambda_handler(event=APPLY, context={})

    with session.begin():
        assert session.get(models.ScienceFiles, tagged).released is True
        assert session.get(models.ScienceFiles, untagged).released is False
