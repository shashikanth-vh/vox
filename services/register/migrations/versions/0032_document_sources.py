"""Where each document came from — and the index that keeps one copy per company.

Two readers now feed the Data Register besides a person's upload: the mailbox
reader (attachments of a company's conversations) and the Drive reader (each
analyst's folder per customer). The same file arrives many times — one PDF in
five mailboxes, the same statement emailed AND saved to Drive — and the register
keeps ONE document. ``document_sources`` records every place it was seen:

* ``(tenant_id, kind, source_ref)`` is unique — the same source item (one
  attachment of one message, one revision of one Drive file) is filed once, however
  many times a reader meets it;
* ``item_key`` ties the revisions of one source item together (``drive:<fileId>``),
  so an edited Drive file becomes a new VERSION of its document, not a second one;
* the documents' ``(tenant_id, entity_id, checksum)`` index is how the register
  finds the same bytes from another source and links to it instead of copying.

Revision ID: 0032
Revises: 0031
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS document_sources (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            entity_id UUID,
            kind VARCHAR(10) NOT NULL,
            source_ref VARCHAR(300) NOT NULL,
            item_key VARCHAR(300),
            account VARCHAR(200),
            name VARCHAR(300),
            outcome VARCHAR(12) NOT NULL,
            meta JSONB,
            seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT document_sources_tenant_ref UNIQUE (tenant_id, kind, source_ref)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_document_sources_item "
               "ON document_sources (tenant_id, item_key)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_document_sources_document "
               "ON document_sources (document_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_documents_entity_checksum "
               "ON documents (tenant_id, entity_id, checksum)")
    # Tenant isolation, the register's standing posture for every table.
    op.execute("ALTER TABLE document_sources ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE document_sources FORCE ROW LEVEL SECURITY;")
    op.execute("""
        CREATE POLICY document_sources_tenant_isolation ON document_sources
        USING (
            current_setting('app.current_tenant', true) IS NULL
            OR tenant_id = current_setting('app.current_tenant', true)::uuid
        )
        WITH CHECK (
            current_setting('app.current_tenant', true) IS NULL
            OR tenant_id = current_setting('app.current_tenant', true)::uuid
        )
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_documents_entity_checksum")
    op.execute("DROP TABLE IF EXISTS document_sources")
