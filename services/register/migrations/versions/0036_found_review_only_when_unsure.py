"""Review only where PRISM is unsure: team-Drive files are on file, even unsorted.

Data only (Dec 2026). Release 390 left a file from a company's own Drive folder waiting
for review when PRISM could not tell which of the 13 folders it belongs in. The team
filed it in that company's folder, so it is the team's filing: on file, in "From Drive"
(it can still be accepted, moved or rejected). This marks the ones filed since release
383 the way 0033 marked the ones before (``meta.review = "team-drive"``), tagged so the
downgrade takes back only these. A person's own uploads need no data change: from this
release they are not counted as waiting for review at all (only found documents are).
"""

from __future__ import annotations

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE documents d
           SET meta = coalesce(d.meta, '{}'::jsonb)
                      || '{"review": "team-drive", "review_set_by": "0036"}'::jsonb
         WHERE d.deleted_at IS NULL
           AND d.status IN ('On File', 'Pending')
           AND coalesce(d.meta->>'review', '') = ''
           AND EXISTS (SELECT 1 FROM document_sources s
                        WHERE s.document_id = d.id AND s.kind = 'drive'
                          AND s.meta ? 'path' AND NOT (s.meta ? 'via'))
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE documents SET meta = meta - 'review' - 'review_set_by'
         WHERE meta->>'review_set_by' = '0036'
    """)
