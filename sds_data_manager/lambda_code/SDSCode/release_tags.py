"""Record which files are released on their S3 objects, as a ``released`` tag.

The ``released`` column in the database is what makes a file public, but a row
can be lost: deleting and re-adding it resets the flag. The tag keeps a copy on
the object itself, which the data bucket also replicates to its backup bucket.
The database synchronizer reads it when it adds a row back.

Only files that are released get the tag. A file without it isn't released.
"""

import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)

RELEASED_TAG = {"Key": "released", "Value": "true"}


def is_tagged_released(s3_client, bucket: str, key: str) -> bool:
    """Return whether an S3 object has the ``released=true`` tag.

    Parameters
    ----------
    s3_client : botocore.client.S3
        The S3 client.
    bucket : str
        The bucket holding the object.
    key : str
        The object's key.

    Returns
    -------
    bool
        True if the object is tagged released.
    """
    tags = s3_client.get_object_tagging(Bucket=bucket, Key=key)["TagSet"]
    return RELEASED_TAG in tags


def tag_released(s3_client, bucket: str, key: str) -> bool:
    """Add the ``released=true`` tag to an S3 object, keeping its other tags.

    Parameters
    ----------
    s3_client : botocore.client.S3
        The S3 client.
    bucket : str
        The bucket holding the object.
    key : str
        The object's key.

    Returns
    -------
    bool
        True if the tag was added, False if the object already had it.
    """
    tags = s3_client.get_object_tagging(Bucket=bucket, Key=key)["TagSet"]
    if RELEASED_TAG in tags:
        return False
    tags = [tag for tag in tags if tag["Key"] != RELEASED_TAG["Key"]]
    tags.append(dict(RELEASED_TAG))
    s3_client.put_object_tagging(Bucket=bucket, Key=key, Tagging={"TagSet": tags})
    return True


def tag_all_released(
    s3_client, bucket: str, keys: Iterable[str], workers: int = 32
) -> tuple[list[str], dict[str, str]]:
    """Tag many S3 objects released, several at a time.

    Parameters
    ----------
    s3_client : botocore.client.S3
        The S3 client.
    bucket : str
        The bucket holding the objects.
    keys : Iterable[str]
        The objects' keys.
    workers : int, optional
        How many objects to tag at once.

    Returns
    -------
    tuple[list[str], dict[str, str]]
        The keys newly tagged, and ``{key: error}`` for every key that couldn't
        be tagged. Keys that were already tagged appear in neither.
    """
    tagged, failures = [], {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(tag_released, s3_client, bucket, key): key for key in keys
        }
        for future in as_completed(futures):
            key = futures[future]
            try:
                if future.result():
                    tagged.append(key)
            except Exception as error:
                failures[key] = str(error)
    tagged.sort()
    return tagged, failures
