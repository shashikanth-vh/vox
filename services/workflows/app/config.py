"""Settings for the workflows service (env prefix: WORKFLOWS_)."""

from __future__ import annotations

import ssl
from functools import lru_cache

from evam_backend_core.config import BaseServiceSettings
from pydantic_settings import SettingsConfigDict


class Settings(BaseServiceSettings):
    model_config = SettingsConfigDict(env_prefix="WORKFLOWS_", extra="ignore")
    app_name: str = "prism-workflows"

    # Temporal
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    task_queue: str = "prism-workflows"

    # Where activities reach the Register (through NGINX in a real deployment).
    register_base_url: str = "http://localhost:8000"
    register_api_key: str = "dev-local-key"
    register_tenant: str = "EVAM"     # DEFAULT tenant only — a caller's tenant overrides it
    register_actor: str = "workflows"

    # APPROVAL POLICY. False (default) = every gate needs its human: conversion
    # decision, credit-committee decision, CP/CS checker. True = the service
    # drives those SAME doors itself the moment each gate is reached — decisions
    # are still durably recorded (decided_by "auto-approval (policy)") and every
    # verification the workflows run stays in force; only the waiting-for-a-person
    # part is removed. Deployment-level governance: flip it in compose, restart.
    auto_approve: bool = False

    # Signed internal context. When set, the worker RE-MINTS a short-lived signed context
    # from the caller identity carried in the workflow input, so the Register authorizes
    # writes as the HUMAN (with their scope) — not the worker's service key. Must equal the
    # Register's internal_signing_secret. Empty = dev (writes run as the service key).
    internal_signing_secret: str = ""
    internal_signing_algorithm: str = "HS256"
    internal_token_ttl_seconds: int = 120

    # The CAM workbench engine: "provider:model".
    #   bedrock:<model>    an OpenAI-compatible chat endpoint (AWS Bedrock by default,
    #                      e.g. bedrock:zai.glm-5 — the model Chitti uses), key in
    #                      cam_llm_api_key;
    #   anthropic:<model>  Anthropic's API, key in anthropic_api_key.
    # With no key for the chosen provider the deterministic stub runs, so dev/CI exercise
    # the full lifecycle without a vendor account.
    cam_engine: str = "anthropic:claude-haiku-4-5"
    anthropic_api_key: str = ""
    cam_llm_base_url: str = "https://bedrock-runtime.ap-south-1.amazonaws.com/openai/v1"
    cam_llm_api_key: str = ""
    #   sarvam:<model>     Sarvam's OpenAI-compatible chat endpoint (the same key VOCX
    #                      and DocRAG use — SARVAM_API_KEY in compose). Plain JSON
    #                      replies, ``max_tokens``, both auth headers. The output
    #                      budget is the model's ceiling — 8192 for
    #                      sarvam-105b-conversations (it refuses more with a 400);
    #                      a long CAM is continued across requests, so the ceiling
    #                      bounds one answer, not the draft.
    #                      glm5.3 (the desk's CAM engine from Oct 2026) is served on
    #                      /v2 and MUST be sent a reasoning effort (low | high | max —
    #                      "medium" is refused): without one it reasons until the budget
    #                      is spent and answers HTTP 200 with no content. Its reasoning
    #                      counts against max_tokens, hence a 32k budget in compose.
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai/v1"
    sarvam_max_tokens: int = 8192
    sarvam_reasoning_effort: str = ""
    cam_max_completion_tokens: int = 32768
    cam_llm_timeout_s: float = 540.0
    # Sized for a REAL CAM: the reference Pinnacle CAM extracts to ~150k chars, and an
    # "update this CAM" turn must carry the whole document, not the first 40% of it.
    cam_max_doc_chars: int = 200_000
    # All documents of ONE turn together — keeps a 13-document request inside the
    # model's context window; documents past the budget are named as skipped.
    cam_max_total_doc_chars: int = 450_000
    # The staged drafter (Generate CAM with a master prompt that has section specs):
    # parallel calls, the context budget of ONE call (prompt rules + fact sheets +
    # dataset), and the page-aligned part size a large document is digested in.
    # 8 parallel calls: a real file is 80+ document parts, and at 4 the reading alone
    # took 17 of a CAM's 39 minutes on Sarvam (Pulze, Oct 2026).
    cam_pipeline_concurrency: int = 8
    # Reading a document into its fact sheet is extraction, not judgment: run at this
    # reasoning effort (Sarvam glm5.3: ~12 s a part at "low" against ~80–110 s at
    # "high"). The dataset and sections keep the engine's own effort. Empty = the
    # engine's effort everywhere.
    cam_digest_reasoning_effort: str = "low"
    # A repair fixes named points in a sub-section already written — at this effort
    # (53 repairs took 10 of the calls' minutes on Pulze at "high"). Empty = the engine's.
    cam_repair_reasoning_effort: str = "low"
    # The CAM harness. "v1": the model reads the fact sheets and writes every section,
    # tables included. "v2": PRISM reads the known layouts itself (statements, net-worth
    # forms, debt tables, bank limits, bureau rank) into a fact ledger, renders the
    # tables that carry those figures, and the model writes around them — the weaker the
    # engine, the more this matters. A draft request may ask for either.
    cam_harness: str = "v1"
    # v2: once every part is written, the memo is read end to end and what contradicts itself
    # or cannot be understood is rewritten where it stands (cam_whole). Two reads of the
    # whole memo and one call per sub-section corrected.
    cam_whole_review: bool = False
    # v2: the sub-sections of a part that were sent back are corrected in ONE call for the
    # part, not one each (36 calls on a 13-part memo, each re-sending the part's sources).
    # Each rewrite is still checked on its own, and what still fails goes back once more.
    cam_repair_together: bool = False
    # v2's reviewer: "" = the CAM engine reviews its own parts; "provider:model" (as
    # cam_engine) = a stronger engine for the few review calls only, the writing staying
    # on the CAM engine.
    cam_critic_engine: str = ""
    # The credit rubric v2 sets signals from: "" = the packaged one (the CAM prompt's A3
    # bands, app/cam_rubric.json); a path = the credit team's edited copy.
    cam_rubric_path: str = ""
    # Where fact sheets are kept between runs and restarts (a volume in compose). Empty =
    # in memory only, so every deploy re-reads every document.
    cam_digest_cache_dir: str = ""
    # The IRG's pillar sections explain a grade and evidence already worked out: written
    # at this effort (~15 s instead of ~60 s each); its rating summary and its risks and
    # recommendation keep the engine's. Empty = the engine's effort everywhere.
    irg_section_reasoning_effort: str = "low"
    # CAM sections (not the summary/recommendation, which keep the engine's effort) at this
    # effort; empty = the engine's. With the v2 harness PRISM computes the figures and
    # tables and checks every section, so a cheap first draft is caught where it fails.
    cam_section_reasoning_effort: str = ""
    # A fix that still fails PRISM's checks after the cheap effort is tried once more at
    # the engine's own effort (CAM and IRG), instead of again at the cheap one.
    cam_escalate_reasoning: bool = True
    cam_call_budget_chars: int = 360_000
    # v2: the fact sheets one sub-section (and its repair) reads, most relevant first —
    # the locked dataset, ledger, findings and tables always go whole. 0 = the part's
    # whole context on every call (~100k tokens each on a large file).
    cam_sub_sheet_chars: int = 60_000
    cam_digest_part_chars: int = 90_000

    # Document extraction for the workbench. With docrag_url set, PDFs and spreadsheets
    # are read by DocRAG (OpenDataLoader + Sarvam OCR for scans: real headings, tables
    # and page markers) instead of the basic in-process text pass; if DocRAG is down the
    # basic pass is used and the response says so.
    docrag_url: str = ""
    docrag_api_key: str = ""
    docrag_timeout_s: float = 600.0
    # Identity documents (PAN card, Aadhaar, passport, GST/incorporation certificate) are
    # also read by Sarvam Extract through DocRAG: each field with Sarvam's confidence, so a
    # PAN misread in one scan's text layer can be weighed against the card's own read.
    # About ₹1 a page, once per file (DocRAG caches it). Off = text only.
    cam_kyc_fields: bool = True
    # Company 360 risk grade runs in Chitti on the AI host (same private-CA edge as
    # its DocRAG, so the DocRAG CA client carries it). Empty URL = grading off.
    chitti_url: str = ""
    chitti_api_key: str = ""
    chitti_timeout_s: float = 300.0
    # What a grade reads beyond the panorama: the Data Register files in these sections
    # (text through DocRAG, budgeted per file and per grade), and PULSE's news. The
    # bureau reports and KYC live in their own sections: a grade that cannot see them
    # can never clear the bureau or KYC triggers honestly.
    # "all" (the default): every section — the term sheet and company profile live in Deal
    # Documents, orders and POs in Project & Technical, and a grade is the desk's view of
    # EVERYTHING on file. A comma list ("Financials,Banking & Debt") narrows it.
    risk_grade_doc_sections: str = "all"
    risk_grade_doc_max_chars: int = 40_000
    risk_grade_docs_total_chars: int = 280_000

    # Studio (app.studio): an Admin-only chat bench over Sarvam's APIs — its chat models
    # (GLM 5.3 and Sarvam's own), translation, speech both ways and document reading —
    # with the tokens each call spends. OFF by default: a deployment opts in (cipher-test
    # first). It uses sarvam_api_key; studio_sarvam_base_url is the API root (the chat
    # models are served under /v2, the language APIs at the root).
    studio_enabled: bool = False
    studio_sarvam_base_url: str = "https://api.sarvam.ai"
    studio_timeout_s: float = 300.0
    # One uploaded file, and the text of it that goes back to the chat.
    studio_max_file_mb: int = 25
    # Studio → CAM: one upload (a zip of a borrower's folders) may be this large. The edge
    # takes 64 MB a request and base64 adds a third, so 45 MB is the most that gets through.
    studio_cam_max_file_mb: int = 45
    # Studio chats kept on the server, with versions (app.studio_store): the folder (a
    # backed-up volume); empty = chats stay in the browser only. The newest
    # studio_chat_versions versions of each chat are kept, each up to studio_chat_max_mb.
    studio_data_dir: str = ""
    studio_chat_versions: int = 50
    studio_chat_max_mb: int = 25
    studio_max_file_chars: int = 400_000
    # Public-record agents (app.public_record): four desk agents in Studio that gather
    # what public sources say about a company (registrations, credit and legal, presence,
    # industry). OFF unless BOTH this and studio_enabled are set. The web search behind
    # the automatic checks is a provider the deployment chooses — "brave" (Brave Search
    # API, key below) or "searxng" (a self-hosted SearXNG at the URL); empty = no search,
    # and those checks are handed to a person with the searches written out, never faked.
    public_record_enabled: bool = False
    public_record_search_kind: str = ""
    public_record_search_url: str = ""
    public_record_search_api_key: str = ""
    # The fetcher's limits: one page, one wait, and the pages read per check.
    public_record_fetch_max_mb: int = 3
    public_record_fetch_timeout_s: float = 20.0
    public_record_pages_per_check: int = 4
    # The explore loop (app.public_record_agent): how far the agent may go for one
    # question — steps (model turns), pages opened, seconds. 0 steps turns exploring off
    # (each check then reads its standard pages once). And how many companies the
    # reviewer may follow up per run.
    public_record_explore_steps: int = 8
    public_record_explore_pages: int = 6
    public_record_explore_seconds: float = 420.0
    public_record_leads: int = 3
    # Seconds between two web searches (public engines throttle a busy address).
    public_record_search_gap_s: float = 2.0
    # Limits on what a run may spend and how often one may be started, and the sources
    # the desk has switched off (a comma list of hosts, refused on every fetch).
    public_record_run_max_tokens: int = 600_000
    public_record_runs_per_hour: int = 12
    public_record_blocked_hosts: str = ""
    # The fetch service (python -m app.fetch_service): where pages are downloaded and
    # parsed, in a container with no credential of ours. Empty = fetched in-process.
    public_record_fetch_url: str = ""
    public_record_fetch_key: str = ""
    # A run that leaves checks for a person always lands in their PRISM inbox; this also
    # e-mails it (through the notifier sweep, so SMTP must be configured).
    public_record_notify_email: bool = False
    pulse_url: str = ""
    pulse_api_key: str = ""
    # Digital presence research (app.digital_presence): when a CAM or an IRG report is
    # asked for, the firm's whole public footprint is researched through PULSE while the
    # documents are read, and goes into that report. Nothing is researched otherwise. The
    # report waits at most this long for it, and a dossier this recent is reused.
    digital_presence_enabled: bool = False
    digital_presence_wait_s: float = 1500.0
    digital_presence_max_age_days: int = 14
    # DocRAG on another host (the Chitti split) sits behind that host's HTTPS edge with a
    # private certificate: this CA is trusted IN ADDITION to the public roots, for the
    # DocRAG calls only. Empty = the default trust store.
    docrag_ca_file: str = ""

    # The Orchestrator API (python -m app.api) — the HTTP front door that starts
    # workflows / delivers signals. Empty api_keys = open (dev); set in production.
    api_host: str = "0.0.0.0"  # noqa: S104 - binds inside a container
    api_port: int = 8000
    api_keys: str = ""

    # Verified identity for approvals. With an OIDC issuer set, approve/reject derive
    # the decider from the bearer TOKEN (not a caller-supplied 'by' field), and the
    # Access service confirms they hold an approver role for the subject's vertical.
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_email_claim: str = "email"
    # Accept SEVERAL issuers in one deployment: "issuer|audience,issuer2|audience2".
    # Takes precedence over oidc_issuer/oidc_audience above; empty = single-issuer behaviour.
    # e.g. Google for people AND Dex for CI against the same staging environment.
    oidc_issuers: str = ""
    # Comma-separated e-mail domains permitted to authenticate. Empty = no restriction (dev).
    # REQUIRED in production once a consumer IdP (Google) is an accepted issuer: a valid token
    # proves the account is real, not that it belongs to your organisation.
    oidc_allowed_domains: str = ""
    access_url: str = ""             # e.g. http://prism-access — for role checks
    access_api_key: str = "dev-local-key"

    # ------------------------------------------------------------------ #
    # Release-1 workflow-foundation feature flags. Every one defaults to  #
    # its safe/off posture so existing deployments change nothing until   #
    # an operator opts in.                                                #
    # ------------------------------------------------------------------ #
    # Operational events (SLA reminders, escalations, control actions) are always written to
    # the structured log; when this URL is set they are ALSO posted as JSON to it (Slack /
    # Teams / any webhook receiver). Delivery is best-effort with bounded retry — an
    # unreachable webhook never fails a workflow.
    ops_webhook_url: str = ""
    ops_webhook_timeout_s: float = 5.0
    ops_webhook_retries: int = 2
    # Sensitive-payload encryption at rest in Temporal: base64url 32-byte key → AES-256-GCM
    # PayloadCodec on every workflow input/result/activity argument. Empty = plaintext (dev).
    payload_encryption_key: str = ""
    # Prometheus scrape endpoint for the WORKER's Temporal SDK metrics (task latencies,
    # failures, cache). Empty = metrics off. e.g. "0.0.0.0:9464".
    metrics_bind_address: str = ""
    # Upsert per-run search attributes (PrismBusinessStatus / PrismSubject) so ops can filter
    # runs in the Temporal UI/CLI. Requires the attributes to be REGISTERED on the server
    # first (see services/workflows/README.md) — hence opt-in.
    search_attributes_enabled: bool = False
    # Worker build identity. Setting a build id stamps runs; enabling versioning additionally
    # routes tasks only to compatible workers (requires server-side rules — see README).
    worker_build_id: str = ""
    use_worker_versioning: bool = False

    # --- Increment 2: VOX + lead lifecycle -------------------------------------------- #
    # Park an ambiguous company capture (close candidates, no exact match) for the RM to
    # confirm instead of silently creating a possible duplicate.
    vox_confirm_ambiguous_company: bool = False
    # Ask when several active leads TIE at the top of the ranking (RM > lens > sector).
    vox_confirm_lead_selection: bool = False
    # How long a parked capture waits for its confirmation.
    vox_confirmation_timeout_hours: float = 72.0
    # Deployment-wide qualification checklist definitions, as JSON:
    #   [{"key": "kyc", "label": "KYC complete", "required": true}, ...]
    # A qualification request supplies per-item results; the orchestrator merges them with
    # these definitions and the workflow COMPUTES the outcome. Empty = legacy passed flag.
    qualification_checklist: str = ""

    # Production switch. When true, the requester of a conversion and the approver/rejecter
    # MUST present a verified OIDC token — the orchestrator refuses to trust a
    # caller-supplied identity string. Leave false only for local dev without an IdP.
    require_auth: bool = False

    # The decision-delivery reconciler (python -m app.reconciler).
    reconciler_interval_seconds: int = 30      # sweep cadence
    reconciler_batch: int = 50                 # deliveries claimed per tenant per sweep
    reconciler_lease_seconds: int = 60         # how long a claimed row is leased
    reconciler_backoff_seconds: int = 60       # backoff for a still-running / errored delivery

    # --- Increment 7: notifications / calendar / document expiry ---------------------- #
    # Master switch: when true, operational events that name recipients ALSO land as
    # durable in-app notifications in the Register (and fan out to the channels below).
    # ON by default: the bell and Today's inbox strip are how a maker learns their
    # request was returned, rejected or applied — with this off, every workflow-lane
    # outcome (committee return, conversion decision, run-control) silently became
    # log-only and "the approver returned it but I got nothing". External channels
    # stay opt-in below; the in-app row is core UX, not an integration.
    notifications_enabled: bool = True
    # External channels to request on every notification, comma-separated subset of
    # "email,sms,webhook". In-app is implicit (the durable row IS the in-app channel).
    # Channels missing their transport config below are skipped with a warning.
    notify_channels: str = ""
    # email channel — SMTP relay. Empty host = channel unavailable.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_from: str = "prism@localhost"
    smtp_from_name: str = "PRISM"
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    smtp_timeout_s: float = 10.0
    # sms channel — a provider-agnostic HTTP hook: POST {to, body, event} as JSON.
    # (Twilio/MSG91/… adapters terminate behind this URL.) Empty = channel unavailable.
    sms_webhook_url: str = ""
    # webhook channel target for notifications (falls back to ops_webhook_url).
    notify_webhook_url: str = ""
    notify_timeout_s: float = 10.0
    # The notifier sweep (python -m app.notifier): claim cadence + retry policy.
    # Backoff is exponential: base * 2^(attempts-1), capped — then dead-letter.
    notifier_interval_seconds: int = 30
    notifier_batch: int = 50
    notifier_lease_seconds: int = 60
    notifier_max_attempts: int = 8
    notifier_backoff_base_seconds: int = 60
    notifier_backoff_cap_seconds: int = 3600
    # Create a first-class calendar event (Register calendar_events) for a VOX capture's
    # next-meeting date, instead of only the meta.calendar hand-off note.
    calendar_events_enabled: bool = False
    # The document-expiry monitor workflow: sweep cadence and the warn-ahead window.
    doc_expiry_interval_hours: float = 24.0
    doc_expiry_warn_days: int = 7
    # WHO is told when a run parks awaiting a governance decision (committee /
    # conversion / syndication / closure) — comma-separated recipient identities
    # (emails). Empty = fall back to notifying the requester only.
    approver_notify: str = ""

    # --- Increment 8: covenants + EWS ------------------------------------------------- #
    # The covenant monitor workflow: sweep cadence and how far ahead observations are
    # generated from each covenant's schedule.
    covenant_interval_hours: float = 24.0
    covenant_horizon_days: int = 30
    # EWS case SLAs: an unassigned case is flagged after assign_sla; an investigation
    # that outlives investigation_sla is AUTO-ESCALATED; an escalated case re-alerts
    # every escalated_reminder until someone closes it. 0 disables the corresponding leg.
    ews_assign_sla_hours: float = 24.0
    ews_investigation_sla_hours: float = 72.0
    ews_escalated_reminder_hours: float = 48.0

    def notify_channel_list(self) -> list[str]:
        return [c.strip() for c in self.notify_channels.split(",") if c.strip()]

    def approver_notify_list(self) -> list[str]:
        return [c.strip() for c in self.approver_notify.split(",") if c.strip()]

    def api_key_list(self) -> list[str]:
        return [k.strip() for k in self.api_keys.split(",") if k.strip()]

    def docrag_verify(self) -> ssl.SSLContext | bool:
        """TLS trust for the DocRAG calls: the private CA added to the public roots."""
        if not self.docrag_ca_file:
            return True
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=self.docrag_ca_file)
        return context


@lru_cache
def get_settings() -> Settings:
    return Settings()
