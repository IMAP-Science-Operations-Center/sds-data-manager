"""Define lambda to support the pointing table API.

The pointing table has one row per pointing, keyed by the number of the
repointing maneuver that starts it. The SPICE indexer fills it in from the
repoint files.
"""

import datetime
import json
import logging

from ..database import database as db
from ..database.models import PointingTable
from .utils import utc_isoformat

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def lambda_handler(event, context):
    """Return the pointing table row for one repoint number.

    The only query parameter is ``repoint_id``, the number in ``repoint00100``
    in file names. For example, ``/pointing-table?repoint_id=100`` returns::

        {
            "pointing_id": 100,
            "pointing_start_utc": "2026-02-10T12:15:00+00:00",
            "pointing_end_utc": "2026-02-11T12:15:00+00:00",
            "repoint_start_utc": "2026-02-11T12:00:00+00:00",
            "repoint_end_utc": "2026-02-11T12:15:00+00:00"
        }

    The pointing runs from the end of maneuver ``repoint_id`` to the end of the
    next maneuver. ``repoint_start_utc`` and ``repoint_end_utc`` are the times
    of that next maneuver, the one that ends the pointing, not of maneuver
    ``repoint_id``. Times are ISO 8601 in UTC, or null if the table doesn't
    have them yet: the latest pointing only has its start until a repoint file
    lists the next maneuver.

    Parameters
    ----------
    event : dict
        The API Gateway event, with the query parameters in
        ``queryStringParameters``.
    context : LambdaContext
        The Lambda context. Unused.

    Returns
    -------
    dict
        A 200 response with the row; a 400 response if ``repoint_id`` is
        missing or isn't an integer, or another parameter is given; or a 404
        response if the pointing table doesn't have that repoint number.
    """
    query_params = event.get("queryStringParameters") or {}
    logger.info(f"Pointing table query: {query_params}")

    for param in query_params:
        if param != "repoint_id":
            return _response(
                400,
                f"{param} is not a valid query parameter. "
                "The only valid query parameter is repoint_id.",
            )
    if "repoint_id" not in query_params:
        return _response(400, "Missing required query parameter repoint_id.")
    try:
        repoint_id = int(query_params["repoint_id"])
    except ValueError:
        return _response(
            400,
            f"Invalid value for repoint_id: {query_params['repoint_id']}. "
            "It must be an integer.",
        )

    with db.Session() as session:
        pointing = session.get(PointingTable, repoint_id)
        if pointing is None:
            return _response(404, f"No pointing found for repoint_id {repoint_id}.")
        row = {
            "pointing_id": pointing.pointing_id,
            "pointing_start_utc": _utc_or_none(pointing.pointing_start_utc),
            "pointing_end_utc": _utc_or_none(pointing.pointing_end_utc),
            "repoint_start_utc": _utc_or_none(pointing.repoint_start_utc),
            "repoint_end_utc": _utc_or_none(pointing.repoint_end_utc),
        }
    return _response(200, row)


def _utc_or_none(value: datetime.datetime | None) -> str | None:
    """Return a datetime as an ISO 8601 string in UTC, or None if it's None."""
    return None if value is None else utc_isoformat(value)


def _response(status_code: int, body) -> dict:
    """Return an API Gateway response with a JSON body."""
    return {"statusCode": status_code, "body": json.dumps(body)}
