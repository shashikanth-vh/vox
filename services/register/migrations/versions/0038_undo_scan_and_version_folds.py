"""Put back what PRISM folded as "the same scan" or "an older version" (Dec 2026).

Releases 403–404 put away two kinds of files on PRISM's own say: scans whose page
pictures matched (compared on a picture EMBEDDED in the PDF — a logo or watermark that
statements and ITR acknowledgements share — so different months and different people
matched), and older versions of a same-name file (whose content differs). Neither is a
duplicate: only a file with the same content is. This puts every such fold made by PRISM
back as it was (a person's own "keep this one" stays) and tags it, so the corrected pass
of release 405 — pages drawn as they look, and the numbers read off them — can decide
again. Files with the same content (``how`` content / bytes) are left folded.

Data only. The downgrade does not fold them again (that would hide files whose content
differs); it removes the tag.
"""

from __future__ import annotations

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE documents
           SET status = coalesce(nullif(meta->'duplicate'->>'was', ''), 'On File'),
               superseded_by = NULL,
               meta = (meta - 'duplicate')
                      || jsonb_build_object('unfolded_by', '0038',
                                            'unfolded_was', meta->'duplicate')
         WHERE deleted_at IS NULL
           AND status = 'Superseded'
           AND meta->'duplicate'->>'by' = 'PRISM'
           AND meta->'duplicate'->>'how' IN ('same scan', 'older version')
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE documents SET meta = meta - 'unfolded_by' - 'unfolded_was'
         WHERE meta->>'unfolded_by' = '0038'
    """)
