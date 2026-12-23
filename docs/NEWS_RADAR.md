# News Radar — search, digests and schedules

The Tools ▸ **India News Radar** screen: search the web for a company (or a founder, or
an executive), read what comes back with a severity the desk can act on, email it, and
have it emailed on a cadence without anyone asking.

It runs in **PULSE** (`services/pulse`), reached through the gateway at `/pulse/v1/news/*`.

## Why the search runs on the server

The browser cannot call Google News or GDELT: neither sends CORS headers, so the request
is blocked before it leaves the page. The UI used to route around that through a public
proxy (`allorigins.win`) — which put the names of the companies we are looking at through
a third party nobody vetted, and broke whenever that proxy did. PULSE fetches instead:
three sources, merged and de-duplicated, and the search terms never leave PRISM.

| Source | Date range | Notes |
|---|---|---|
| Google News RSS | yes (`after:` / `before:`) | the primary source |
| GDELT | yes | structured, but rate-limits hard — `PULSE_DISABLE_GDELT=1` skips it cleanly |
| Bing News RSS | no | stays up when the other two throttle |

Any one failing is normal and never fails the search. The same story arriving from two
sources under two URLs is listed **once** (de-duplicated on the normalised headline).

### Triage — `app/news/triage.py`

Four tiers, in the desk's own words. PULSE is the authority: every article it returns
carries its `severity`, `category` and (for a context flip) the `reason`, and the screen
renders that rather than re-deciding, so a scheduled digest and a live search can never
disagree about the same headline. The UI keeps a mirror of the rules only for answers that
did **not** come from PULSE — the direct-GDELT hop, a public proxy, an offline build.

| Tier | What it is |
|---|---|
| `UGLY` | hard-adverse — fraud, enforcement, insolvency. Includes the euphemisms recovery is actually reported by: SARFAESI, NCLT, provisional attachment, lookout circular, DGGI, forensic audit |
| `BAD` | the stress ladder — SMA-0/1/2, restructuring, OTS, covenant/DSCR/DSRA breach, promoter pledge, discom dues, auditor churn, qualified opinion — plus routine litigation |
| `POLICY` | tariff and regulatory moves that name **no company at all** |
| `GOOD` | genuine wins |

**The stress ladder is kept separate from the routine watch words** so it outranks a
positive verb. "Promoter pledge *rises* to 62 per cent" contains "rises"; a rule that lets
any cheerful word win files a distress signal as good news.

#### Polarity is not a property of the headline

"Raises fresh debt" is a win for a name we are chasing and a warning about a name we have
already lent to — the borrower is levering up somewhere else, ahead of us. Six patterns
(fresh debt, OTS, share pledge, an outsized order, a stake sale, an auditor change) flip to
`BAD` / `context-review` when the caller passes `exposure=live`, each carrying the sentence
that explains the flip:

> *An OTS means a lender took a haircut — a default event, not a win.*

The **caller** decides, because the caller holds the book: the screen passes
`exposure=live` for any firm with a lending line that is not Rejected or On Hold. Triage is
applied on the way out of the cache, so one fetch serves both readings. Nothing is
auto-filed as good on a borrower.

#### Two guards

Recall without precision is a radar the desk stops reading.

- **Negation** — a negator within 70 characters *before* the keyword suppresses it, so
  "cleared of siphoning", "acquitted" and "clean chit" do not read as UGLY. The window
  matters: a "cleared" about a different matter later in the sentence must not mask a real
  arrest.
- **Word sense** — "charge" means a criminal charge, except beside "EV charging station",
  which is half this book. Same for "by default", "doing fine", "strike price". Every match
  is checked, not just the first: "EV charging firm arrested over loan fraud" is still UGLY.

Phrases match however they are punctuated, so "one-time settlement" and "one time
settlement" are the same rule.

### The policy sweep — the risk that never names the firm

A state tariff order, an ALMM revision, a change to open-access charges: none of these
mention a borrower, yet each re-prices whole exposures at once. **⚡ Policy** on a firm's
card asks each theme *against that firm's state* and files what comes back against the
firm, so triage shows which exposure the policy move touches. Themes come from
`/v1/news/config` (`policy_themes`) so there is one list, not a copy per client. A firm with
no State set is skipped — policy risk is state-scoped.

## Configuration

These were the `ATLAS_*` keys in the prototype's `atlas_config.json`. They are environment
variables now — set them in `deploy/compose/.env`, which is git-ignored, so **the SMTP key
never reaches the repo, a zip or an image**.

| Variable | Default | What it does |
|---|---|---|
| `PULSE_SMTP_HOST` | *(blank)* | SMTP relay. **Blank = email disabled**; search still works |
| `PULSE_SMTP_PORT` | `587` | 587 = STARTTLS, 465 = implicit SSL |
| `PULSE_SMTP_USER` | *(blank)* | SMTP login |
| `PULSE_SMTP_PASS` | *(blank)* | SMTP key — never the account password |
| `PULSE_SMTP_FROM` | `= USER` | the From: address |
| `PULSE_SMTP_FROM_NAME` | `PRISM Notification` | display name on the From: header |
| `PULSE_DISABLE_GDELT` | `0` | `1` skips GDELT (Google News + Bing still answer) |
| `PULSE_SCHEDULER_ENABLED` | `true` | `false` stops recurring digests firing |
| `PULSE_SCHEDULE_FILE` | `/data/pulse/schedules.json` | on the `pulsedata` volume |

Email is **optional**. With SMTP unset, `GET /pulse/v1/news/config` reports
`{"email": false}` and every email route answers 400 with *"Email is not configured"* —
a state the dialogs show plainly, rather than a failure discovered at send time.

### Setting up e-mail (Brevo, the recommended relay)

1. Create a Brevo account; under **Senders, Domains & Dedicated IPs ▸ Domains**
   authenticate `evamfinance.com` (add the DKIM + SPF records it shows).
2. Under **SMTP & API ▸ SMTP**, create an SMTP key.
3. Put the login and key in `deploy/compose/.env`:

   ```
   PULSE_SMTP_HOST=smtp-relay.brevo.com
   PULSE_SMTP_PORT=587
   PULSE_SMTP_USER=xxxxx@smtp-brevo.com
   PULSE_SMTP_PASS=<the SMTP key>
   PULSE_SMTP_FROM=news@evamfinance.com
   PULSE_SMTP_FROM_NAME=PRISM Notification
   ```

4. Recreate the service — **a container captures its environment when it is created, so
   a restart is not enough**:

   ```bash
   docker compose -f deploy/compose/docker-compose.yml up -d --force-recreate pulse
   ```

5. Prove it before relying on it: Tools ▸ News Radar ▸ **send a test email**
   (`POST /pulse/v1/news/email-test`). It reports the address it sent *from*.

Gmail works too (`smtp.gmail.com:587`) but needs an app password, and Google rate-limits
bulk sends — a transactional relay is the better fit for digests.

## Schedules

Daily or weekly, per tenant, stored as JSON on the `pulsedata` volume (a handful of rows
does not earn a schema and a migration).

**A restart never fires a catch-up digest.** A schedule whose slot passed while the
service was down is re-anchored to its next future slot — otherwise every deploy would
email whoever is on the recipient list, which is the fastest way to teach a desk to
ignore its own alerts. The scheduler also re-arms a schedule *before* running it, so a
slow or failing run is never retried in a tight loop against an inbox.

Firms with nothing to report are left out of a digest rather than listed as empty.

## The routes

All behind the gateway's `/pulse` prefix; PULSE's own front door accepts only the key the
gateway injects (`PULSE_API_KEYS`), so nothing reaches it directly from a browser.

| Route | Purpose |
|---|---|
| `GET /v1/news/search?q=&from=&to=&exposure=` | search; returns `{articles:[{title,url,source,when,via,severity,category,reason?}], sources:[…]}`. `exposure=live` turns on the context flip |
| `GET /v1/news/config` | is email configured, is GDELT on, is the scheduler running, and the `policy_themes` a sweep uses |
| `POST /v1/news/email` | search a term and email the digest |
| `POST /v1/news/email-digest` | email a digest the caller already assembled (an all-firms sweep) |
| `POST /v1/news/email-test` | send a test email |
| `GET /v1/news/schedules` | this tenant's recurring digests |
| `POST /v1/news/schedules` | create one |
| `POST /v1/news/schedules/delete` | delete one |
| `POST /v1/news/schedules/run` | run one now |

### Reading an empty search

Every search reports how each upstream fared:

```json
"sources": [{"name": "Google News", "ok": true,  "count": 7},
            {"name": "GDELT",       "ok": false, "count": 0, "error": "the source did not answer in time"},
            {"name": "Bing News",   "ok": true,  "count": 3}]
```

One source down is normal — the others answer. When **every** source fails the body also
carries a top-level `error`, and the screen shows that sentence instead of an empty list.
This is the difference between *this firm is not in the news* and *this container cannot
reach the news*, which are otherwise the same zero and the reason an all-firms sweep could
report "0 items" while nothing was actually working. A total outage is never cached, so the
next search goes back out to the network rather than replaying the failure for 15 minutes.

The desk searches the **trading name**, not the legal one: the register holds "Avana
Capital Private Limited" and the radar asks for "Avana Capital", because no headline prints
the suffix. Watch terms you add per firm are searched exactly as typed.

`/v1/scan`, `/v1/items` and `/v1/digest` are unchanged: that is the *watchlist* half of
PULSE, which files intel into the Register against the companies on the book. The News
Radar is the *ad-hoc* half — a person asking about one name, right now.

## The analyst — a reader for every story, a search desk for the names that matter

`app/news/analyst.py`. **Off until a key is set**; without one everything above works as
it always has.

The rules judge a *headline*; the name rules judge whether a headline prints a firm's
name. Neither opens the story. Measured against the desk's own morning note over twenty
days (17 Nov–6 Dec 2026) that is where the radar lost: a foreign company with the same
first name filed under a borrower, a foreign parent's insolvency printed under its Indian
subsidiary, a petition the tribunal had already dismissed still shown as live, the same
sale counted nine times — and rating rationales, exchange filings and local-language
reports that a headline search never surfaces, simply absent.

So a model that can search and open pages does two jobs.

**It reads each new story before it is filed** and answers, in the desk's method:

| Question | What it changes |
|---|---|
| Is this the firm, or a namesake? | A namesake is **set aside with the fact that tells it apart** — not filed, remembered, never read twice |
| Who did it happen *to*? | A parent's, subsidiary's or promoter's event is filed as theirs (`GROUP`), with the link in one sentence |
| What was the firm's role? | Accused, respondent, creditor, victim, impersonated — a creditor is not a debtor |
| What stage, in words that do not overstate? | "listed", "filed, not admitted", "dismissed", "signed, subject to approvals" |
| How serious? | `UGLY` / `BAD` / `GROUP` / `WATCH` / positive — or `VERIFY` / screened, which stay on the screen and out of the email |
| Is it an event the desk already has? | A second report is **counted on the event**, not filed again; a change of state is an `UPDATE` saying what changed; an old fact never sent is a `LATE FIND` |
| What is the amount? | As published, converted to crore, or "under verification" when sources differ |

Each filed story carries the reading in its payload (`analyst`): *What* happened, what it
means for *Evam*, one thing to do *Next*, and the page the analyst read. The digest email
prints those lines under the headline.

**It also searches for the firms itself — every firm every night, if the budget allows**
(`PULSE_ANALYST_DISCOVER_PER_NIGHT`; 0 = off; set it to the number of watched firms to
cover the whole book). The search desk is three desks:

- **news** — the open web and X, in English, Hindi and the state's language: adverse
  first, then financial condition, then the parent, group, subsidiaries, promoters and
  directors, then growth (funding, orders, PPAs, commissioning, approvals). It first
  settles *which registered company this is* — legal name, CIN, office, listing, parent,
  promoters and directors — and keeps that **identity card** on the firm. Every later
  reading and search is shown it, and its promoters and directors are searched by name.
- **ratings** — the agencies' own sites only (CRISIL, ICRA, CARE, India Ratings,
  Acuité): actions, outlooks, "awaiting information" advisories, with the rationale's
  reasons. These rarely reach a search engine's first page.
- **filings** — BSE, NSE, SEBI, NCLT, IBBI only: results, orders won, guarantees,
  disposals, summons, cause lists.

**A firm's first search sweeps 30 days; after that each night looks back from its last
good search, a day's overlap included** — a day or two when it runs nightly, more after a
gap (a failed search does not move the mark, so nothing is lost). The firm's event
memory makes the record build: a later report of a known matter is filed as an
`UPDATE` that says what moved (a stake extended, a petition admitted, a sale closed);
a copy is counted on the event, not filed. Firms with something adverse on file in the
last month go first, then the never-searched, then whoever was searched longest ago.
What each desk tried, what it set aside and why, and the window searched are kept on the
firm, so "nothing found" is never confused with "not looked". One firm on demand:
`POST /v1/news/monitor/scan` with `{"scope": "firm", "entity_id": …, "deep": true}`; its
answer's `search_desk` says what the search came to, or why it did not run.

### Searching on a monthly seat: the Grok Bot bridge

The search desk above is paid per call; covering the whole book that way runs to
hundreds of dollars a day. A **Grok Bot** routine on a monthly X Subscription seat
(Premium, Super or Ultra — Bot usage comes from the seat's weekly pool) can do the same
searching for a flat price. PULSE gives it work and keeps the judgement of record:

| Route (through the edge) | What it does |
|---|---|
| `GET /pulse/v1/news/bot/skill` | the Bot's instructions — the analyst's own rules and the run contract, served from the code so they never drift |
| `GET /pulse/v1/news/bot/worklist?limit=10` | tonight's next firms: public identity only (the `public_profile` door), the window (30 days on a firm's first search, then from its last good one), the events already known. A firm handed out is not handed again for `PULSE_BOT_LEASE_MINUTES`; one searched today is not due until tomorrow |
| `POST /pulse/v1/news/bot/findings` | the Bot's report for one firm, in the analyst's form |

**PULSE opens every link the Bot gives** — http(s) only, public addresses only (every
redirect checked again; never the box, the cloud's metadata service or the private
network), 15 links a report, 12 s each. A link is confirmed when the page or PDF names the firm
(by its legal, trading, former or brand name on the identity card), when it names the parent,
subsidiary or promoter the story is about and the card ties that company to the firm, or when it is a document on an official site (exchanges, SEBI, NCLT, IBBI, the rating
agencies). Anything else is filed as `VERIFY`, saying why, with the agent's own verdict
kept as `claimed`: good news held this way stays GOOD (`unconfirmed`), the rest is amber. Confirmed findings take the
analyst's road: event memory, update or repeat, dedupe, filing. It works without an API
key, and spends nothing.

The gateway lets `/pulse/v1/news/bot/*` through with no user sign-in (like the website
enquiry door); **PULSE checks `X-Bot-Key` itself**, in constant time, answers 404 while
no key of 32+ characters is set, and files only for `PULSE_BOT_TENANT`.

**The way in: an MCP connector (works on a seat without the Bot's computer).** Grok
Bot calls a *custom connector* — a remote MCP server — from its connector service, not
from the Bot's cloud computer, so a plan that gives the Bot no computer (no command line,
no credential vault) can still use it. PULSE is that server at
`POST /pulse/v1/news/bot/mcp` (Streamable HTTP, stateless: one JSON answer a POST; GET
answers 405). Three tools, the same work as the HTTP routes above:

| Tool | What it does |
|---|---|
| `get_sweep_instructions` | the rules and the run, from the code |
| `get_next_firms(limit)` | the worklist above (lease, window, known events) |
| `file_findings(firm, identity_card, items, namesakes_seen, searched)` | the report for one firm: links opened by PULSE, then filed |

Setting it up (once, in the Grok Bot desktop app): **Connect apps → Add a custom
connector**, Type **Remote HTTPS**, Server URL `https://<edge>/pulse/v1/news/bot/mcp`,
HTTP header `X-Bot-Key: <PULSE_BOT_KEY>` (not `Authorization` — the gateway reads that as
a sign-in). The edge needs a certificate a public client trusts; a self-signed one (the
test box) is refused. Then ask the Bot for a routine: *"Every night at 01:00 IST, use the
PRISM news desk connector: call get_sweep_instructions and follow it."* Test it on one
firm first. Calls come from the connector service's published addresses
(`https://cursor.com/docs/ips.json`), which the edge may allow-list.

**Every firm, every day.** The rule is that no day passes with part of the book
unswept: PULSE hands the Bot every firm due (`PULSE_BOT_FIRMS_PER_NIGHT=0`, the default).
A firm's first search covers 30 days; after that each night covers the day or two since
its last good search, which keeps the nightly cost down. To spend less of the seat's
weekly pool per firm, the Bot takes 10 firms a call (`get_next_firms`) and files them in
ONE call (`file_findings_batch`, up to 10 reports). A number in
With `PULSE_BOT_DAILY_ONLY` every firm gets the short search (one or two queries) over
the last day, and an open sweep is worked at that depth over its own window.
With `PULSE_BOT_QUIET_EVERY_DAYS=2` the agent checks a quiet firm (not a client, no adverse
news in three months, no open lead) every second night, half of them each night, over all
the days since its last check; the others stay nightly. The digest counts the resting ones
apart from any that were missed. PULSE's own feeds and searches still cover every firm daily.
`PULSE_BOT_FIRMS_PER_NIGHT` is an emergency brake only (a pool running dry). In the
account, keep Auto Top-up off (or set a monthly extra-usage cap) so a long run cannot
bill; watch grok.com/dashboard → Usage. PULSE's own nightly search (Google News, the
official sources) runs regardless; the Bot adds to it.

**In the morning digest.** A story the Bot found carries a purple **GROK BOT** tag on
its headline (GROK TASK for the e-mail route), and the firm's card counts them. The
coverage lines under the masthead say what the Bot did in the window — firms searched,
its stories in the email, the ones PULSE already had, the ones held, and whether it
whether an emergency brake stopped it. In amber: when the Bot swept fewer than all the
firms on its last night ("swept 412 of 488 firms; 76 were not swept"), and when it did
not run at all — so a lapsed seat or a dry pool is never mistaken for a quiet night.

**A second way in: the Grok app's scheduled task, by e-mail.** For a plan with no Bot at
all: `GET /pulse/v1/news/grok-task?part=1&days=30` (Admin or Management; `X-Parts` says
how many parts of 40 firms the book makes) gives a prompt to paste into a scheduled
task in the Grok app — daily, results e-mailed to a mailbox connected to PULSE's mail
reader. Firms appear by a short code (`P` + six hex), never by the Register's id. The
answer ends with a block between `PRISM-NEWS v1 BEGIN` and `END`, one JSON object a
line, so mail wrapping costs at most one finding (counted as `broken_lines`). The mail
reader hands a message carrying the block to the news monitor instead of filing it as
a conversation — only from `PULSE_GROK_MAIL_SENDERS` (default `x.ai,grok.com`, and the
internal domains, for a forward); from anyone else it is counted under *news sweep from
an unexpected sender* and left. Each message is read once. A firm the answer lists as
nothing found counts as searched; one it does not mention does not. The last sweep read
is on `GET /v1/news/monitor` under `grok_mail`. Use `days=30` the first time, then 2.

Either way: set `PULSE_ANALYST_DISCOVER_PER_NIGHT=0` so the paid search desk does not
also run, and set the seat's Additional Usage cap to $0 so a run that exhausts the
weekly pool stops instead of billing. How many firms a night fit the pool is not
published as a number — watch `GET /v1/news/monitor` (each firm's `deep` says when and
by whom it was last searched) and raise the seat tier if the book is not covered within
a few days.

### Claude as a search agent, and running it from the screen

A Claude Code scheduled task (claude.ai/code/routines) works the same worklist, sending
`X-Bot-Agent: claude`; its finds carry the CLAUDE tag. Its environment allows the PULSE
host and injects `X-Bot-Key` through a network secret (a `Bearer ` prefix is accepted).

**Run Claude now.** News Radar's *Search agents* panel has a button for Admin and
Management. It presses the task's API trigger (`PULSE_CLAUDE_FIRE_URL`,
`PULSE_CLAUDE_FIRE_TOKEN`; made in the task's Trigger → API, shown once). A run
started this way searches at most `PULSE_CLAUDE_RUN_FIRMS` firms (default 50).
PULSE enforces that limit: it stops handing out firms, and the worklist then tells
the agent to stop. A second press while a run works is refused.

**Depth: beyond PULSE's own search.** PULSE's monitor already searches each firm's name
every hour, so a full sweep by an agent is for what that search cannot find. A full
sweep covers:

- (a) the company registry;
- (b) adverse news under the legal and trading names;
- (c) Hindi **and** the state's own language, each in its script. Both are checked when
  PULSE knows the firm's state (from the identity card's CIN or registered office, else
  the desk's record) and the worklist names them in `languages`. Marathi shares Hindi's
  script, so it is told by its own words. With no state known, one Indian language is
  enough;
- (d) the promoters and directors by name;
- (e) the rating agencies' own sites;
- (f) the exchanges, SEBI, NCLT, IBBI and the courts;
- (g) the parent or group, and X;
- (h) anything else about the company: plants and projects, customers and offtakers,
  products and brands, tenders, jobs, complaints and reviews.

It needs at least 10 searches from all these angles; the point is breadth.
The agent may judge a story from its title and snippet, and opens a page only when
those leave the identity or the event unclear (the desk's decision, 11 Dec 2026).
The agent gets firms 3 at a time.

PULSE measures each full-depth report's `searched` list against this. It is a record,
not a gate: every story is filed to the Register as usual, and the firm counts as
searched. A report that falls short is answered with `"depth_ok": false` and the parts
`missing`, and the agent is told to do them and report the firm again. The run ledger
and `bot_night` count those reports as `shallow`, shown on the screen as "thin".

**What a run cost.** Claude's service reports no tokens or cost per run, and gives no
API to read them, so PULSE shows none. It keeps one record per run
(`GET /v1/news/agents`), whether started from the screen or by the schedule. Each
record holds:
- the firms reported, against the limit;
- the searches and pages the agent says it used, and searches per firm;
- stories filed, held, and already on file;
- minutes;
- a link to the run.

Usage for the whole plan is at claude.ai/settings/usage. To spend less:
- give fewer firms a run;
- leave settled firms on the daily depth (two searches);
- pick the task's model in claude.ai.

### Three promises

- **Only public facts leave.** The model is an outside service. It is sent a firm's
  public identity (names, sector, city, state, CIN, website, the directors an analyst
  listed) and the public story. It is never sent what the firm is to us, a contact read
  off a lead, an amount or a remark. `public_profile` is the one door and it is a
  whitelist; a test fails if anything else gets out. Answers are not stored on the
  provider's side (`store: false`).
- **Never invent.** A link the model gives must be on a site it opened in that call;
  one that is not is dropped and the reading says so. A found item whose link was not
  opened is held as `VERIFY`.
- **Never skip silently.** A story the analyst could not read (budget spent, the service
  down, out of credit) is filed by the rules and says *"graded by the headline only — not
  read by the analyst"*, with the reason in the desk's words (never the provider's own
  message, which can carry the account's id). The email counts them. A story the
  analyst set aside although the rules called it adverse is listed in the email with
  its reason, so a wrong call is seen. A history pass — news or official records — is
  graded by the rules and spends nothing. Three failures in a row pause the analyst for
  fifteen minutes.

A story found under the name of a contact read off a lead is never sent out: it is
graded by the rules and says why. A story the name rules refused is filed only if the
analyst opened it and confirmed it is this firm. A parent's, sister's, sponsor's or
offtaker's event is always `GROUP`, however grave. The daily re-check does not overrule
a reading that confirmed who the story is about.

### What it costs

Every answer carries its price and the analyst adds it up; at `PULSE_ANALYST_DAILY_USD`
it stops for the day (the desk's clock). Measured 7 Dec 2026 on `grok-4.7`, low effort:
a story costs **4–12 cents** to read (two to seven pages opened); one firm's search,
capped at 14 pages, about **20 cents** — uncapped it was 93 cents; the three desks
together roughly 30–50 cents a firm. **Every firm every night is a real budget**: 490
firms at ~40 cents is about $200 a day, more on the first 30-day sweep — size
`PULSE_ANALYST_DAILY_USD` and `…_DISCOVER_PER_NIGHT` together. The search desk may spend
at most 60% of the day's budget (asked-for scans included), so the reader is never left
without one. An answer with no price is counted at list price, never as free.
The default is **$1 a day** (about 10–20 stories read): the nightly searching belongs to the
flat-priced Grok Bot seat, and the paid API only reads the day's new adverse stories
(UGLY/BAD by the rules; `PULSE_ANALYST_ADVERSE_ONLY=false` reads every story again). Past the dollar, stories are graded by their headline and the digest says how many.
`GET /v1/news/monitor` → `analyst` shows today's spend, counts, and the last 25 stories
set aside with their reasons.

| Variable | Default | What it does |
|---|---|---|
| `PULSE_GROK_API_KEY` | *(blank)* | the provider key. **Blank = analyst off.** Compose also accepts `GROK_API_KEY` |
| `PULSE_ANALYST_MODEL` | `grok-4.7` | the model |
| `PULSE_ANALYST_EFFORT` | `low` | how hard it reasons |
| `PULSE_ANALYST_DAILY_USD` | `1` | the day's spend cap, dollars |
| `PULSE_ANALYST_DISCOVER_PER_NIGHT` | `0` | firms it searches for itself each night |
| `PULSE_ANALYST_FIRST_SWEEP_DAYS` | `30` | a firm's first search looks back this far |
| `PULSE_ANALYST_DISCOVER_WINDOW_DAYS` | `2` | later searches run from the last good one, at least this far back |
| `PULSE_ANALYST_DISCOVER_DESKS` | `news,ratings,filings` | which of the search desk's desks run |
| `PULSE_ANALYST_READ_TOOL_CALLS` / `…_DISCOVER_TOOL_CALLS` | `6` / `14` | pages it may open per story / per firm |
| `PULSE_ANALYST_X_SEARCH` | `true` | the search desk also checks X |
| `PULSE_GROK_BASE_URL` | `https://api.x.ai/v1` | the provider's address |
| `PULSE_BOT_KEY` | *(blank)* | the Grok Bot's secret (`X-Bot-Key`), 32+ characters. **Blank = the bridge is off** |
| `PULSE_BOT_TENANT` | `EVAM` | the one tenant the Bot's findings are filed for |
| `PULSE_BOT_BASE_URL` | *(blank)* | `https://<edge>/pulse/v1/news/bot`, written into the Bot's instructions |
| `PULSE_BOT_LEASE_MINUTES` | `180` | how long a firm handed to the Bot stays its own |

Not built yet: the reading on the News Radar *screen* (the colour and category already
follow it; the What / Evam / Next lines show in the email and in the row's payload), a
Deal-versus-Lead split of positive news, and the morning note's WhatsApp format.

## The live channel — news as it is published

The monitor searches each firm's name once a night; a name search finds a story only
once an index has it, and only under the name asked for. The live channel
(`app/news/live.py`) reads the other way round. Every `PULSE_LIVE_EVERY_S` (300 s),
all day, it reads the publishers' own feeds (the list in `FEEDS`, probed from
cipher-test on 18 Dec 2026; the ones that refuse a cloud host are listed there with
why) and a few sector-wide Google News searches with no firm name (`SECTOR_QUERIES`,
4 a read, in turn: 48 an hour beside the night's 300). It then asks one question of
each new story: does it name one of our firms?

- **Matching** is the monitor's: a cheap word test picks candidates, then `about_firm`
  decides, so a feed story meets the same test as a searched one.
- **Filing** goes through `Monitor._file_all`: the same dedupe and event memory, and the
  analyst reads an adverse story first when a key is set. The payload carries
  `seen_at` and `published_at`; the screen shows the gap.
- **Exchange announcements** (NSE's RSS) are filed only when the headline rules call
  them adverse. Their title is the company alone, so the subject is added to it.
- **Old stories** (over `PULSE_LIVE_MAX_AGE_DAYS`) are recorded as seen and not filed.
- **Official records** (SEBI, IBBI, NSE API) are read hourly, all day.
- **Failures are named**: each feed's last read, item count, newest item and error are
  in `GET /v1/news/live`, and the screen lists the feeds that are not answering.

### Leads, and the agents' natural sources

An adverse story PULSE found itself is a **lead** (`leads` on the firm's monitor
record, the last 5). The agents' worklist hands lead firms first at the `lead` depth:
take the story to its primary record (the order, the rationale, the filing), state the
firm's role and the stage without overstating it, check amounts, decide NEW, LATE FIND
or UPDATE, and look at the group and the natural sources. This is the desk's daily
method's reading step, done by an agent.

The **natural sources** are where trouble shows before a newspaper prints it:
LinkedIn (through the agent's search engine only, never signed in), X, the firm's
website, employee and customer reviews, tenders, local TV. Grok leads on X; Claude on
leads, LinkedIn and websites (`bot.FOCUS`). PULSE never opens LinkedIn or X:

- a post is filed on the agent's **verbatim quote**, and only when the quote names the
  firm (`social_refused` counts the rest);
- a red resting on one post is filed **amber** (`capped_from: UGLY`), worded as a claim;
- the **other** agent is handed the post as a lead to corroborate. The agents settle it
  between them; no person is in the loop (the desk's decision, 18 Dec 2026).

### The proof on screen

News Radar's "What the radar caught" panel counts the window's stories by who found
them first. That is whoever filed first, because a story is filed once. The finders
are the live channel, the agents, the official records and the night's name search,
with reds and ambers. The panel also gives the median minutes from publication to
filing, and the live channel's health and latest catches. A tile filters the list below.

## Rating actions and NCLT cause lists

PULSE reads two more kinds of official record, once for the whole book, and matches
them by registered name like SEBI, IBBI and NSE. Both are read hourly with the other
official sources and filed as `Regulatory` rows. Each source's last read shows in the
status with its count and anything that failed.

| Source | What PULSE reads | Graded |
| --- | --- | --- |
| CRISIL | Its rating list (JSON): 400 newest actions each pass, 1,500 once a day | Default red; downgrade, negative, not cooperating amber; else green |
| ICRA | Each new rationale page, walked forward by id | As CRISIL |
| CARE | Its rating list (JSON), 50 a page: 2 pages each pass, 8 once a day | From the rating text, as CRISIL |
| NCLT | Every court's daily cause list (PDF), each read once | Respondent in an IBC petition amber ("a petition, not an admission"); listed for liquidation or the firm's own section 10 red; petitioner amber; a 230-232 scheme green |

An NCLT match is strict. The firm's name (two words, or six letters or more) must be
followed by a company-form word or "Vs". It must be preceded by "Vs", "M/s", a number
or a column word. So "Global Medicines" never matches inside "Tvm Global Medicines
Private Limited". India Ratings, Acuité, Brickwork and Infomerics publish no list a
server can read, and the status names them as not covered.

## The agents as readers

The rules grade a story from its headline, and the paid analyst reads only adverse ones,
while it has credit. Everything else used to reach the screen unread: wins graded by a
word list, namesakes, a margin squeeze headlined "Q2 results". So the agents that search
the book also read. `GET /v1/news/bot/reading` (MCP: `get_stories_to_read`) hands out
up to 25 stories filed unread in the last 7 days (at most 30), adverse first. Each one
is leased to the asking agent for 2 hours. `POST /v1/news/bot/readings` (MCP:
`file_readings`) takes the analyst's verdict per story.

PULSE applies a verdict as the analyst's own reading would have been:

- **Re-graded.** The colour comes from the bucket, the reading is kept under `analyst`
  with `model: "Claude (agent)"`, and `read_by` says which agent read it. A story read
  as adverse moves its firm to the front of the next search.
- **Set aside.** A namesake or noise (bucket REJECT), or a repeat of an event the desk
  already has. The row is dismissed with `set_aside` (the code and the agent's reason)
  and `dismissed_by: reader`. It is never deleted, so a person can restore it, and the
  daily re-check leaves it alone.

A verdict with an unknown bucket is refused by name. A link to a page other than the
story is kept only when PULSE opens it and finds the firm named. A reading the Register
refuses goes back on the queue, and the event history is rolled back. Claude reads at
the start of each run and Grok after its worklist. The runs table counts read,
re-graded and set aside.

## The weekly deep check

The daily search is a skim: a search or two a firm. On 18 Dec the agents were found
judging almost everything that way, stories included. So each night PULSE also hands the
agent a few firms at the **deep** depth (`PULSE_BOT_DEEP_PER_NIGHT`, default 15). Each is
the full method, read rather than skimmed, over up to three months:

- at least 15 searches and **5 pages opened and read**, every address listed in `searched`;
- the natural sources: LinkedIn posts, employee reviews, tenders, local video;
- the promoters' and the group's own trouble.

Which firms, in order:

1. Clients: the Register's `lifecycle` is Onboarded, Active, Serviced or Vistaar. These
   are checked once every `PULSE_BOT_DEEP_EVERY_DAYS` (7).
2. Firms with adverse news in the last 90 days, at the same pace.
3. The rest of the book, in turn, once every 30 days.

PULSE does not read the lending tracker. Its service key may read intelligence, not deals,
so "money out" is known only through the lifecycle. A deep report short of the floor is
filed, answered `depth_ok: false` with what is missing, and handed at the deep depth
again until one meets it. A reading judged on the headline alone is counted, and the
agent is told to open the story when most of a batch was not read. The screen's Claude
row shows the week's deep checks and how many stories were opened.

### A deep sweep of the whole book

To go through every firm at the deep depth at once, open a **deep sweep**:
`POST /v1/news/agents/claude/sweep {"days": 30, "deep": true}` (Admin or Management), or
offline `python -m app.news.sweep_cli --agent claude --days 30 --deep` with PULSE stopped.

- Every firm the sweep has not covered is handed at the deep depth, clients first. The
  nightly numbers (`PULSE_BOT_PER_NIGHT`, `PULSE_BOT_DEEP_PER_NIGHT`) do not stop it; a
  run's own firm limit does.
- The window is the sweep's days, or three months for a firm never deep-checked.
- A firm is covered only when its deep check passes. A firm deep-checked in the last day
  is covered from the start.
- After three short reports a firm is covered and named in the sweep's `short` list. Its
  stories were filed each time; one firm must not hold the book open. It stays owed, and
  a later deep check that passes takes it off the list.
- Several runs can work the sweep at once. The lease stops two runs taking the same firm.
- A scheduled batch asks `GET /v1/news/bot/sweep` first (`open`, `deep`, `covered`,
  `total`, `left`) and stops at once when no sweep is open. So the batch schedule can
  fire every hour: once the sweep ends it costs nothing, and a run refused for the
  agent's usage limit is taken up by the next one after the limit resets.
- A page the agent labels as opened (`OPENED: https://…`) counts as a page. One it says it
  could not read (403, blocked, failed) does not.

## Mirror: a test box that copies production and runs nothing

One box runs the radar; a second can be a copy of it. Set `PULSE_MIRROR_OF` on the copy to
the name of the box it copies. That PULSE then starts none of its loops (monitor, live
channel, digest schedules, mailbox and Drive readers). The agents' door and every route
that would search, file, mail or spend answer **409** with the reason, and a research
request gets only a dossier the source already made. The monitor, live and agents status
carry `mirror: {of, taken_at, applied_at, revision}`, read from `PULSE_MIRROR_FILE`, which
the receive step writes. A time not known is `null`, never guessed.

The copy itself is `prism-deploy.sh mirror-send` on the source and `mirror-receive` on the
copy. Together they move the Register database and PULSE's `monitor.json` and
`presence.json`, and nothing else. The checks, the swap-back and the cron lines are in the
CHANGELOG entry "PULSE: the test box can be a copy".

## Load and cost

A search is cached for 15 minutes (`PULSE_SEARCH_CACHE_TTL_S`) and concurrent requests
for the same term are **coalesced onto one fetch** — an all-firms sweep of 300 companies,
run from three desks at once, costs one set of upstream calls, not three. The upstream
pool is bounded (`PULSE_UPSTREAM_CONCURRENCY`, default 8) so a sweep cannot fan out
without limit.
