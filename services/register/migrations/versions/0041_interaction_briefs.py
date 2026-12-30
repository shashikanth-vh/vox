"""interaction_briefs: one short account of everything logged against a company.

A company's timeline holds every e-mail, call and VOX conversation; the brief says where
things stand across all of them. PULSE writes it with Sarvam when somebody asks; the
Register keeps one row per company with what it covers, so the screen can say "written
30 Dec from 104 entries, 2 since".

Revision ID: 0041
Revises: 0040
"""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS interaction_briefs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            entity_id UUID NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            brief JSONB,
            covers INTEGER NOT NULL DEFAULT 0,
            fingerprint VARCHAR(80),
            written_at TIMESTAMPTZ,
            engine VARCHAR(80),
            wanted_at TIMESTAMPTZ,
            wanted_by VARCHAR(120),
            error TEXT,
            tenant_id UUID NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by VARCHAR(120),
            updated_by VARCHAR(120),
            deleted_at TIMESTAMPTZ,
            CONSTRAINT uq_interaction_briefs_entity UNIQUE (tenant_id, entity_id)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_interaction_briefs_tenant_id ON interaction_briefs (tenant_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_interaction_briefs_entity_id ON interaction_briefs (entity_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_interaction_briefs_wanted_at ON interaction_briefs (wanted_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_interaction_briefs_deleted_at ON interaction_briefs (deleted_at)")
    # Tenant isolation, the register's standing posture for every table (0033's form).
    op.execute("ALTER TABLE interaction_briefs ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE interaction_briefs FORCE ROW LEVEL SECURITY;")
    op.execute("""
        CREATE POLICY interaction_briefs_tenant_isolation ON interaction_briefs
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
    op.execute("DROP TABLE IF EXISTS interaction_briefs")
