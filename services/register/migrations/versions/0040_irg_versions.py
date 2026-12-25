"""irg_versions: each IRG run kept, with what it was built from.

The IRG is kept up to date over time (new files, news, stage moves), so each finished
grade is stored against its company with a manifest of its inputs; the orchestrator
compares the current inputs with the last manifest to say what changed and whether a
regrade is due. Append-only: the API offers no update or delete.

Revision ID: 0040
Revises: 0039
"""

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS irg_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            entity_id UUID NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            company VARCHAR(300) NOT NULL,
            version_no INTEGER NOT NULL,
            rating VARCHAR(40),
            score NUMERIC(6, 2),
            confidence_pct NUMERIC(6, 2),
            action VARCHAR(300),
            pillars JSONB,
            report_md TEXT,
            qa JSONB,
            manifest JSONB NOT NULL,
            fingerprint VARCHAR(64),
            tenant_id UUID NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by VARCHAR(120),
            updated_by VARCHAR(120),
            deleted_at TIMESTAMPTZ
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_irg_versions_tenant_id ON irg_versions (tenant_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_irg_versions_entity_id ON irg_versions (entity_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_irg_versions_tenant_entity "
               "ON irg_versions (tenant_id, entity_id, version_no)")
    # Tenant isolation, the register's standing posture for every table (0033's form).
    op.execute("ALTER TABLE irg_versions ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE irg_versions FORCE ROW LEVEL SECURITY;")
    op.execute("""
        CREATE POLICY irg_versions_tenant_isolation ON irg_versions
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
    op.execute("DROP TABLE IF EXISTS irg_versions")
