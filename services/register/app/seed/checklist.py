"""Default Data Register checklist template (Evam's standard document requirements).

Seeded per-tenant into ``document_checklist`` so a fresh Register renders the same
checklist ATLAS shows: 9 sections (Dec 2026), 35 slots, 17 of them required. Configurable afterwards
via ``/v1/document-checklist``. Idempotent: upserts on (tenant, applies_to, slot_key).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DocumentChecklistItem

# (section, section_order, slot_key, label, is_required)
DOCUMENT_CHECKLIST: list[tuple[str, int, str, str, bool]] = [
    # 1 — KYC & Constitutional
    ("KYC & Constitutional", 1, "coi", "Certificate of Incorporation", True),
    ("KYC & Constitutional", 1, "moa_aoa", "MOA & AOA", True),
    ("KYC & Constitutional", 1, "company_pan", "Company PAN", True),
    ("KYC & Constitutional", 1, "gst_registration", "GST Registration", True),
    ("KYC & Constitutional", 1, "shareholding_pattern", "Shareholding pattern", True),
    # 2 — Promoters & Management
    ("Promoters & Management", 2, "promoter_director_kyc", "Promoter / Director KYC", True),
    ("Promoters & Management", 2, "promoter_net_worth", "Promoter net worth statements", False),
    ("Promoters & Management", 2, "promoter_itr", "Promoter ITRs", False),
    ("Promoters & Management", 2, "promoter_cibil", "Promoter CIBIL / bureau", False),
    # 3 — Financials
    ("Financials", 3, "audited_financials", "Audited financials — last 3 FYs", True),
    ("Financials", 3, "provisional_financials", "Provisional financials — current FY", True),
    ("Financials", 3, "itr_acknowledgements", "ITR acknowledgements — 3 years", True),
    ("Financials", 3, "projections_cma", "Projections / CMA data", True),
    # 4 — Banking & Debt
    ("Banking & Debt", 4, "bank_statements", "Bank statements — 12 months", True),
    ("Banking & Debt", 4, "loan_sanction_letters", "Existing loan sanction letters", True),
    ("Banking & Debt", 4, "loan_outstanding_soa", "Loan outstanding / SOA", True),
    ("Banking & Debt", 4, "repayment_track_record", "Repayment track record", False),
    # 5 — Compliance & Bureau
    ("Compliance & Bureau", 5, "gst_returns", "GST returns — 12 months", True),
    ("Compliance & Bureau", 5, "cibil_consent", "CIBIL consent letter", True),
    ("Compliance & Bureau", 5, "statutory_dues", "Statutory dues confirmation", False),
    # 6 — Business & Project
    ("Business & Project", 6, "project_report_dpr", "Project report / DPR", True),
    ("Business & Project", 6, "ppa_offtake", "PPA / offtake agreement", False),
    ("Business & Project", 6, "land_documents", "Land documents", False),
    ("Business & Project", 6, "environmental_clearances", "Environmental clearances", False),
    ("Business & Project", 6, "work_orders", "Work orders / LOAs / POs", False),
    # 7 — Deal Documents
    ("Deal Documents", 7, "mandate_letter", "Mandate letter", True),
    ("Deal Documents", 7, "information_memorandum", "Information Memorandum", False),
    ("Deal Documents", 7, "term_sheet", "Term sheet", False),
    # 8 — Sanction, Agreements & Disbursement
    ("Sanction, Agreements & Disbursement", 8, "facility_sanction_letter", "Sanction letter (this facility)", False),
    ("Sanction, Agreements & Disbursement", 8, "facility_agreements", "Signed facility agreements", False),
    ("Sanction, Agreements & Disbursement", 8, "cp_cs_compliance", "CP / CS compliance", False),
    ("Sanction, Agreements & Disbursement", 8, "disbursement_proofs", "Disbursement proofs", False),
    # 9 — Monitoring & Collections
    ("Monitoring & Collections", 9, "stock_statements", "Stock statements", False),
    ("Monitoring & Collections", 9, "covenant_certificates", "Covenant / compliance certificates", False),
    ("Monitoring & Collections", 9, "collection_records", "Repayment / collection records", False),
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
