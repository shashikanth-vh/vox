"""PULSE configuration (env prefix ``PULSE_``). Stateless — no database.

Every setting can be supplied as an environment variable, e.g. ``PULSE_REGISTER_API_KEY``.
For local development a ``.env`` file next to the service works too. The pattern is the
same across every PRISM service, so once you have read one config module you have read
them all.
"""

from __future__ import annotations

import json
from functools import lru_cache

from evam_backend_core.logging import get_logger
from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = get_logger("pulse.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PULSE_", env_file=".env",
                                      env_file_encoding="utf-8", extra="ignore")

    app_name: str = "prism-pulse"
    environment: str = "local"
    log_level: str = "INFO"
    log_json: bool = True
    host: str = "0.0.0.0"  # noqa: S104 - binds inside a container
    port: int = 8000

    # PULSE's own front door. Empty = open (dev). In production set one or more keys
    # (comma-separated) and every caller must send X-API-Key.
    api_keys: str = ""

    # The Register (direct in-cluster, or via the gateway if preferred).
    register_base_url: str = "http://register:8000"
    register_api_key: str = "dev-local-key"
    # Default tenant when the caller does not send X-Tenant. PULSE is multi-tenant:
    # every endpoint accepts X-Tenant and scans/writes for that tenant only.
    register_tenant: str = "EVAM"

    # News sources, as a JSON list. Each entry: {"name": ..., "kind": "rss"|"json"|"sample",
    # "url": ...}. The built-in "sample" provider needs no URL and exists so the whole
    # pipeline can be exercised offline (dev, tests, demos).
    #   PULSE_SOURCES='[{"name":"et-energy","kind":"rss","url":"https://.../rss"}]'
    sources: str = '[{"name": "sample", "kind": "sample"}]'

    # Matching / signal classification knobs (comma-separated keyword lists).
    # A matched headline containing a red word becomes a RED signal, a green word GREEN,
    # anything else AMBER — a deliberately simple, explainable rule a human can audit.
    red_words: str = ("default,fraud,insolvency,nclt,bankrupt,downgrade,probe,raid,"
                      "arrest,scam,penalty,blacklist,winding up,liquidation")
    # Substring match, so "commission" covers commissions/commissioned; "award" covers
    # awarded/awards.
    green_words: str = ("commission,award,won,raise,funding,upgrade,record,"
                        "expansion,partnership,milestone,profit")

    # Cap on how many entities the watchlist loads per scan (protects the Register from
    # a runaway scan on very large tenants; raise deliberately if you need more).
    watchlist_max_entities: int = 2000
    # Timeout for fetching one external feed.
    fetch_timeout_s: float = 10.0

    # ---- News Radar: search ------------------------------------------------
    # The desk's search runs HERE, not in the browser: Google News and GDELT send no
    # CORS headers, so the UI used to route around that through a public proxy — which
    # put the names of companies we are looking at through a third party. These knobs
    # were ATLAS_* keys in the old atlas_config.json; they are environment variables
    # now, so nothing configuration-shaped lives in the image.
    #
    # GDELT rate-limits hard and is the flakiest of the three sources. Turning it off
    # is a legitimate steady state — Google News + Bing still answer.
    disable_gdelt: bool = False
    search_timeout_s: float = 12.0
    search_cache_ttl_s: int = 900          # 15 minutes: news does not move faster
    search_cache_max: int = 500
    upstream_concurrency: int = 8          # bounded pool, so a sweep cannot fan out wildly

    # ---- News Radar: e-mail ------------------------------------------------
    # Blank user/password = email DISABLED (search still works, and every email route
    # says so plainly). Never put a real key in the repo: these come from the
    # environment, and deploy/compose/.env is git-ignored.
    smtp_host: str = ""
    smtp_port: int = 587                   # 587 = STARTTLS, 465 = implicit SSL
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_from: str = ""                    # defaults to smtp_user when blank
    smtp_from_name: str = "PRISM Notification"

    # ---- News Radar: schedules --------------------------------------------
    # Recurring digests. The file lives on a mounted volume so schedules survive a
    # container replacement; a handful of rows per tenant does not earn a schema.
    schedule_file: str = "/data/pulse/schedules.json"
    scheduler_enabled: bool = True
    scheduler_tick_s: int = 60

    # ---- News Radar: the monitor (app/news/monitor.py) ----------------------
    # Searches the book a slice an hour, overnight, and files what it finds in the
    # Register; the all-firms digest then reads those findings instead of searching.
    # Off = the old behaviour: the digest searches everything before it sends.
    monitor_enabled: bool = True
    monitor_file: str = "/data/pulse/monitor.json"

    # ---- The mailbox reader (opt-in per person) ------------------------------------
    # Off = no Connect button works and no mailbox is read. The Google OAuth client is
    # the same one the login button uses (GOOGLE_SSO_CLIENT_ID); its SECRET is new and
    # lives only in deploy/compose/.env. Tokens are encrypted at rest with
    # PULSE_MAIL_TOKEN_KEY (a Fernet key); blank = a key file generated next to the
    # store on the data volume.
    mail_enabled: bool = True
    mail_file: str = "/data/pulse/mail.json"
    mail_token_key: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    # The model that reads a conversation: Sarvam (the desk's choice, Dec 2026) when
    # its key is set, else the offline stub (subject + latest message). "auto" never
    # picks Claude; "anthropic:<model>" with a key is the only way to it.
    mail_engine: str = "auto"
    anthropic_api_key: str = ""
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai/v1"
    sarvam_max_tokens: int = 4096
    # Google Workspace domain-wide delegation: the service account's JSON key, mounted
    # read-only from deploy/compose/pulse-secrets/ (never in the repository or a zip).
    google_workspace_key_file: str = "/run/pulse-secrets/workspace-sa.json"
    mail_interval_s: int = 3600          # each connected mailbox is read this often
    mail_max_threads_per_run: int = 150  # per mailbox per pass; the rest wait an hour
    mail_backfill_pages_per_run: int = 3 # 100 threads a page, oldest first
    mail_internal_domains: str = "evamfinance.com"
    mail_exclude_labels: str = "Private,HR"
    mail_min_confidence: float = 0.6
    mail_queue_days: int = 60
    mail_engine_concurrency: int = 4
    mail_tenants: str = ""               # blank = the register tenant
    # Attachments of filed conversations go to the Register's ingest door (one copy
    # per company). Mailboxes connected before this existed are re-read once, this
    # many threads a pass, to file the attachments of what was already filed.
    mail_attachments: bool = True
    mail_attachment_backfill_threads: int = 300
    # Drive links in a filed conversation are opened with the mailbox owner's own Drive
    # connection; links PRISM cannot open (SharePoint, Zoho, …) go on the Fetch list.
    mail_links: bool = True
    # An extra regex of subjects never read, on top of the built-in exclusions
    # (Evam's fee records, multi-customer trackers, PRISM's own mail, calendar replies).
    mail_exclude_subjects: str = ""
    # Service providers whose mail naming no company never goes to the review queue
    # (office space, expense cards, data vendors, credit-bureau OTPs). Mail from them
    # that names a company is still filed. People add more from the queue
    # ("Ignore everything from this domain").
    # Lenders and financiers: their mail that names no client is shown under "Probably
    # not needed" instead of the main review list; their domain never names a company.
    mail_lender_domains: str = ("orixindia.com,ckersfinance.in,northernarc.com,icici.bank.in,icicibank.com,"
                                "recur.club,jiocredit.in,ahcapital.in,kotak.com,esafbank.com,oxyzo.in,"
                                "indusind.com,suchfin.com,finnup.in,poonawallafincorp.com,getvantage.co,"
                                "tatacapital.com,godrejcapital.com,axisfinance.in,hdfcbank.com,sbi.co.in,"
                                "aubank.in,bajajfinserv.in,abfl.adityabirlacapital.com,credlix.com")
    mail_service_domains: str = ("questoffices.com,zaggle.info,privatecircle.co.in,transunionapps.com,"
                                 "transunion.com,scoreme.in,probe42.in,tracxn.com")
    # ---- The Drive reader (opt-in per person) --------------------------------------
    # Each analyst connects their Drive (read-only) and names the folder that holds a
    # folder per customer; every subfolder is matched to a company and its files are
    # filed in that company's Data Register. Same Google client and token key as the
    # mailbox reader.
    drive_enabled: bool = True
    drive_interval_s: int = 3600
    drive_max_files_per_run: int = 300   # downloads per person per pass; the rest wait
    drive_max_depth: int = 5             # subfolder levels read under a company's folder
    drive_min_confidence: float = 0.75   # a folder name matched below this waits for a person
    # Google's folder picker in the browser: an API key restricted to the Picker API and
    # PRISM's web addresses (safe to hand to the browser), and optionally the Cloud
    # project NUMBER. Blank key = people paste a folder link instead.
    google_picker_key: str = ""
    google_project_number: str = ""
    # Tenants the monitor covers (comma-separated); blank = PULSE_REGISTER_TENANT.
    monitor_tenants: str = ""
    # Google searches the monitor may spend an hour. Google allows a cloud host ~450;
    # the rest is left for the desk's own searches.
    monitor_google_per_hour: int = 300
    # When the hourly batches may start, on the desk's clock (PULSE_DIGEST_TZ): START-END,
    # wrapping midnight if START > END ("22-5"); blank or "all" = all day. The default
    # leaves the day's Google allowance to the desk and ends an hour before a 7 AM digest.
    monitor_hours: str = "0-6"
    # A firm is searched again once its last complete search is this old. 20 h with a
    # night window: every firm once a night, never twice in one.
    monitor_refresh_hours: float = 20.0
    # How far back a firm's FIRST search looks (later ones start from the last).
    monitor_window_days: int = 30
    # One more Google search per firm: its names with the adverse words, so a large
    # firm's raid is not story 140 behind its results.
    monitor_adverse_query: bool = True
    # Official sources, read once per batch for the whole book.
    official_sebi: bool = True
    official_ibbi: bool = True
    official_nse: bool = True              # listed firms' adverse filings
    ibbi_pages: int = 3                    # newest 3 pages (~60 announcements) an hour
    ibbi_history_pages: int = 100          # read once a day, and on a history pass: ~2,000
    # "📜 12-month history": how far back that pass searches the news for every firm.
    monitor_history_days: int = 365

    # A hand-edited .env picks up stray punctuation — a trailing comma from a copied
    # block, a stray quote. On a NUMBER or a BOOLEAN that is unambiguously a typo: no
    # port is "587," and no flag is "1,". Cleaning it beats a container that crash-loops
    # with a pydantic traceback, which is what "PULSE_SMTP_PORT=587," used to earn.
    #
    # Deliberately NOT applied to the string settings: a password may legitimately end
    # in a comma, and silently trimming it would break authentication in a way nobody
    # could see. Those are passed through exactly as written.
    @field_validator("port", "watchlist_max_entities", "fetch_timeout_s", "disable_gdelt",
                     "search_timeout_s", "search_cache_ttl_s", "search_cache_max",
                     "upstream_concurrency", "smtp_port", "scheduler_enabled",
                     "scheduler_tick_s", "log_json", "monitor_enabled",
                     "monitor_google_per_hour", "monitor_refresh_hours",
                     "monitor_window_days", "monitor_adverse_query", "official_sebi",
                     "official_ibbi", "official_nse", "ibbi_pages", "ibbi_history_pages",
                     "monitor_history_days", mode="before")
    @classmethod
    def _tolerate_stray_punctuation(cls, v: object, info: ValidationInfo) -> object:
        if not isinstance(v, str):
            return v
        cleaned = v.strip().strip(",;").strip().strip("'\"").strip()
        if not cleaned:
            # `PULSE_SMTP_PORT=` with nothing after it means "I did not set this",
            # which is the DEFAULT — not None, which would fail validation just as
            # loudly as the typo this validator exists to absorb.
            return cls.model_fields[info.field_name].default
        return cleaned

    # A HOSTNAME CANNOT CONTAIN A COMMA. The rule above deliberately leaves strings
    # alone because a PASSWORD may legitimately end in one — but that reasoning does not
    # extend to a host or a sender address, where a comma is never valid and is always
    # the same copy-paste artefact. Left as written, "smtp.gmail.com," is handed to the
    # resolver verbatim and comes back "[Errno -2] Name or service not known", which
    # reads as a mail outage rather than a typo one character long.
    #
    # smtp_pass is NOT in this list and must never be: silently trimming a real password
    # would break authentication in a way nobody could see.
    @field_validator("smtp_host", "smtp_from", "smtp_user", "register_base_url",
                     mode="before")
    @classmethod
    def _tolerate_stray_punctuation_in_names(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        return v.strip().strip(",;").strip().strip("'\"").strip()

    def smtp_password_looks_mangled(self) -> bool:
        """Does the password carry the same stray punctuation as everything around it?

        The password is the one SMTP setting that must NOT be cleaned automatically —
        a real one may legitimately end in a comma, and trimming it would break
        authentication invisibly. But when a hand-edited config gives every value a
        trailing comma (a pasted block; a YAML `KEY: value,` list), the password has one
        too, and the desk then sees "authentication failed" for a password they can see
        is correct. Say so instead of guessing.
        """
        return self.smtp_pass.rstrip().endswith((",", ";"))

    # A window that does not parse keeps the DEFAULT night window, loudly: crash-looping
    # PULSE (digest and all) over the monitor's hours is worse, and quietly searching all
    # day would spend the desk's Google allowance on a typo.
    @field_validator("monitor_hours", mode="before")
    @classmethod
    def _monitor_hours_or_default(cls, v: object) -> object:
        from app.news.monitor import parse_hours

        default = cls.model_fields["monitor_hours"].default
        if not isinstance(v, str):
            return default
        cleaned = v.strip().strip(",;").strip().strip("'\"").strip()
        try:
            parse_hours(cleaned)
        except ValueError:
            log.warning("pulse_monitor_hours_invalid", extra={"value": cleaned,
                                                              "using": default})
            return default
        return cleaned

    def mail_tenant_list(self) -> list[str]:
        return ([t.strip() for t in self.mail_tenants.split(",") if t.strip()]
                or [self.register_tenant])

    def mail_config(self):  # noqa: ANN201 - the reader's own dataclass, imported lazily
        from app.mail.reader import MailConfig

        return MailConfig(
            internal_domains={d.strip().lower() for d in self.mail_internal_domains.split(",") if d.strip()},
            excluded_labels={lb.strip() for lb in self.mail_exclude_labels.split(",") if lb.strip()},
            interval_s=self.mail_interval_s, max_threads_per_run=self.mail_max_threads_per_run,
            backfill_pages_per_run=self.mail_backfill_pages_per_run,
            min_confidence=self.mail_min_confidence, queue_days=self.mail_queue_days,
            engine_concurrency=self.mail_engine_concurrency, attachments=self.mail_attachments,
            attachment_backfill_threads=self.mail_attachment_backfill_threads,
            links=self.mail_links, exclude_subjects=self.mail_exclude_subjects,
            service_domains={d.strip().lower() for d in self.mail_service_domains.split(",") if d.strip()},
            lender_domains={d.strip().lower() for d in self.mail_lender_domains.split(",") if d.strip()})

    def drive_config(self):  # noqa: ANN201 - the reader's own dataclass, imported lazily
        from app.drive.reader import DriveConfig

        return DriveConfig(interval_s=self.drive_interval_s,
                           max_files_per_run=self.drive_max_files_per_run,
                           max_depth=self.drive_max_depth,
                           min_confidence=self.drive_min_confidence)

    def monitor_tenant_list(self) -> list[str]:
        return ([t.strip() for t in self.monitor_tenants.split(",") if t.strip()]
                or [self.register_tenant])

    def monitor_config(self):  # noqa: ANN201 - the monitor's own dataclass, imported lazily
        from app.news.monitor import MonitorConfig, parse_hours

        return MonitorConfig(
            enabled=self.monitor_enabled, google_per_hour=self.monitor_google_per_hour,
            refresh_hours=self.monitor_refresh_hours, window_days=self.monitor_window_days,
            hours=parse_hours(self.monitor_hours),
            ibbi_pages=self.ibbi_pages, ibbi_history_pages=self.ibbi_history_pages,
            sebi=self.official_sebi, ibbi=self.official_ibbi, nse=self.official_nse,
            adverse_query=self.monitor_adverse_query,
            history_days=self.monitor_history_days)

    def api_key_list(self) -> list[str]:
        return [k.strip() for k in self.api_keys.split(",") if k.strip()]

    def source_list(self) -> list[dict]:
        return json.loads(self.sources)

    def red_word_list(self) -> list[str]:
        return [w.strip().lower() for w in self.red_words.split(",") if w.strip()]

    def green_word_list(self) -> list[str]:
        return [w.strip().lower() for w in self.green_words.split(",") if w.strip()]

    def smtp(self):  # noqa: ANN201 - the mailer's own dataclass, imported lazily
        from app.news.mailer import SmtpConfig

        return SmtpConfig(host=self.smtp_host, port=self.smtp_port, user=self.smtp_user,
                          password=self.smtp_pass, sender=self.smtp_from or self.smtp_user,
                          from_name=self.smtp_from_name)


@lru_cache
def get_settings() -> Settings:
    return Settings()
