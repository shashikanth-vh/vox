"""Documents filed from the team's own Drive folders do not wait for review.

Data only. A file a person put in a customer folder of the team's Drive (Progressed
Deals, Client and related…) is the team's own filing: it stays *On File* and can still
be accepted or rejected, but it is marked ``meta.review = "team-drive"`` so it is not
counted as *Needs review*. Files from outside parties (e-mail attachments, Drive links
in e-mails) keep waiting for a person. This marks the ones filed before release 383.
"""

from __future__ import annotations

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE documents d
           SET meta = jsonb_set(coalesce(d.meta, '{}'::jsonb), '{review}', '"team-drive"'::jsonb)
         WHERE d.deleted_at IS NULL
           AND d.status IN ('On File', 'Pending')
           AND coalesce(d.meta->>'review', '') = ''
           AND EXISTS (SELECT 1 FROM document_sources s
                        WHERE s.document_id = d.id AND s.kind = 'drive'
                          AND s.meta ? 'path' AND NOT (s.meta ? 'via'))
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE documents SET meta = meta - 'review'
         WHERE meta->>'review' = 'team-drive'
    """)
