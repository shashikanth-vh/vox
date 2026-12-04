"""Kannan's thirteen Data Register folders (adopted 4 Dec 2026).

Runs after 0034 (the nine folders) and works from whatever 0033 or 0034 left, by
slot_key, never by an old section name alone. Codes that keep their meaning keep their
code; three folders are new (ops, work, cam) and two more (corr, meet) hold what fits
nowhere else and meeting records. "Compliance & Bureau" (comp) is retired — Kannan has
no such folder — and its files move with their checklist rows:

* GST returns, statutory dues, TDS and other tax papers → 04 Financial Statements & Tax
* CIBIL consent and the company's bureau reports → 05 Banking & Existing Borrowings
* ROC / MCA / PAS filings → 01 Company KYC & Corporate Documents
* work orders → 03 Business & Operations

Nothing is deleted. The 17 required items are the same 17; every new item is optional.
"""

from __future__ import annotations

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

SECTIONS = [  # (order, name)
    (1, "Company KYC & Corporate Documents"), (2, "Promoters & Management"),
    (3, "Business & Operations"), (4, "Financial Statements & Tax"),
    (5, "Banking & Existing Borrowings"), (6, "Projects, Assets & Security"),
    (7, "Funding Requests & Transactions"), (8, "Analyst Workings"),
    (9, "Credit Appraisal & Approvals"), (10, "Sanctions, Agreements & Disbursements"),
    (11, "Monitoring & Collections"), (12, "General Correspondence & Clarifications"),
    (13, "Meetings & Meeting Records"),
]
ORDER = {name: n for n, name in SECTIONS}

# every checklist slot the template has ever had → its folder now
SLOTS = {
    "Company KYC & Corporate Documents": ["coi", "moa_aoa", "company_pan", "gst_registration",
                                          "shareholding_pattern"],
    "Promoters & Management": ["promoter_director_kyc", "promoter_net_worth", "promoter_itr",
                               "promoter_cibil"],
    "Business & Operations": ["work_orders"],
    "Financial Statements & Tax": ["audited_financials", "provisional_financials",
                                   "itr_acknowledgements", "projections_cma", "gst_returns",
                                   "statutory_dues"],
    "Banking & Existing Borrowings": ["bank_statements", "loan_sanction_letters",
                                      "loan_outstanding_soa", "repayment_track_record",
                                      "cibil_consent"],
    "Projects, Assets & Security": ["project_report_dpr", "ppa_offtake", "land_documents",
                                    "environmental_clearances"],
    "Funding Requests & Transactions": ["mandate_letter", "information_memorandum", "term_sheet"],
    "Sanctions, Agreements & Disbursements": ["facility_sanction_letter", "facility_agreements",
                                              "cp_cs_compliance", "disbursement_proofs"],
    "Monitoring & Collections": ["stock_statements", "covenant_certificates", "collection_records"],
}

NEW_ITEMS = [  # (section, slot_key, label, sort_order) — all optional
    ("Business & Operations", "company_profile", "Company profile / deck", 201),
    ("Business & Operations", "top_customers", "Customers and order book", 202),
    ("Projects, Assets & Security", "security_documents", "Security documents / valuations", 203),
    ("Analyst Workings", "financial_spreads", "Spreads / financial model", 204),
    ("Analyst Workings", "bank_statement_analysis", "Bank statement analysis", 205),
    ("Analyst Workings", "gst_analysis", "GST analysis", 206),
    ("Credit Appraisal & Approvals", "cam_document", "CAM", 207),
    ("Credit Appraisal & Approvals", "credit_queries", "Credit queries and responses", 208),
    ("Credit Appraisal & Approvals", "credit_approvals", "Credit approvals", 209),
]

# The Data Register (UI) stores a document's folder as a short code and its checklist
# slot by the UI's own keys. Files on a moved slot move with it; a person's other files
# in the retired "comp" folder go where their names say.
DOC_MOVES = [
    ("fin", "comp", ["gstr", "stat"]),
    ("bank", "comp", ["cibc"]),
    ("ops", "proj", ["orders"]),
]


def upgrade() -> None:
    for section, slots in SLOTS.items():
        keys = ", ".join(f"'{k}'" for k in slots)
        op.execute(f"UPDATE document_checklist SET section = '{section}', section_order = {ORDER[section]} "
                   f"WHERE slot_key IN ({keys})")
    for section, slot, label, sort in NEW_ITEMS:
        op.execute(f"""
            INSERT INTO document_checklist (tenant_id, applies_to, section, section_order, slot_key,
                                            label, is_required, sort_order, created_by, updated_by)
            SELECT t.id, '*', '{section}', {ORDER[section]}, '{slot}', '{label}', false, {sort},
                   'migration 0035', 'migration 0035'
              FROM tenants t
            ON CONFLICT (tenant_id, applies_to, slot_key) DO NOTHING
        """)
    for to, frm, slots in DOC_MOVES:
        keys = ", ".join(f"'{k}'" for k in slots)
        op.execute(f"UPDATE documents SET section = '{to}' "
                   f"WHERE section = '{frm}' AND split_part(slot_key, '~', 1) IN ({keys})")
    # anything else still in the retired folder: bureau → banking, ROC/MCA → KYC, else tax
    op.execute("""
        UPDATE documents SET section = CASE
            WHEN coalesce(original_filename, '') || ' ' || coalesce(title, '')
                 ~* '(cibil|crif|bureau|experian|equifax)' THEN 'bank'
            WHEN coalesce(original_filename, '') || ' ' || coalesce(title, '')
                 ~* '(roc|mca|pas.?3|pas filing)' THEN 'kyc'
            ELSE 'fin' END
         WHERE section = 'comp'
    """)


def downgrade() -> None:
    # Back to the nine folders of 0034 (the retired comp folder comes back for its slots).
    op.execute("UPDATE documents SET section = 'comp' "
               "WHERE section = 'fin' AND split_part(slot_key, '~', 1) IN ('gstr', 'stat')")
    op.execute("UPDATE documents SET section = 'comp' "
               "WHERE section = 'bank' AND split_part(slot_key, '~', 1) = 'cibc'")
    op.execute("UPDATE documents SET section = 'proj' "
               "WHERE section = 'ops' AND split_part(slot_key, '~', 1) = 'orders'")
    op.execute("DELETE FROM document_checklist WHERE created_by = 'migration 0035'")
    nine = {
        "KYC & Constitutional": (1, SLOTS["Company KYC & Corporate Documents"]),
        "Promoters & Management": (2, SLOTS["Promoters & Management"]),
        "Financials": (3, ["audited_financials", "provisional_financials", "itr_acknowledgements",
                           "projections_cma"]),
        "Banking & Debt": (4, ["bank_statements", "loan_sanction_letters", "loan_outstanding_soa",
                               "repayment_track_record"]),
        "Compliance & Bureau": (5, ["gst_returns", "cibil_consent", "statutory_dues"]),
        "Business & Project": (6, SLOTS["Projects, Assets & Security"] + ["work_orders"]),
        "Deal Documents": (7, SLOTS["Funding Requests & Transactions"]),
        "Sanction, Agreements & Disbursement": (8, SLOTS["Sanctions, Agreements & Disbursements"]),
        "Monitoring & Collections": (9, SLOTS["Monitoring & Collections"]),
    }
    for section, (order, slots) in nine.items():
        keys = ", ".join(f"'{k}'" for k in slots)
        op.execute(f"UPDATE document_checklist SET section = '{section}', section_order = {order} "
                   f"WHERE slot_key IN ({keys})")
