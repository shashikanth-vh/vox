"""Default Data Register checklist template (Evam's standard document requirements).

Seeded per-tenant into ``document_checklist`` so a fresh Register renders the same
checklist ATLAS shows: Kannan's 13 folders (Dec 2026; 11 with checklist rows), 44 slots, 17 required.
Configurable afterwards via ``/v1/document-checklist``. Idempotent: upserts on (tenant, applies_to, slot_key).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DocumentChecklistItem

# (section, section_order, slot_key, label, is_required)
DOCUMENT_CHECKLIST: list[tuple[str, int, str, str, bool]] = [
    # 01 — Company KYC & Corporate Documents
    ("Company KYC & Corporate Documents", 1, "coi", "Certificate of Incorporation", True),
    ("Company KYC & Corporate Documents", 1, "moa_aoa", "MOA & AOA", True),
    ("Company KYC & Corporate Documents", 1, "company_pan", "Company PAN", True),
    ("Company KYC & Corporate Documents", 1, "gst_registration", "GST Registration", True),
    ("Company KYC & Corporate Documents", 1, "shareholding_pattern", "Shareholding pattern", True),
    # 02 — Promoters & Management
    ("Promoters & Management", 2, "promoter_director_kyc", "Promoter / Director KYC", True),
    ("Promoters & Management", 2, "promoter_net_worth", "Promoter net worth statements", False),
    ("Promoters & Management", 2, "promoter_itr", "Promoter ITRs", False),
    ("Promoters & Management", 2, "promoter_cibil", "Promoter CIBIL / bureau", False),
    # 03 — Business & Operations
    ("Business & Operations", 3, "company_profile", "Company profile / deck", False),
    ("Business & Operations", 3, "top_customers", "Customers and order book", False),
    ("Business & Operations", 3, "work_orders", "Work orders / LOAs / POs", False),
    # 04 — Financial Statements & Tax
    ("Financial Statements & Tax", 4, "audited_financials", "Audited financials — last 3 FYs", True),
    ("Financial Statements & Tax", 4, "provisional_financials", "Provisional financials — current FY", True),
    ("Financial Statements & Tax", 4, "itr_acknowledgements", "ITR acknowledgements — 3 years", True),
    ("Financial Statements & Tax", 4, "projections_cma", "Projections / CMA data", True),
    ("Financial Statements & Tax", 4, "gst_returns", "GST returns — 12 months", True),
    ("Financial Statements & Tax", 4, "statutory_dues", "Statutory dues confirmation", False),
    # 05 — Banking & Existing Borrowings
    ("Banking & Existing Borrowings", 5, "bank_statements", "Bank statements — 12 months", True),
    ("Banking & Existing Borrowings", 5, "loan_sanction_letters", "Existing loan sanction letters", True),
    ("Banking & Existing Borrowings", 5, "loan_outstanding_soa", "Loan outstanding / SOA", True),
    ("Banking & Existing Borrowings", 5, "cibil_consent", "CIBIL consent letter", True),
    ("Banking & Existing Borrowings", 5, "repayment_track_record", "Repayment track record", False),
    # 06 — Projects, Assets & Security
    ("Projects, Assets & Security", 6, "project_report_dpr", "Project report / DPR", True),
    ("Projects, Assets & Security", 6, "ppa_offtake", "PPA / offtake agreement", False),
    ("Projects, Assets & Security", 6, "land_documents", "Land documents", False),
    ("Projects, Assets & Security", 6, "environmental_clearances", "Environmental clearances", False),
    ("Projects, Assets & Security", 6, "security_documents", "Security documents / valuations", False),
    # 07 — Funding Requests & Transactions
    ("Funding Requests & Transactions", 7, "mandate_letter", "Mandate letter", True),
    ("Funding Requests & Transactions", 7, "information_memorandum", "Information Memorandum", False),
    ("Funding Requests & Transactions", 7, "term_sheet", "Term sheet", False),
    # 08 — Analyst Workings
    ("Analyst Workings", 8, "financial_spreads", "Spreads / financial model", False),
    ("Analyst Workings", 8, "bank_statement_analysis", "Bank statement analysis", False),
    ("Analyst Workings", 8, "gst_analysis", "GST analysis", False),
    # 09 — Credit Appraisal & Approvals
    ("Credit Appraisal & Approvals", 9, "cam_document", "CAM", False),
    ("Credit Appraisal & Approvals", 9, "credit_queries", "Credit queries and responses", False),
    ("Credit Appraisal & Approvals", 9, "credit_approvals", "Credit approvals", False),
    # 10 — Sanctions, Agreements & Disbursements
    ("Sanctions, Agreements & Disbursements", 10, "facility_sanction_letter",
     "Sanction letter (this facility)", False),
    ("Sanctions, Agreements & Disbursements", 10, "facility_agreements", "Signed facility agreements", False),
    ("Sanctions, Agreements & Disbursements", 10, "cp_cs_compliance", "CP / CS compliance", False),
    ("Sanctions, Agreements & Disbursements", 10, "disbursement_proofs", "Disbursement proofs", False),
    # 11 — Monitoring & Collections
    ("Monitoring & Collections", 11, "stock_statements", "Stock statements", False),
    ("Monitoring & Collections", 11, "covenant_certificates", "Covenant / compliance certificates", False),
    ("Monitoring & Collections", 11, "collection_records", "Repayment / collection records", False),
    # 12 — General Correspondence & Clarifications, 13 — Meetings & Meeting Records: no checklist rows
]


async def seed_document_checklist(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    """Insert any missing default checklist items for this tenant. Returns how many added."""
    existing = {
        key
        for (key,) in (
            await session.execute(
                select(DocumentChecklistItem.slot_key).where(
                    DocumentChecklistItem.tenant_id == tenant_id,
                    DocumentChecklistItem.applies_to == "*",
                )
            )
        ).all()
    }
    added = 0
    for sort_order, (section, section_order, slot_key, label, required) in enumerate(
        DOCUMENT_CHECKLIST
    ):
        if slot_key in existing:
            continue
        session.add(
            DocumentChecklistItem(
                tenant_id=tenant_id, applies_to="*", section=section,
                section_order=section_order, slot_key=slot_key, label=label,
                is_required=required, sort_order=sort_order,
                created_by="seed", updated_by="seed",
            )
        )
        added += 1
    await session.flush()
    return added
