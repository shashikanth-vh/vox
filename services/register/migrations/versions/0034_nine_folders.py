"""The nine Data Register folders (Dec 2026).

The six existing section CODES keep their meaning (kyc, fin, bank, comp, proj, deal),
so every document filed before stays where it was; three folders are added
(prom — Promoters & Management, sanc_disb — Sanction, Agreements & Disbursement,
monitor — Monitoring & Collections), "Project & Technical" is now "Business & Project",
and the promoters' KYC slot moves from KYC to Promoters — with its files.

Nothing is deleted. The required items are the same 17; the new items are optional.
"""

from __future__ import annotations

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

ORDER = [("KYC & Constitutional", 1), ("Promoters & Management", 2), ("Financials", 3),
         ("Banking & Debt", 4), ("Compliance & Bureau", 5), ("Business & Project", 6),
         ("Deal Documents", 7), ("Sanction, Agreements & Disbursement", 8),
         ("Monitoring & Collections", 9)]

NEW_ITEMS = [  # (section, slot_key, label, sort_order) — all optional
    ("Promoters & Management", "promoter_net_worth", "Promoter net worth statements", 101),
    ("Promoters & Management", "promoter_itr", "Promoter ITRs", 102),
    ("Promoters & Management", "promoter_cibil", "Promoter CIBIL / bureau", 103),
    ("Business & Project", "work_orders", "Work orders / LOAs / POs", 104),
    ("Sanction, Agreements & Disbursement", "facility_sanction_letter", "Sanction letter (this facility)", 105),
    ("Sanction, Agreements & Disbursement", "facility_agreements", "Signed facility agreements", 106),
    ("Sanction, Agreements & Disbursement", "cp_cs_compliance", "CP / CS compliance", 107),
    ("Sanction, Agreements & Disbursement", "disbursement_proofs", "Disbursement proofs", 108),
    ("Monitoring & Collections", "stock_statements", "Stock statements", 109),
    ("Monitoring & Collections", "covenant_certificates", "Covenant / compliance certificates", 110),
    ("Monitoring & Collections", "collection_records", "Repayment / collection records", 111),
]


def upgrade() -> None:
    # 1. the checklist template (per tenant)
    op.execute("UPDATE document_checklist SET section = 'Business & Project' "
               "WHERE section = 'Project & Technical'")
    op.execute("UPDATE document_checklist SET section = 'Promoters & Management' "
               "WHERE slot_key = 'promoter_director_kyc' AND section = 'KYC & Constitutional'")
    for name, order in ORDER:
        op.execute(f"UPDATE document_checklist SET section_order = {order} WHERE section = '{name}'")
    order = dict(ORDER)
    for section, slot, label, sort in NEW_ITEMS:
        op.execute(f"""
            INSERT INTO document_checklist (tenant_id, applies_to, section, section_order, slot_key,
                                            label, is_required, sort_order, created_by, updated_by)
            SELECT t.id, '*', '{section}', {order[section]}, '{slot}', '{label}', false, {sort},
                   'migration 0034', 'migration 0034'
              FROM tenants t
            ON CONFLICT (tenant_id, applies_to, slot_key) DO NOTHING
        """)
    # 2. the documents: the promoters' KYC files follow their slot (the Data Register
    #    shows a file under its section; the slot now lives under Promoters)
    op.execute("""
        UPDATE documents SET section = 'prom'
         WHERE section = 'kyc' AND split_part(slot_key, '~', 1) = 'dirkyc'
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE documents SET section = 'kyc'
         WHERE section = 'prom' AND split_part(slot_key, '~', 1) = 'dirkyc'
    """)
    op.execute("DELETE FROM document_checklist WHERE created_by = 'migration 0034'")
    op.execute("UPDATE document_checklist SET section = 'KYC & Constitutional' "
               "WHERE slot_key = 'promoter_director_kyc'")
    op.execute("UPDATE document_checklist SET section = 'Project & Technical' "
               "WHERE section = 'Business & Project'")
    for name, order in [("KYC & Constitutional", 1), ("Financials", 2), ("Banking & Debt", 3),
                        ("Compliance & Bureau", 4), ("Project & Technical", 5), ("Deal Documents", 6)]:
        op.execute(f"UPDATE document_checklist SET section_order = {order} WHERE section = '{name}'")
