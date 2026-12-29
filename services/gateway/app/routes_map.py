"""Route → operation map: which RBAC operation each Register route exercises.

The binary gate looks an incoming (method, path) up here and checks the user's cached
access for that operation — NONE is rejected at the gateway, FULL/SCOPED forward with a
decision header. A route NOT in this map forwards with identity headers but no decision;
the Register then applies its own checks (scoped write enforcement, delete gate, and the
authority checks on assignments/requests). Grow this map as routes are classified —
unmapped is safe (enforced downstream), mapped is fast (rejected at the door).
"""

from __future__ import annotations

import re

# (HTTP method, compiled path regex) → operation key from the matrix.
_RAW: list[tuple[str, str, str]] = [
    # Deletes — documents FIRST: removing a file from the Data Register is desk
    # housekeeping under upload_remove_documents (the Register adds the Verified
    # guard), not the Admin-only row purge. Without this carve-out the blanket
    # rule below stopped a Management remove at the door and the Register's own
    # delete gate never saw the request.
    ("DELETE", r"^/v1/documents/[^/]+$", "upload_remove_documents"),
    # Deletes — any other resource ("Delete a row — IRREVERSIBLE — Admin ONLY").
    ("DELETE", r"^/v1/(?!users|assignments|requests|documents)[^/]+/[^/]+$", "delete_row"),
    # Leads.
    ("POST",   r"^/v1/leads$", "add_lead"),
    ("PATCH",  r"^/v1/leads/[^/]+$", "edit_lead"),
    # Deals.
    ("PATCH",  r"^/v1/deals/[^/]+$", "edit_deal_profile"),
    # Lines.
    ("PATCH",  r"^/v1/lending/[^/]+$", "edit_lending_line"),
    ("PATCH",  r"^/v1/syndication/[^/]+$", "edit_syndication_line"),
    ("PATCH",  r"^/v1/asset-monetisation/[^/]+$", "edit_am_record"),
    ("POST",   r"^/v1/syndication/[^/]+/lenders$", "add_lender_to_mandate"),
    # Prospects (the curated market universe). Import and manual create are
    # curated-data territory; a row PATCH is the desk verb; promotion creates a
    # Lead so the lead gate decides. DELETE rides the blanket delete_row rule.
    ("POST",   r"^/v1/prospects/import$", "manage_prospects"),
    ("POST",   r"^/v1/prospects$", "manage_prospects"),
    ("PATCH",  r"^/v1/prospects/[^/]+$", "work_prospect"),
    ("POST",   r"^/v1/prospects/[^/]+/create-lead$", "add_lead"),
    # Interactions (timeline + nested).
    ("POST",   r"^/v1/interactions$", "log_interaction"),
    ("POST",   r"^/v1/[^/]+/[^/]+/interactions$", "log_interaction"),
    # Documents (Data Register uploads).
    ("POST",   r"^/v1/documents(/upload)?$", "upload_remove_documents"),
    ("POST",   r"^/v1/[^/]+/[^/]+/documents(/upload)?$", "upload_remove_documents"),
    # Tools → Review queue → Duplicates (release 401): keeping one copy, "not the same", putting a copy
    # back and "Check now" are document writes.
    ("POST",   r"^/v1/documents/duplicates/(keep|not-same|check)$", "upload_remove_documents"),
    ("POST",   r"^/v1/documents/[^/]+/unfold$", "upload_remove_documents"),
    # Release 410: putting back the name a file came with.
    ("POST",   r"^/v1/documents/[^/]+/restore-name$", "upload_remove_documents"),
    # Release 414: an Admin moves a document to another folder (the Register checks Admin).
    ("POST",   r"^/v1/documents/[^/]+/move$", "upload_remove_documents"),
    # Request → approve flow.
    ("POST",   r"^/v1/requests$", "request_stage_change"),
    ("POST",   r"^/v1/requests/[^/]+/(approve|reject)$", "approve_stage_change"),
    # Exports.
    ("GET",    r"^/v1/export/.*$", "export_csv"),

    # ---- Capability routes on the FRONTED services (prefix included, since the gate runs
    # before the gateway strips the prefix). The binary gate rejects NONE at the door; each
    # backend still enforces its own final authorization (defence in depth). --------------
    # VocX — field touchpoint capture is an interaction write.
    ("POST",   r"^/vocx/v1/touchpoints$", "log_interaction"),
    # VOX conversations (the spec build) — recording, consenting, editing and approving
    # a conversation are all interaction writes; the register still enforces
    # recorder-or-authority on each row (defence in depth). Erasure is the
    # irreversible one, so it rides the delete gate (Admin).
    ("POST",   r"^/v1/vox/(conversations|consents)$", "log_interaction"),
    # `choose` is the reviewer picking one of the two engines' readings — the
    # same write authority as editing the report.
    ("POST",   r"^/v1/vox/conversations/[^/]+/(edits|approve|choose)$", "log_interaction"),
    # Erase is LIFECYCLE-dependent — a recorder deletes their own draft, only Admin
    # erases an approved record — and the split lives in the register handler, which
    # sees the row. Classifying it delete_row here 403'd every draft delete at the
    # gate before the register could rule, so it travels as log_interaction and the
    # register stays the enforcement point.
    ("POST",   r"^/v1/vox/conversations/[^/]+/erase$", "log_interaction"),
    ("POST",   r"^/v1/vox/conversations/[^/]+/regenerate$", "log_interaction"),
    ("POST",   r"^/vocx/v1/vox/process$", "log_interaction"),
    ("POST",   r"^/vocx/v1/vox/follow_up$", "log_interaction"),
    # Streamed capture: appending audio, finishing and discarding a take are all
    # interaction writes; the GET routes forward with identity, enforced at vocx.
    ("POST",   r"^/vocx/v1/vox/stream(/finish|/discard)?$", "log_interaction"),
    # PULSE — news radar: triggering a scan / filing items is the intel-scan capability.
    ("POST",   r"^/pulse/v1/scan$", "run_news_scan"),
    ("POST",   r"^/pulse/v1/items$", "run_news_scan"),
    # The DESK-FACING half of the radar — searching a name, emailing a digest, and the
    # recurring schedules — is the same capability. Without these lines `operation_for`
    # returns None and the gate does not run at all: any signed-in user could email a
    # digest to any address, or leave a recurring one pointed there. Searching is
    # harmless; sending mail as the firm is not, and both live behind the operation the
    # matrix already grants for exactly this feature.
    ("GET",    r"^/pulse/v1/news/(search|config|schedules|monitor)$", "run_news_scan"),
    ("POST",   r"^/pulse/v1/news/(email|email-digest|email-test)$", "run_news_scan"),
    ("POST",   r"^/pulse/v1/news/schedules(/(delete|run|update))?$", "run_news_scan"),
    # The monitor: its coverage, and "Scan all now" / one firm's scan. Judging every
    # filed story again DISMISSES stories for the whole desk, so it is behind the same
    # gate and not open to whoever is signed in.
    ("POST",   r"^/pulse/v1/news/monitor/(scan|recheck)$", "run_news_scan"),
    # The rest of the radar's screen reads firm names and what was caught for them: the
    # live channel, the search agents' runs, the all-firms sweep, the stored digest and
    # the reachability probe. The agents' Run and Sweep buttons and the Grok prompt are
    # narrowed further inside PULSE (Admin or Management); this is the floor under them.
    ("GET",    r"^/pulse/v1/news/(live|agents|diagnostics|grok-task)$", "run_news_scan"),
    ("GET",    r"^/pulse/v1/digest$", "run_news_scan"),
    ("POST",   r"^/pulse/v1/news/sweep$", "run_news_scan"),
    ("POST",   r"^/pulse/v1/news/agents/[^/]+/(run|sweep)$", "run_news_scan"),
    # The mailbox reader. A person's own connection (/mail/me, connect, disconnect,
    # read-now) is unmapped on purpose: every signed-in person may manage their own
    # mailbox, and PULSE checks the identity headers itself. Placing a queued
    # conversation on a company files an interaction, so it takes that gate; the
    # coverage page is the Employees master's concern.
    ("POST",   r"^/pulse/v1/mail/queue/(attach|ignore|ignore-domain|lender-domain)$", "log_interaction"),
    ("POST",   r"^/pulse/v1/mail/left-out/rescue$", "log_interaction"),
    ("POST",   r"^/pulse/v1/mail/ignored-domains/remove$", "log_interaction"),
    ("GET",    r"^/pulse/v1/mail/coverage$", "edit_employee"),
    # The Drive reader, the same way: a person's own connection is theirs to manage
    # (PULSE checks the identity headers); saying which company a customer folder is
    # files that folder's documents, so it takes the document grant.
    ("POST",   r"^/pulse/v1/drive/queue/(map|ignore)$", "upload_remove_documents"),
    # What PRISM placed on file without review: the list and "move it" (which also
    # teaches PRISM) are the document grant's, like placing a Drive folder.
    ("GET",    r"^/pulse/v1/placed$", "upload_remove_documents"),
    ("POST",   r"^/pulse/v1/placed/move$", "upload_remove_documents"),
    ("GET",    r"^/pulse/v1/drive/coverage$", "edit_employee"),
    # Google Workspace reading: an admin decides whose mailbox and Drive are read,
    # without the person connecting. Every route is the Employees master's (Admin,
    # Management) — reading someone else's mail must never fall through ungated.
    ("GET",    r"^/pulse/v1/workspace$", "edit_employee"),
    ("POST",   r"^/pulse/v1/workspace/.+$", "edit_employee"),
    # DocRAG — uploaded documents (KYC, CIBIL consents, sanction letters) are the same
    # material the Data Register's document routes guard, so every data route — upload,
    # delete, read, and query (which returns document text) — needs the document grant.
    ("POST",   r"^/docrag/v1/documents$", "upload_remove_documents"),
    ("DELETE", r"^/docrag/v1/documents/[^/]+$", "upload_remove_documents"),
    ("GET",    r"^/docrag/v1/documents(/.*)?$", "upload_remove_documents"),
    ("POST",   r"^/docrag/v1/query$", "upload_remove_documents"),
    # Company 360 → DocRAG bridge (orchestrator): indexing a company's register
    # files into the document AI reads the same material, so the same grant.
    ("POST",   r"^/orchestrator/v1/panorama/index-documents$", "upload_remove_documents"),
    # Orchestrator — starting/deciding workflows maps to the same operation the applied
    # change requires, so an unauthorized user is stopped before a durable workflow starts.
    ("POST",   r"^/orchestrator/v1/workflows/vox-touchpoints$", "log_interaction"),
    ("POST",   r"^/orchestrator/v1/workflows/lead-conversions$", "push_lead_to_deals"),
    ("POST",   r"^/orchestrator/v1/workflows/[^/]+/(approve|reject)$", "approve_stage_change"),
    # Business-lifecycle workflows: starting each maps to the capability its work exercises;
    # the Credit Committee decision maps to the stage-approval capability. The orchestrator still
    # re-checks fresh committee authority via Access before it persists/signals (defence in depth).
    ("POST",   r"^/orchestrator/v1/workflows/lead-qualifications$", "edit_lead"),
    ("POST",   r"^/orchestrator/v1/workflows/deal-structurings$", "change_lending_stage"),
    ("POST",   r"^/orchestrator/v1/workflows/document-collections$", "upload_remove_documents"),
    # Advaya handover — a money-movement authorization; the orchestrator re-checks Credit Head /
    # Management / Admin authority via Access before it starts the workflow (defence in depth).
    ("POST",   r"^/orchestrator/v1/workflows/advaya-handover$", "initiate_advaya_handover"),
    ("POST",   r"^/orchestrator/v1/workflows/advaya-handover/[^/]+/approve$", "approve_advaya_handover"),
    # CP/CS authoritative checklist maker-checker (business-facing via the orchestrator).
    ("POST",   r"^/orchestrator/v1/workflows/cpcs-checklists$", "prepare_cpcs_checklist"),
    ("POST",   r"^/orchestrator/v1/workflows/cpcs-checklists/[^/]+/approve$", "approve_cpcs_checklist"),
    ("POST",   r"^/orchestrator/v1/workflows/[^/]+/committee-decision$", "approve_stage_change"),
    ("POST",   r"^/orchestrator/v1/workflows/[^/]+/document-received$", "upload_remove_documents"),
]

ROUTE_OPERATIONS: list[tuple[str, re.Pattern[str], str]] = [
    (method, re.compile(pattern), op) for method, pattern, op in _RAW
]


def operation_for(method: str, path: str) -> str | None:
    """The matrix operation this route exercises, or None (forward; enforce downstream)."""
    for m, rx, op in ROUTE_OPERATIONS:
        if m == method and rx.match(path):
            return op
    return None
