"""document_sources: the tenant policy reads an empty setting as "no tenant bound".

0032 compared ``current_setting('app.current_tenant', true)`` as it stands. On a
pooled connection that once held a transaction-local value the setting reads as ''
(not NULL), and ``''::uuid`` raises — so under a non-superuser role (Helm) a read of
document_sources on such a connection failed. 0026 repaired the same form on the
enquiry tables; this does it here, in the same words.

Numbered 0033 on develop; renumbered 0039 when merged into fixes406, whose own
0033 to 0038 came first. It only replaces a policy, so it is safe to run again.

Revision ID: 0039
Revises: 0038
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS document_sources_tenant_isolation ON document_sources")
    op.execute("""
        CREATE POLICY document_sources_tenant_isolation ON document_sources
        USING (
            NULLIF(current_setting('app.current_tenant', true), '') IS NULL
            OR tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid
        )
        WITH CHECK (
            NULLIF(current_setting('app.current_tenant', true), '') IS NULL
            OR tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid
        )
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS document_sources_tenant_isolation ON document_sources")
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
