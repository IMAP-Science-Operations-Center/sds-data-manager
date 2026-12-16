"""Reprocessing helpers shared by the proxy lambda and Dagster."""

from imap_data_access import VALID_DATALEVELS, VALID_INSTRUMENTS

# Filter out instruments that are not valid for reprocessing.
invalid_reprocessing_instruments = ["ialirt", "l1const"]
VALID_REPROCESSING_INSTRUMENTS = [
    inst for inst in VALID_INSTRUMENTS if inst not in invalid_reprocessing_instruments
]


def validate_reprocess_params(
    instrument: str | None,
    data_level: str | None,
    descriptor: str | None,
    start_date: str | None,
    end_date: str | None,
) -> str | None:
    """Validate reprocessing parameters."""
    errors = []
    if not instrument:
        errors.append("Missing 'instrument' parameter.")
    elif instrument not in VALID_REPROCESSING_INSTRUMENTS:
        errors.append(f"'{instrument}' is not a valid instrument.")
    if not start_date:
        errors.append("Missing 'start_date' parameter.")
    if not end_date:
        errors.append("Missing 'end_date' parameter.")
    if bool(data_level) != bool(descriptor):
        errors.append(
            "Both data_level and descriptor must be provided or both omitted."
        )
    if data_level and data_level not in VALID_DATALEVELS:
        errors.append(f"'{data_level}' is not a valid data level.")
    return "\n".join(errors) if errors else None
