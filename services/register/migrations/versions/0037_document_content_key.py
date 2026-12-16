"""One copy per company, by CONTENT: documents.content_key and documents.scan_print.

Release 401 (Dec 2026). The register kept one copy of the same BYTES; the same document
saved again, downloaded again as "(2)", or attached to a mail by one person and put in
Drive by another has different bytes. ``content_key`` fingerprints what the file says
(cell values, text) and ``scan_print`` keeps small page pictures of a scanned PDF (to
suggest look-alike scans to a person). Both are filled by the register itself: at
upload/ingest for new files, and by its background pass for files already on record.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("content_key", sa.String(80), nullable=True))
    op.add_column("documents", sa.Column("scan_print", sa.LargeBinary(), nullable=True))
    op.create_index("ix_documents_content", "documents", ["tenant_id", "entity_id", "content_key"])


def downgrade() -> None:
    op.drop_index("ix_documents_content", table_name="documents")
    op.drop_column("documents", "scan_print")
    op.drop_column("documents", "content_key")
