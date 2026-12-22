"""add_file_coverage_and_provenance.

Adds the nominal time coverage (nominal_coverage_start, nominal_coverage_end) and the provenance
(dependency_file, dependency_hash) of each science, quicklook and ancillary file.
All four columns are nullable and are not part of any file's identity.

Revision ID: 6d2d14fb0603
Revises: 506d1fdc3fbf
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6d2d14fb0603"
down_revision: str | Sequence[str] | None = "506d1fdc3fbf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Release files share AncillaryFileBase but don't get these columns.
TABLES = ("science_files", "quicklook_files", "ancillary_files")


def upgrade() -> None:
    """Upgrade schema."""
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("nominal_coverage_start", sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(
            table,
            sa.Column("nominal_coverage_end", sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(table, sa.Column("dependency_file", sa.String(), nullable=True))
        op.add_column(
            table, sa.Column("dependency_hash", sa.String(length=8), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in TABLES:
        op.drop_column(table, "dependency_hash")
        op.drop_column(table, "dependency_file")
        op.drop_column(table, "nominal_coverage_end")
        op.drop_column(table, "nominal_coverage_start")
