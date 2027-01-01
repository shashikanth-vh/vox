"""PULSE configuration (env prefix ``PULSE_``). Stateless — no database.

Every setting can be supplied as an environment variable, e.g. ``PULSE_REGISTER_API_KEY``.
For local development a ``.env`` file next to the service works too. The pattern is the
same across every PRISM service, so once you have read one config module you have read
them all.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import cast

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

    # ---- Mirror: a copy of another PRISM's radar that runs nothing itself ----------
    # One box searches and files; a second box (the test box) only receives a copy of
    # that box's Register and news memory (``prism-deploy.sh mirror-receive``). Set this
    # on the copy to the name of the box it copies, e.g. "prism-evamfinance.com". Then
    # this PULSE starts none of its loops (monitor, live channel, digest schedules,
    # mailbox and Drive readers), its agents' door answers 409, and every route that
    # would start work refuses with the reason — so nothing is searched, filed, mailed
    # or paid for twice. ``mirror_file`` is written by the receive step: which box, and
    # when the copy was taken and applied, so the screen can say how old it is.
    mirror_of: str = ""
    mirror_file: str = "/data/pulse/mirror.json"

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
    # The brief of a company's interactions (release 427): written with Sarvam when the
    # Register says somebody asked; the waiting list is looked at this often.
    briefs_enabled: bool = True
    briefs_tick_s: int = 45
    briefs_budget_chars: int = 14000     # one request reads this much of a log ...
    briefs_chunk_chars: int = 9000       # ... a longer one is read in parts of this size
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
    # Files downloaded and handed to the Register at the same moment, per reader (mail,
    # Drive), over everyone's passes together. PULSE_READER_FILES_AT_ONCE.
    reader_files_at_once: int = 4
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
    # Gemini's notes of the desk's OWN meetings (no outside invitee, no company in the
    # title) appear under each company the notes name. False: they are left out.
    mail_internal_meetings: bool = True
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
    official_ratings: bool = True          # CRISIL, ICRA and CARE rating actions
    official_nclt: bool = True             # NCLT's daily cause lists (PDF)
    ibbi_pages: int = 3                    # newest 3 pages (~60 announcements) an hour
    ibbi_history_pages: int = 100          # read once a day, and on a history pass: ~2,000
    # "📜 12-month history": how far back that pass searches the news for every firm.
    monitor_history_days: int = 365

    # ---- News Radar: the live channel (app/news/live.py) ---------------------
    # The publishers' own feeds and a few sector-wide searches, read all day; a story
    # that names a watched firm is filed within minutes. Off = the night's search only.
    live_enabled: bool = True
    live_every_s: int = 300
    # Google searches per cycle for the sector sweep (no firm names), in turn. 4 every
    # 5 minutes = 48 an hour, beside the night's 300.
    live_google_per_cycle: int = 4
    # The official records (SEBI, IBBI, NSE) are read again after this long, all day.
    live_official_every_s: int = 3600
    # A story older than this is not filed by the channel: the night's search owns it.
    live_max_age_days: float = 3.0
    # More feeds, "name|url" pairs separated by commas.
    live_extra_feeds: str = ""

    # ---- News Radar: the analyst (app/news/analyst.py) ----------------------
    # A model that opens each new story before it is filed (namesake? whose event? what
    # stage?) and, for a few firms a night, searches for what the headline search does
    # not find. Blank key = off: the headline rules grade everything, as before.
    # ONLY a firm's public identity and the public story are sent — never what the firm
    # is to us, a lead's contact, an amount or a remark (see analyst.public_profile).
    grok_api_key: str = ""
    grok_base_url: str = "https://api.x.ai/v1"
    analyst_model: str = "grok-4.7"
    analyst_effort: str = "low"
    # The day's spend, in dollars, on the desk's clock. At the limit stories are filed
    # by the rules and say they were not read. A story costs about 4-12 cents to read;
    # one firm's search, capped at 14 pages, about 20 cents (measured 7 Dec 2026).
    analyst_daily_usd: float = 1.0
    # Read only stories the rules call adverse (UGLY/BAD); positive news is filed by the
    # rules unread, so the day's budget goes where a grade can move.
    analyst_adverse_only: bool = True
    # Firms the analyst searches for itself each night; 0 = it only reads.
    analyst_discover_per_night: int = 0
    # The search desk's first search of a firm looks back this far; each later one runs
    # from its last good search (a day's overlap), at least DISCOVER_WINDOW_DAYS back.
    analyst_first_sweep_days: int = 30
    analyst_discover_window_days: int = 2
    # The search desk's desks, in a comma list: news (the open web and X), ratings (the
    # rating agencies' own sites), filings (exchanges, SEBI, NCLT, IBBI).
    analyst_discover_desks: str = "news,ratings,filings"
    analyst_read_tool_calls: int = 6
    analyst_discover_tool_calls: int = 14
    analyst_x_search: bool = True
    # An outside search agent on a monthly seat (Grok Bot) does the nightly searching
    # instead of the paid API: it takes firms from /v1/news/bot/worklist and reports to
    # /v1/news/bot/findings, presenting this secret as X-Bot-Key. Blank = the bridge is
    # off (the routes answer 404). At least 32 characters. The Bot files for one tenant.
    bot_key: str = ""
    bot_tenant: str = "EVAM"
    # How long a firm handed to the Bot stays its own before it is offered again.
    bot_lease_minutes: int = 180
    # The most firms handed to the Bot in one desk day. 0 = no cap, the rule: EVERY firm
    # is swept every day. A number is an emergency brake only (a seat's weekly usage pool
    # running dry) — and the digest then says, in amber, how many firms were not swept.
    bot_firms_per_night: int = 0
    # Every firm at the short daily depth over the last day (a search or two), never the
    # full method (10+) — the only way the whole book fits a flat plan every day. Off: a
    # firm whose identity is not settled, and any sweep, gets the full method.
    bot_daily_only: bool = False
    # How often the agent checks a QUIET firm: not a client, no adverse news in three
    # months, no open lead. 1 = every night. 2 = every second night, half of them each
    # night, over the whole time since the last check — nothing is skipped, only read later.
    bot_quiet_every_days: int = 1
    # Or once a week instead: the desk weekdays on which quiet firms are due, e.g.
    # "sun,mon" — each quiet firm gets one of them, so the quiet book is split across them,
    # and is searched over the whole week since its last check. Empty: the rule above.
    # Meant for the last nights of the plan's usage week. Overrules bot_quiet_every_days.
    bot_quiet_weekdays: str = ""
    # The weekly DEEP check: each night this many firms get the full method read in
    # depth (pages opened, natural sources), clients and recently flagged firms once
    # every ``bot_deep_every_days``, the rest of the book in turn. 0 = off.
    bot_deep_per_night: int = 15
    bot_deep_every_days: int = 7
    # The address the Bot reaches PULSE at, for its instructions (the public edge +
    # /pulse/v1/news/bot), e.g. https://prism.example.com/pulse/v1/news/bot.
    bot_base_url: str = ""
    # The screen's "Run Claude now" button: the Claude Code scheduled task's API trigger
    # (claude.ai/code/routines → the task → Trigger → API). The URL is the task's /fire
    # address; the token is made there and shown once. Both blank = no button.
    claude_fire_url: str = ""
    claude_fire_token: str = ""
    # The most firms one run started from the screen may search — PULSE stops handing
    # firms out at this, so a press cannot spend more of the plan than this.
    claude_run_firms: int = 50
    # Digital presence research (app.news.presence): when a CAM or an IRG report is asked
    # for, PULSE starts a second Claude task that researches that one firm. Its own
    # trigger address and token, as above. Blank = a request waits for a run started by
    # hand. Needs bot_key (the task reports through the same door).
    claude_research_fire_url: str = ""
    claude_research_fire_token: str = ""
    # The most research runs started in one day (a brake on the plan). 0 = no limit.
    claude_research_per_day: int = 20
    presence_file: str = "/data/pulse/presence.json"
    # The news sweep by e-mail: a scheduled task in the Grok app e-mails its answer to a
    # connected mailbox, and the mail reader hands it to the news monitor. Only these
    # sender domains (and their subdomains, and the internal domains, for a forward) are
    # read; a sweep from anyone else is counted and left.
    grok_mail_senders: str = "x.ai,grok.com"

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
                     "official_ibbi", "official_nse", "official_ratings", "official_nclt",
                     "ibbi_pages", "ibbi_history_pages",
                     "monitor_history_days", "analyst_daily_usd",
                     "analyst_discover_per_night", "analyst_discover_window_days",
                     "analyst_first_sweep_days", "bot_lease_minutes", "bot_firms_per_night",
                     "bot_deep_per_night", "bot_deep_every_days",
                     "bot_quiet_every_days",
                     "claude_run_firms", "claude_research_per_day", "live_enabled", "live_every_s",
                     "live_google_per_cycle", "live_official_every_s", "live_max_age_days",
                     "analyst_read_tool_calls", "analyst_discover_tool_calls",
                     "analyst_x_search", "analyst_adverse_only", mode="before")
    @classmethod
    def _tolerate_stray_punctuation(cls, v: object, info: ValidationInfo) -> object:
        if not isinstance(v, str):
            return v
        cleaned = v.strip().strip(",;").strip().strip("'\"").strip()
        if not cleaned:
            # `PULSE_SMTP_PORT=` with nothing after it means "I did not set this",
            # which is the DEFAULT — not None, which would fail validation just as
            # loudly as the typo this validator exists to absorb.
            # a field validator always knows its field: field_name is never None here
            return cls.model_fields[cast(str, info.field_name)].default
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
            files_at_once=self.reader_files_at_once,
            attachment_backfill_threads=self.mail_attachment_backfill_threads,
            links=self.mail_links, exclude_subjects=self.mail_exclude_subjects,
            internal_meetings=self.mail_internal_meetings,
            service_domains={d.strip().lower() for d in self.mail_service_domains.split(",") if d.strip()},
            lender_domains={d.strip().lower() for d in self.mail_lender_domains.split(",") if d.strip()},
            news_senders=frozenset(d.strip().lower().lstrip("@") for d in
                                   self.grok_mail_senders.split(",") if d.strip()))

    def drive_config(self):  # noqa: ANN201 - the reader's own dataclass, imported lazily
        from app.drive.reader import DriveConfig

        return DriveConfig(interval_s=self.drive_interval_s,
                           max_files_per_run=self.drive_max_files_per_run,
                           files_at_once=self.reader_files_at_once,
                           max_depth=self.drive_max_depth,
                           min_confidence=self.drive_min_confidence)

    def quiet_weekdays(self) -> tuple[int, ...]:
        """``bot_quiet_weekdays`` as weekday numbers (0 = Monday). A name it does not know
        stops PULSE at start: a typo must not quietly put the quiet book back on every
        night, or take it off altogether."""
        full = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        out: list[int] = []
        for word in self.bot_quiet_weekdays.replace(";", ",").split(","):
            w = word.strip().lower()
            if not w:
                continue
            day = next((i for i, d in enumerate(full) if w in (d, d[:3])), None)
            if day is None:
                raise ValueError(f"PULSE_BOT_QUIET_WEEKDAYS: {word.strip()!r} is not a weekday")
            if day not in out:
                out.append(day)
        return tuple(out)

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
            ratings=self.official_ratings, nclt=self.official_nclt,
            adverse_query=self.monitor_adverse_query,
            history_days=self.monitor_history_days)

    def live_config(self):  # noqa: ANN201 - the channel's own dataclass, imported lazily
        from app.news.live import LiveConfig, parse_extra_feeds

        return LiveConfig(
            enabled=self.live_enabled, every_s=max(60, self.live_every_s),
            google_per_cycle=max(0, self.live_google_per_cycle),
            official_every_s=max(600, self.live_official_every_s),
            max_age_days=max(0.5, self.live_max_age_days),
            extra_feeds=parse_extra_feeds(self.live_extra_feeds))

    def analyst_config(self):  # noqa: ANN201 - the analyst's own dataclass, imported lazily
        from app.news.analyst import AnalystConfig

        return AnalystConfig(
            # A key pasted into .env as `KEY = "xai-…"` arrives with its quotes.
            api_key=self.grok_api_key.strip().strip("'\""), base_url=self.grok_base_url,
            model=self.analyst_model, effort=self.analyst_effort,
            discover_effort=self.analyst_effort, daily_usd=self.analyst_daily_usd,
            discover_per_night=self.analyst_discover_per_night,
            discover_window_days=self.analyst_discover_window_days,
            first_sweep_days=self.analyst_first_sweep_days,
            discover_desks=tuple(d.strip().lower() for d in
                                 self.analyst_discover_desks.split(",") if d.strip()),
            read_tool_calls=self.analyst_read_tool_calls,
            discover_tool_calls=self.analyst_discover_tool_calls,
            x_search=self.analyst_x_search, adverse_only=self.analyst_adverse_only)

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
