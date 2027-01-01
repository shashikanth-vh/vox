# The mailbox reader — conversations from your work mail, on the company's timeline

Release 362. A person connects their evamfinance.com mailbox to PRISM once. From
then on PRISM reads it every hour, read-only, keeps the conversations with an
outside party, attaches each to a company, reads what it means, and files one
interaction per conversation on that company's timeline at the mail's own date.
What it cannot place waits for a person in a review queue. Opt-in: nobody's mail is
read until they connect it, and they can disconnect any time.

## For the person

* **Connect.** Account menu (top right) → **My mailbox** → choose how far back to
  read (today onwards, or 3 / 6 / 12 / 24 months) → **Connect my mailbox**. Google's
  own screen asks once for *read your email messages*; one Allow. Today also shows a
  one-line invitation until you connect, with *Not now* (hidden thirty days).
* **What is read.** Only conversations with at least one outside party. Mail where
  everyone is on evamfinance.com, newsletters, notifications, automated senders, and
  anything you label **Private** or **HR** in Gmail are never read. Spam and trash are
  skipped.
* **What is kept.** The extract (summary, what was discussed, decisions, asks,
  amounts and terms, next step, one short quote) and who took part. Not the
  mailbox: PRISM never stores your mail, and it can never send, delete or label
  anything (the permission is read-only).
* **Where it lands.** On the company's live deal, else its active lead, else the
  company itself, as an interaction of type *Email / Written Correspondence* dated by
  the latest message, under your name. Company 360 and the lead and deal timelines
  show it like a logged call. Visibility follows the usual scoping of leads and deals.
* **My mailbox** shows when it was last read, how many conversations were seen, filed,
  waiting for you or left out and why, with **Read now** and **Disconnect**.
  Disconnecting deletes the token; what was filed stays.
* **Reconnect** appears, for you alone, when Google stops accepting the permission
  (a password reset, the app revoked from your Google account, the account
  suspended). Nothing already filed is touched.

## The review queue — Tools → Review queue

A conversation the reader could not attach with confidence (no known domain, no
company name in it, or a name match too weak to act on) waits here with its
subject, the outside parties, a short excerpt and the reader's best guess. Pick
the company and **File on this company**; with *Remember the domain* ticked (the
default) the outside party's domain is added to the company's **E-mail domains** on
the client master, so the next conversation from them files itself. **Ignore**
drops it for good. Each person sees their own mailbox's queue; Admin and Management
see everyone's. Entries older than 60 days fall off.

## How it attaches a conversation to a company

| rule | confidence |
|---|---|
| an outside party writes from a domain on the company's **E-mail domains** (or a sub-domain of it) | 0.95 |
| an outside party's address is a contact e-mail the Register knows | 0.90 |
| the company's name or a news alias is in the subject | 0.70 |
| the company's name is in the conversation's text | 0.55 |

Public mail domains (gmail.com, yahoo, outlook, …) never count as a domain. Below
`PULSE_MAIL_MIN_CONFIDENCE` (0.6) the conversation goes to the queue with the best
guess attached. A conversation that grows after it was filed keeps the company it
was filed under.

## What is filed, exactly once

The conversation's identity is the first message's `Message-ID` header, which is the
same in every recipient's mailbox (Gmail's thread ids are not). One interaction is
filed per conversation, with an `Idempotency-Key` built from that identity and the
latest message, so a retry or a second connected mailbox never duplicates it. When
new messages arrive on a filed conversation, a continuation is filed ("Re: …", noting
it continues an earlier filing) dated by the newest message. A conversation whose
note carries a RED, AMBER or GREEN signal also files an **external intelligence** row
(type Email) beside the News Radar's findings, acknowledged the same way.

An interaction dated before a lead's last touch adds history only: the lead's
last-interaction date and next action are updated by an interaction at or after the
last touch, never rewound by a backfill.

## Months on file, and checking what PRISM placed (release 391)

**Periods.** Every found document is stamped with the months it covers (`meta.period`,
`{"from": "2025-04", "to": "2025-09"}`; a financial year is April–March), from its name,
its folders, or — for bank statements, GST returns, audited financials and ITRs — its
own words. The Data Register shows under those four rows:

| Row | Needed | Line shown |
|---|---|---|
| Bank statements, GST returns | the last 12 months (ending at the latest month on file when that is recent, else last month) | 9 of 12 months (Dec 2025 – Nov 2026) · missing Jun–Aug 2026 |
| Audited financials, ITR acknowledgements | the last 3 financial years whose accounts are due (ended ≥ 6 months ago) | 2 of 3 years (FY 2023-24 – FY 2025-26) · missing FY 2024-25 |

All of a company's accounts count together (one account's statements do not show
another's gaps yet). Files whose period PRISM could not read are counted on the line.

**Documents placed by PRISM** (Tools → Review queue): what PRISM placed on file and
nobody accepted yet, newest first. *Looks right* accepts it (or all shown at once);
*Move…* re-files it in another folder / row and PRISM learns: files with the same kind
of name — "Stock_AsOf_20251231.xlsx" and "Stock AsOf 20260131.xlsx" are both "stock" —
go there from then on, marked "placed by what <person> chose". Names that say nothing
("scan_0012") teach nothing.

## Placing documents — folder, row, and when a person reviews (release 390)

For every document PRISM finds (mail attachment, Drive file, link in a mail, file in a zip):

1. **Its name and folders** choose the folder (Kannan's 13) and, within it, the checklist
   row: "HDFC statement Apr-Sep.pdf" → Banking / Bank statements; "Stock Statements.zip /
   Mar-25.pdf" → Monitoring / Stock statements; "Evam sanction letter" → Sanctions /
   Sanction letter (this facility), another lender's → Banking / Existing loan sanction letters.
2. **When they say nothing**, PRISM reads the document — a PDF's first pages, a Word or
   PowerPoint file's words, an Excel file's sheet names and cells — and Sarvam chooses one
   folder and row from the fixed list (answers outside the list, or below 0.6 confidence,
   are not used). With no model, only a heading that names a row is trusted
   ("STATEMENT OF ACCOUNT", "SANCTION LETTER").
3. **Neither works** (a scan with no text, an unclear letter): it goes to *From email* /
   *From Drive* and **waits for review** — even from the team's Drive.

Placed documents are **on file · placed by PRISM** (hover: "by its name and folders" /
"read the document (0.86)"), not in review; move or reject one that is wrong. On a
REQUIRED row a found document counts once it was placed or accepted — never an unplaced one.
A person's own uploads are never moved. Row keys are the screen's (`stock`, `bs12`, `af3`…);
a found document's slot is `<row>~x_<id>`, so it never replaces a person's file.

At start-up after deploying 390, once: everything the readers filed before is placed the
same way (`place_last` in Pulse's store says what it did); documents in *From email* /
*From Drive* are read (each at most once, up to 600 per start, continuing at the next
start).

## Zips (release 389)

| A zip… | What happens |
|---|---|
| found in mail or Drive (since release 378) | opened; each document inside filed on its own |
| filed BEFORE that (one file, "Needs review") | opened once at start-up after deploying 389; the zip is then *Superseded* by its contents |
| inside a zip | opened once more; deeper ones are kept as files |
| password-protected, damaged, > 300 files or > 300 MB | kept as one file, needing review, "zip not opened" with the reason on hover |
| RAR / 7z | kept as one file |
| put on a checklist row by a person | left as the person filed it |

Each document inside goes to the folder its own name points to, else its folders inside
the zip, else the Drive folders the zip sat in, else the zip's name ("Stock
Statements.zip / Mar-25.pdf" → Monitoring & Collections). Bytes the company already holds
are linked, not copied. A document nothing places goes to *From email* / *From Drive*
and waits for review — even from the team's Drive. Junk inside (logos, .DS_Store,
calendar files) is left out and counted.

What the start-up run did is kept in Pulse's store per tenant (`unzip_last`); a run
with errors is tried again at the next start.

## Duplicates — what is filed once (release 388)

| The same… | Filed | How |
|---|---|---|
| conversation in several mailboxes (to, cc, copied in later) | one interaction | identity = the conversation's first Message-ID (References header); every message filed is remembered, from every mailbox |
| conversation, a new reply | one follow-up interaction ("Re: …") | only when a message not filed before appears |
| Gemini meeting notes (each attendee gets their own) | one meeting interaction | identity = meeting title + day |
| attachment in several mailboxes | one document | the attachment's identity (Message-ID + position + name + size) → *seen* |
| file sent again in a later mail, or also in Progressed Deals | one document | same bytes for the same company → *duplicate*, linked to the first |
| Drive file linked in mail and also read from the Drive folder | one document | same Drive file id and version → *seen* |
| edited file (new Drive version) | a new version of the same document | the Drive item's key |
| waiting item | one entry in the review list | keyed by conversation / folder, whoever's mailbox or Drive showed it |
| two passes at the same moment | once | the Register's Idempotency-Key and its per-company filing lock |

## Progressed Deals only, and the book (release 387)

Give PRISM the **Progressed Deals** link when connecting Drive (My mailbox → My Drive →
Paste a folder link → **Read only this**; or the admin's Mail & Drive reading window with
**Read only these** ticked). Only that folder is then read; other folders chosen before
stop being read, and documents already filed from them stay. A reconnect keeps it.

Each company folder inside carries its **book**: *Own Book* — Evam's own lending (a
lending deal); *Syndication* — a platform deal arranged with other lenders. The book is
on the waiting list (a chip), on the folder's mapping and on every document filed from
it (`meta.book` = `own_book` / `syndication`).

## How Drive folders are read (release 386)

Prateek's main Drive source is **Progressed Deals**, holding **Own Book** (Evam's own
lending book) and **Syndication** (syndicated deals); every folder inside those is a
company. "Client and related / CAM" holds one folder per company's CAM.

- **Folder of many companies** (Own Book, Syndication, CAM, Customer Groups…): opened;
  each folder inside is matched on its own, never "place all on one company".
- **One company's folder** — its subfolders are kinds of document (KYC, Financials, Bank
  Statement, ITR, PPA, Kannan's 01–13…): matched as a whole or waits as ONE item.
- **A group** — it holds a known company's folder (Sri Chakra holds Srichakra Polyplast):
  opened; what lies loose in it waits with the group's company as the guess, and the
  screen offers to place it all at once.
- **Names** match through spacing, typos and extra words (Docs, Updated, New, Pvt Ltd);
  a company's other name in brackets ("ANV Web Ventures (RidEV)") counts.
- The waiting list is rebuilt on every pass of that person's Drive.

## The Data Register's folders from release 414

The structure the team and Kannan proposed (Dec 2026), with Cipher added. It is defined
once, in the Register (`services/register/app/repositories/folders.py`); the screens' copy
(`services/atlas/ui/src/services/folderTemplate.ts`) is generated from it and a test fails
when the two differ.

```
Customer Provided Info
  Company Record     Borrower KYC · Guarantor KYC · Promoter KYC / <person> · Business Profile
  Business Data      FY27, FY26, FY25, FY24 …  each with:
                       Financial Statements
                       Debt Profile & Sanction Letters   (Debt Profile · Sanction Letters)
                       Project Documents & Agreements
                       Operational Data   (Stock · Bank · GST statements · Supplier & Customer Data · Order Book)
                       Customer Clarifications & Correspondence
Evam Intelligence    VOCX · PULSE · Probe · ScoreMe · Bureau reports · Lender & market inputs ·
                     Other independent reports · Cipher (CAM · IRG · Chitti)
Evam Workings        FY27 / Lending – Nov 2026      Analyst Workings · Final Sanction Letter & CAM & Spreads ·
                                                    Monitoring & Collections
                            Syndication – Nov 2026  Analyst Workings · NDA & Mandate · IM & Presentations ·
                                                    Lender-wise Submissions · Queries & Responses
                            Asset Monetisation – …  Due Diligence Docs · NDA & Mandate · Teaser & IM · NBOs · Binding Offers
To be sorted         From e-mail · From Drive
Other folders        folders people made themselves
```

Evam's own signed facility agreements (the row "Signed facility agreements") are in Project
Documents & Agreements, with the project's own contracts, under the year they are for;
CP/CS compliance and disbursement proofs are rows of Final Sanction Letter & CAM & Spreads
(decided 29 Dec 2026). The one folder added to the proposal is Monitoring & Collections.

**What is stored has not changed.** A document carries a folder code and, on a checklist
row, the row's key. The thirteen codes below are still valid: the Register says which new
folder each code and row is, so documents filed before 414, and what the readers file
today, are in the new structure with nothing moved. A document can also carry a new
folder's own code (`op_bank`, `in_probe` …): that is what an upload into a folder, an
Admin's Move and a reviewer's move write.

| Older code | A file on a row goes to the row's folder; a file with no row goes to |
|---|---|
| kyc | Borrower KYC (Guarantor KYC when its name says guarantor) |
| prom | Promoter KYC (Bureau reports for a CIBIL / bureau report) |
| ops | Business Profile (Order Book, Supplier & Customer Data by name) |
| fin | Financial Statements (GST Statements for GST returns) |
| bank | Debt Profile (Sanction Letters, Bank Statements by name) |
| proj | Project Documents & Agreements |
| deal | Lender-wise Submissions (Teaser, NBOs, Binding Offers, IM, NDA & Mandate, Lender & market inputs by name) |
| work, cam | Analyst Workings of the lending line (ScoreMe; Queries & Responses by name) |
| sanc_disb | Final Sanction Letter & CAM & Spreads (Project Documents & Agreements for a signed agreement or deed) |
| monitor | Monitoring & Collections (Stock Statements for stock and ageing) |
| corr | Customer Clarifications & Correspondence |
| meet | VOCX |

**The levels a document is not told.**

- *The year* (Business Data). A person's choice (an upload into a year's folder, an
  Admin's Move) comes first. Else the period PRISM read (bank statements, GST returns,
  accounts). Else the year the file's own name states ("31Mar2026", "01Apr26 to 19Aug2026",
  "GSTR3B_<GSTIN>_032025", "FY2324"; release 424 — before 424 the first page came first, and
  a March GSTR-3B went by its April filing date). Else the year on the first page — unless
  that year has not begun and the paper is not a projection. Else the year it was received —
  the screen then says "the paper does not say its year". A tax paper's bare "2023-24" is not
  taken from the name while the page says a year: offices differ on whether it is the
  assessment year.
- *The person* (Promoter KYC). The name read on the paper, or the one a person gave. A
  paper with no name read stays in Promoter KYC itself.
- *The deal* (Evam Workings). The lending line, syndication or asset sale the document was
  uploaded to, or an Admin chose; else the company's latest one of that kind. The folder
  is named for the month the deal was opened, under that month's financial year.

**Moving a document.** Only an Admin or Management (Management from release 418), from the
file's menu in the Data Register: *Move to folder…* — the folder, and its row, year, person
or deal. `POST /v1/documents/{id}/move`; anyone else gets 403. The move is in the audit trail (`document.moved`) and in the
document's `meta.moved`. A reviewer can still move a file PRISM placed from the Review
queue ("Documents placed by PRISM"), now to any of the new folders; PRISM learns the name.

**What the readers do.** Mail and Drive choose a folder by the rules further down (the
thirteen older codes), and the Register shows the result in its new folder. On top of
that, from 414:

- *Drive folders in the new structure.* A folder named as in the structure is that
  folder: Guarantor KYC, Business Profile, Debt Profile, Sanction Letters, GST Statements,
  Supplier & Customer Data, Order Book, Probe, ScoreMe, Bureau reports, Lender & market
  inputs, Other independent reports; under Evam Workings the folder is read with the deal
  it sits under (Analyst Workings and NDA & Mandate differ for a lending line, a
  syndication and an asset sale). Folders the older rules already read (Financial
  Statements, Bank Statements, Stock Statements, Project Documents …) keep their older
  code, so their rows still apply (a GST return in Financial Statements still reaches GST
  Statements). A level of the structure — Customer Provided Info, Company Record,
  Business Data, Operational Data, Evam Intelligence, Evam Workings — names no folder: the
  folder inside it, or the file's name, decides.
- *Year and person folders.* "FY26", "FY 2025-26" or "2025-26" anywhere above the file is
  its year; a folder directly under Promoter KYC (or Promoters) with a person's name is
  whose paper it is. Sent to the Register with the file (`meta.fy`, `meta.person`).
- *A file whose name and folders say nothing* is read (the model, as before); the list it
  chooses from is now the new folders, each with what goes in it. It is never offered
  PRISM's own shelves (VOCX, PULSE, Cipher).
- *A reviewer's move* (Review queue → Documents placed by PRISM) offers the new folders,
  and the name is learnt as before.
- Files already on record are not sorted again at the upgrade.

**The order a found file is placed in (release 417).** It stays in "To be sorted" only
when none of these says where it belongs:

1. its name and its Drive folders (the rules further down, and what a reviewer chose
   before for that kind of name);
2. the model's reading of the file's own words (`app/docs/content.py`);
3. what its first page IS, by the Register's rules (`folders.KIND_PLACE`, on the kinds
   `naming.KINDS` recognises; a scan's page and a photo are read by OCR). A paper that is
   the company's or a person's (a return, a PAN card, a net worth certificate) goes by
   whose name the page carries, and is not placed by rule when it carries none;
4. for a file with no words of its own, the model's reading of the Register's OCR of its
   first page (the ingest reply's `head`; `GET /v1/documents/{id}/head` for files filed
   before).

Files already waiting are gone through once: by the Register's background pass (step 3,
`meta.place_v`), and by Pulse at its next start (steps 1, 3, 4; `PLACE_VERSION = 416`;
files it read before and could not place are read again). A file an Admin moved, or one a
person accepted or rejected, is left where it is.

**Release 424 — what a cross-check of staging added.**

- *A name that says outright what the paper is* (`classify.sure_for`): a cancelled cheque,
  a credit rating or D&B report, a balance confirmation, a DCCO letter, "Documents asked /
  Data required", a factory licence. It places the file whatever looser word the name also
  has ("ICICI" in a supplier's cheque), and — once, at `PLACE_VERSION = 424` — moves a file a
  reader had filed elsewhere, unless the team's own Drive folder placed it or a person
  accepted or moved it. A cancelled cheque naming the company (or nobody) is its bank proof
  (Borrower KYC); one naming another party goes to Supplier & Customer Data.
- *Whose paper* (`ingest.whose_from_page`): a return, computation or PAN the name filed with
  the company's is moved to Promoter KYC, under the person, when its first page is made out
  to a person. New files at ingest; files already there by the background reader, once
  (`meta.whose_v`).
- *No lending line*: for a company with no lending deal, a sanction letter, repayment
  schedule or RTR filed under the older folders shows with the company's debt papers, and an
  analyst working under its Syndication, instead of "Lending – not started".
- *Periods* are re-read from the name first at that pass, so a period taken from a page's
  filing date before is corrected.

**A smaller copy, to send (release 418).** *Download smaller…* on a file, *Download folder*
and *Download all* ask for the largest size of each file. The Register answers with a copy
made to fit (`app/repositories/shrink.py`): the pictures in a PDF (a scanned page is one),
a picture itself, and the pictures inside a Word / PowerPoint / Excel file are drawn at a
lower resolution, step by step; a scan that still does not fit is drawn page by page.
Nothing on record changes and nothing is stored. A file with nothing to give (text, a zip)
comes as it is, and one that cannot fit comes at its smallest, and the screen says so.

**A whole company as one zip (release 437).** *Download all* and *Download folder* make one
zip of up to 2 GB (`REGISTER_ARCHIVE_MAX_MB`, default 2048). The Register writes it to a
temporary file (`prism-archive-*.zip` in its temp folder), sends it from there and removes
it; one left by a download that never finished is removed an hour later. The gateway and
the edge pass it on as it arrives, so no part of the chain holds the whole zip in memory.
The Register refuses, and says why, when the files are over the limit together or when
packing would leave under 512 MB free on its disk. While it runs the dialog says "Packing
the files on the server" and then how much has arrived; the whole thing has ten minutes.

**What PRISM itself made.** Filed VOCX conversations, PULSE alerts and IRG versions are
listed in their folders above the files (`GET /v1/entities/{id}/documents/records`):
title and date, and the source link of an alert. A CAM draft is a file in Cipher › CAM.

## Kannan's thirteen Data Register folders (release 385)

The team's decision (4 Dec 2026): Kannan's thirteen folders per company (brief v2,
28 Nov 2026). Release 384's nine folders were never deployed; 385 runs both
migrations in order and ends on the thirteen.

| # | Folder | Code | What goes in it |
|---|---|---|---|
| 01 | Company KYC & Corporate Documents | kyc | COI, MOA/AOA, PAN, GST registration, shareholding, board resolutions, ROC/MCA/PAS filings, LEI |
| 02 | Promoters & Management | prom | promoter/director KYC, profiles, net worth, personal ITRs and CIBIL, guarantors |
| 03 | Business & Operations | ops | company profiles, decks, order book, work orders, LOAs, POs, customers, operating data |
| 04 | Financial Statements & Tax | fin | audited/provisional financials, projections, ITRs, GST returns, TDS, statutory dues |
| 05 | Banking & Existing Borrowings | bank | bank statements, existing sanctions, debt schedules, SOA, CIBIL consent and company bureau |
| 06 | Projects, Assets & Security | proj | DPRs, contracts, land records, clearances, valuations, security documents |
| 07 | Funding Requests & Transactions | deal | requirements, mandate, NDA, term sheets, lender discussions, IM |
| 08 | Analyst Workings | work | spreads, models, bank statement and GST analysis |
| 09 | Credit Appraisal & Approvals | cam | CAMs, credit notes, credit queries, approvals |
| 10 | Sanctions, Agreements & Disbursements | sanc_disb | our facility's sanction, agreements, hypothecation, CP/CS, NACH, disbursement |
| 11 | Monitoring & Collections | monitor | stock statements, covenants, repayment schedules, collections |
| 12 | General Correspondence & Clarifications | corr | anything that fits nowhere else |
| 13 | Meetings & Meeting Records | meet | minutes, MOMs, meeting notes (Gemini notes themselves are logged as meetings on the timeline) |

**Nothing from the past is lost.** Codes that keep their meaning keep their code.
"Compliance & Bureau" (comp) is retired — Kannan has no such folder — and its files move
with their rows: GST returns, TDS and statutory dues to Financial Statements & Tax, the
CIBIL consent and company bureau reports to Banking & Existing Borrowings, ROC/MCA/PAS
filings to Company KYC. The promoters' KYC row moves to Promoters with its files, work
orders to Business & Operations. Migration 0035 works by checklist slot, from whatever
0033 or 0034 left; it is reversible. The 17 required items are the same 17; every new
item is optional. After 385 starts, PRISM sorts its own earlier filings once more under
these rules (never a file a person put on a checklist row; each move audited).

Drive folders named in Kannan's scheme, the nine-folder or the old six-folder names are
all read.

## Review in three views, and the reading schedule (release 383)

**Tools → Review queue** is one place for everything PRISM leaves to a person (release
408; it was "Mail review queue" plus a separate Duplicates card). Five tabs; **Needs you**
and **Duplicates** wait on a person and are counted on their tabs. Needs you shows one
list at a time: Mail conversations, Drive folders and files, Links to fetch. A Drive
group's items sit under the group's row (Show); links are listed by company, the same
link once however many mails carried it. **Add as a new company** on a Drive folder (and
**New company…** on a conversation with no company picked) adds a company PRISM does not
have yet, as Clients → Add does, and places the folder on it.

- **Needs you** — mail the reader could not place that looks like business (a likely
  company, a business domain, files or links, a real exchange); Drive folders and files
  waiting (grouped by folder); links to fetch. Below it, collapsed, **Probably not
  needed**: a lender's mail that names no client, and one short note (under 40 words)
  with no company and no files. Built-in lender domains: `PULSE_MAIL_LENDER_DOMAINS`
  (Orix, CKers, Northern Arc, ICICI, Recur, Jio Credit, AH Capital, Kotak, …); the
  **Lender** button on a sender-domain row adds one. A lender's domain never names a
  company by looking like its name.
- **Filed by PRISM** — what the reader placed by itself in the last 30 days, with why
  it chose the company (domain, contact, look-alike domain, first word, name in
  subject…). For spot-checks; nothing waits.
- **Left out** — what the reader left out in the last 30 days, by reason, with
  subject and sender only (never the text; colleagues' internal mail and Private/HR
  labels are never listed). **This one matters** sends it to Needs you.

**Documents from the team's own Drive** (customer folders in the Drive folders people
or the admin chose — Progressed Deals, Client and related…) are **On file · team
Drive**: in the Data Register, not counted as needing review, and can still be accepted
or rejected. Files from outside parties (e-mail attachments, Drive links in e-mails)
wait for review as before. Migration 0033 marks the ones filed before 383.

**Nothing is doubled when more people connect.** A conversation is one item however
many mailboxes hold it (its Message-ID): one filing, one queue entry, one Left out row
naming every mailbox. Gemini notes: one meeting per title and day. Attachments: one per
message part. Drive: one per file id, and a waiting folder is one item whoever's Drive
reached it. The Register keeps one copy per company of the same bytes (linked as
another source). The activity report counts each under the first mailbox that filed it.

**Reading schedule (firm-wide).** Employees → Mail & Drive reading → *Reading schedule*:
every 1, 2, 4, 6, 12 or 24 hours, or daily at up to six times (IST, e.g. 09:00, 18:00).
Admin and Management only; it applies to every mailbox and Drive, whoever connected
them. A mailbox still reading its history (or owed conversations) is read hourly until
it has caught up; *Read now* always works. Each person's dialog shows the schedule and
the next read.

## Keeping the review lists short (release 381)

**Review queue.** A conversation reaches the queue only when no rule places it
and it is not obviously a service provider's:

- *Release 409, less waiting for a person:*
  - **A company the subject writes out that PRISM does not have** ("Funding Proposal |
    Dexler Energy Private Limited") is told to the queue (`named`). Such a conversation is
    never "a lender's mail that names no client", and a name found only in its text is not
    offered as a guess. The queue lists these companies once, with the conversations and
    Drive folders that wait for each: **Add to PRISM and file all** adds the company and
    places them. A name one typing slip from a company PRISM has ("KVGGN Synergy" for
    "KVGGN Synrgy") is that company, not a new one; the firm's own name is never offered.
  - **A text that names several of PRISM's companies** (a lender's list of cases, a
    credit-committee agenda) carries no guess; the queue shows which companies (`several`).
  - **The queue is read again whenever the book changes** — a company added (under Clients
    or from the queue), renamed, or given an alias or a domain — and once after each
    release that changes the rules. What can now be placed is filed, what is now left out
    leaves the queue, the rest keeps waiting with its guess refreshed. A conversation a
    person sent to the queue ("This one matters") is never taken off by a rule. Nothing is
    taken off the queue before it is read again, so a conversation Gmail cannot return for
    a few passes keeps waiting.
  - **Left out, never queued:** a conversation whose every outside party is a machine's
    address (no-reply, notices, mailer-daemon: colleagues passing round a temporary
    password); privacy-policy and terms notices; temporary or new passwords; support
    tickets (`[#20230390476] …`), their satisfaction surveys and portal log-in errors, when
    nothing names a company; and a message that is only the join block of a Teams, Meet or
    Zoom call ("meeting invitation": one that says what the call is about is kept).

- *Placed by itself now:* a sender's domain that looks like exactly one company's
  name or code (`inframat.in` → Inframat Alloys — the domain is then added to the
  company, so later mail files at once), and a company's distinctive first word in the
  subject ("Draft Head of Terms - Lithina") when no other company starts with that
  word and the word is not a common one (Green, Solar, Shree…). Two companies' words in
  one subject stay a guess for a person.
- *Left out (counted, never queued):* one-time passwords and verification codes,
  vendor feeds ("MCA Daily Highlights", "Weekly Recap", "Information update you
  requested … is complete"), and mail naming no company from a **service domain**:
  `PULSE_MAIL_SERVICE_DOMAINS` (default questoffices.com, zaggle.info,
  privatecircle.co.in, transunionapps.com, transunion.com, scoreme.in, probe42.in,
  tracxn.com) plus any domain someone chose in the queue with **Ignore all from
  @domain** (the queue's top shows the domains most of it comes from). Mail from those
  domains that names a company is still filed. Undo: `/v1/mail/ignored-domains/remove`.
- After deploying 381 every mailbox reads its queued conversations again once, so the
  new rules apply to what already waits (a few passes for a long queue).

On Prateek's queue of 4 Dec (383 waiting) these rules would have placed 104, left out
167 as service mail, and left about 112 — mostly lenders' mail that names no client
(Orix, CKers, Northern Arc, ICICI…) and clients not yet in PRISM.

**Documents needing review.** In a company's Data Register each folder shows how many
files wait, and **Accept all needing review** accepts the folder's waiting files in one
go (the same checks as one by one: not a file you uploaded, not already decided; each
acceptance is audited). More of the team's folder names now choose the Data Register
folder (Stock Statement, Work Order, LOA, PO, TDS, PAS filing, SLD, GA layout, PVsyst,
property papers, net worth, computation…).

## Google Workspace: an admin chooses whose mail is read

Release 380. Instead of each person clicking *Connect my mailbox*, an Admin or
Management user opens **Employees → Mail & Drive reading** and ticks the people whose
mailbox (and Drive folders) PRISM reads. It works through Google Workspace's
*domain-wide delegation*: Google lets PRISM's service account read Gmail and Drive
read-only as each chosen user. Nothing changes for the person except a note in their
*My mailbox and Drive* dialog ("Read by your admin"); they cannot disconnect it — the
admin stops it.

**One-time setup**

1. **Google Cloud console**, the project that holds PRISM's sign-in client:
   - IAM & Admin → Service accounts → *Create service account* ("prism-reader", no
     roles) → open it → Keys → *Add key* → JSON. A file downloads.
   - APIs & Services → Library → enable **Gmail API** and **Google Drive API**.
   - If the organisation blocks key creation (policy
     `iam.disableServiceAccountKeyCreation`), a Cloud org admin must allow it for this
     project.
2. **PRISM server**: copy the file to `deploy/compose/pulse-secrets/workspace-sa.json`,
   give it to the user PRISM runs as inside the container, and restart `pulse`:

       cd deploy/compose
       sudo chown "$(docker compose run --rm --no-deps --entrypoint id pulse -u):$(docker compose run --rm --no-deps --entrypoint id pulse -g)" pulse-secrets/workspace-sa.json
       sudo chmod 600 pulse-secrets/workspace-sa.json
       docker compose up -d pulse

   (A `chmod 600` by your own login alone leaves PRISM unable to read it; the panel
   then says so and prints the chown to run.) It is mounted read-only; it is
   git-ignored and the release build refuses any zip that carries it.
3. **PRISM → Employees → Mail & Drive reading**: the window now shows the service
   account's **Client ID** and the two **scopes** with copy buttons.
4. **Google Admin** (admin.google.com, a super-admin): Security → Access and data
   control → API controls → *Manage domain-wide delegation* → *Add new*: paste the
   Client ID and the scopes
   `https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/drive.readonly`.
   It can take a few minutes to apply.
5. Back in PRISM: pick a person under *Test with* → **Check access** — Gmail and Drive
   should both say *allowed*.

**Choosing people**

- Tick people and **Read mail of selected** (with how far back: 3, 6, 12 or 24
  months), or **Read mail** on one row. PRISM opens the mailbox at once to prove it
  works, then the first pass starts. Someone who had connected their own mailbox is
  *switched to admin reading* and keeps everything read so far.
- **Read Drive / Add folders**: paste the links of the folders that hold customer
  folders (e.g. Progressed Deals) in that person's Drive. Even with no folder, Drive
  links in a Workspace mailbox's mail are opened as that person.
- **Stop mail / Stop Drive**: nothing more is read; what was filed stays.
- Only addresses in `PULSE_MAIL_INTERNAL_DOMAINS` (evamfinance.com) can be chosen —
  never a customer's. Labels in `PULSE_MAIL_EXCLUDE_LABELS` (Private, HR) are never read.
- If Google refuses (the delegation was removed, the user was suspended), the row says
  why under *Needs attention*, and PRISM tries again every 6 hours.

**Who can do it**: Admin and Management (the Employees master's permission); every
change is logged with who made it. Removing the entry in Google Admin stops all
Workspace reading at once.

## What happened with one person's mailbox and Drive — the activity report

On the PRISM server, from the release folder:

```
python3 deploy/mailbox-report.py prateek@evamfinance.com            # everything
python3 deploy/mailbox-report.py prateek@evamfinance.com --since 2026-11-01
```

It reads the running database and Pulse's memory (nothing is changed) and writes
`prism-activity-<name>-<date>.html`: the conversations and meetings logged as
interactions and the documents filed, company by company; and what waits for a
person — the Review queue, Drive folders and files waiting, the Fetch list, and
filed documents still marked *Needs review*.

## Meeting notes (Gemini) — filed as meetings

Release 378. The notes Google Meet's Gemini mails after a meeting ("Notes: “Acme Solar
<> Evam” Dec 3, 2026", from gemini-notes@google.com) are not skipped as automated mail:
they are filed as a **Virtual Meeting / Video Call** interaction on the company, dated
the meeting's day, with the summary, decisions, amounts and next step read from the
notes, and the outside invitees as attendees.

- **Which company:** an outside invitee's address in the notes (acmesolar.in → Acme
  Solar), else the company's name in the meeting's title. A name only inside the notes
  is a guess: the meeting waits in the Review queue as "Meeting: …".
- **Internal meetings** (no outside invitee, no company in the title — a pipeline
  review, a catch-up) appear under each company their notes name, as an *Internal*
  meeting (release 439). One entry per company, and each keeps to that company's part:
  what was said about it, what was agreed, the next step. The whole notes are searched,
  by the names in the client master and by a company's own first word written as a name
  ("Inframat"). A meeting that names no company is left out and counted as *internal
  meeting notes*; one that names more than six waits in the Review queue. Labels and
  subjects that are never read still apply. `PULSE_MAIL_INTERNAL_MEETINGS=false` leaves
  every internal meeting out.
- **Once per meeting:** every attendee gets their own copy of the notes; the meeting
  (title and day) is filed once — also when all the attendees' mailboxes are read at the
  same moment (release 439: one copy of a conversation is read at a time, the others
  wait and find it filed).
- **The notes' links** (the notes document, the recording) are Evam's and are never
  filed in the Data Register.

## Attachments — into the company's Data Register

Release 370. When a conversation is filed, the files attached to it are filed too, in
the same company's Data Register: PDFs, Office files, CSVs, zip archives (opened —
see below) and attached images such as scanned KYC (inline images and small pictures —
signature logos — are left out, and so are calendar invites). Each lands in the folder
its name points to (a bank statement under *Banking & Debt*, a GST return under
*Compliance & Bureau*, …) or under **From email**, marked *Needs review*. Nothing
fills a checklist row by itself.

**Zip files are opened (release 378).** Each document inside a zip — from an e-mail,
a Drive folder or a Drive link — is filed on its own, in the folder its inner folder or
name points to; when neither says anything, the zip's name decides ("KYC set.zip /
scan_0012.pdf" → KYC). Junk (`__MACOSX`, `.DS_Store`), logos and calendar files inside
are left out; a zip inside a zip is opened once more. Each inner file is checked for
duplicates against what is already on file. A zip is kept as one file when it cannot be
opened safely: password-protected, damaged, more than 300 files, or more than 300 MB
unpacked. RAR and 7z files are kept as one file.

The same attachment in five people's mailboxes is fetched once and filed once: its
identity is the message's `Message-ID` plus the part's position, name and size. A
mailbox connected before release 370 is gone over once (300 conversations a pass) to
file the attachments of what it had already filed — within the window chosen at
connect, e.g. 12 months.

## The Drive reader — each analyst's customer folders

Each person connects their Drive once, in the same dialog (account menu → **My mailbox
and Drive** → *My Drive*): **Connect my Drive and choose folders** asks Google once for
read-only Drive, then Google's own folder picker opens and they tick the folders that
hold their customers — one or several, in My Drive, a Shared drive or Shared with me.
*Choose more folders* adds others later (up to 10); a folder's link can also be pasted.
Nothing is read until a folder is chosen. Every hour:

* each folder inside it is matched to a company by its name (the client master's name,
  the legal name without Pvt Ltd, the company code, or a news alias). A folder whose
  name does not clearly name ONE company waits under **Tools → Review queue →
  Drive folders waiting**; saying which company it is happens once, remembered by the
  folder's id (renaming it later changes nothing). *Ignore* = never read;
* each matched folder is read, subfolders too (five levels), and every file is filed in
  the company's Data Register in the folder its Drive subfolder or name points to
  ("Financials/FY25/…" → *Financials*), else **From Drive**. Google Docs, Sheets and
  Slides are exported (PDF / xlsx). Files beside the customer folders are not read;
* a file is downloaded only when new or changed. An edited file becomes a **new
  version** of its document (the old one is kept as superseded). A file deleted from
  Drive stays in the register.

## What is left out, and what is masked (release 371)

From Kannan's brief v2 (28 Nov 2026), on top of the rules above:

* **Left out by subject:** Evam's fee records (fee invoices, requests, pipelines),
  multi-customer trackers (collections MIS, portfolio reports, deal / pipeline
  trackers), PRISM's own mail (digests, notifications), calendar replies. An extra
  regex can be added with `PULSE_MAIL_EXCLUDE_SUBJECTS`.
* **Left out when nothing names a company and** every outside party is on a personal
  address (gmail.com, yahoo, outlook, rediffmail…), or the subject is service or
  marketing mail (trial ending, verify your account, welcome to, password reset,
  newsletter, webinar). A promoter on Gmail who names the company is still filed.
* **Left out when it says nothing new:** a conversation whose every message is a
  short chaser, acknowledgement or thank-you with no file.
* **Attachments left out:** Evam's own fee invoices and PRISM draft CAMs — only when
  WE sent them; a customer's own invoices are its data.
* **Masked** in everything kept from a mail (the interaction, the extracted fields, the
  review queue): bank account numbers (last 4 digits kept), Aadhaar numbers, OTPs and
  passwords. Amounts are not touched.

## Links in mail, and the Fetch list

A filed conversation that links to a **Google Drive** file or folder (a data room) has
it opened with the Drive connection of the person whose mailbox it is, and the files are
filed like attachments — as Drive items, so the Drive reader and the mailbox reader agree
on their identity and never file one twice. Links PRISM cannot open — **SharePoint,
OneDrive, Zoho WorkDrive, Dropbox, WeTransfer, Box, Read AI / Otter reports** — and Drive
links that are not shared with the mailbox owner, or whose owner has not connected Drive,
go on the **Fetch list** (Tools → Review queue): company, service, who sent it and
why it could not be opened. Someone asks the sender for the file and dismisses the line.
Drive items on the list are tried again every six hours.

## Drive folders laid out by group

The Drive reader finds the company folders under each folder a person names, however
they are grouped: a folder whose name is a container ("01 Customer Groups", "02
Standalone Companies", "03 Asset Markets Transactions", "Clients") or a group holding
company folders ("Srichakra" → "Srichakra Polymers") is read one level down, up to two
levels. Folders that are not customers are skipped: the register's logs, prospect lists,
the pending-identification pile, archives and templates. A person can name more than
one folder (*Add another folder*). Kannan's 13 folders per company map to the Data
Register's folders (01–02 → KYC, 03/07/09/10 → Deal Documents, 04/08 → Financials,
05/11 → Banking & Debt, 06 → Project & Technical; 12–13 by the file's name).

## Drive folders laid out by kind of document (release 375)

Some teams file by **kind of document first** — "Client and related / NDA's / Oxyzo",
"Mandate letters / Oxyzo", "Credit Notes / Final Credit Notes / MFT.docx", "Progressed
Deals / Syndication / WOG" — the opposite of Kannan's company-first layout. The reader
handles both:

* a folder whose name matches no company but names a kind of document or a deal stage
  (NDA, mandate, credit, CAM, MOM, minutes, site visit, reports, letters, agreements,
  sanctions, term sheets, KYC, financials, legal, progressed, syndication, lending,
  leasing, deals, pipeline, live, closed, …) is opened, up to three levels deep;
* the kind of document above a company folder counts when choosing the Data Register
  folder ("NDA's / Oxyzo / x.pdf" → Deal Documents);
* a **file outside any company folder** is tied to the company its name names (company
  name, legal name, code or alias, as for folders); otherwise it waits under *Drive
  folders and files waiting* for a person to say which company, once;
* the same company under several kind folders is mapped once per folder; duplicates
  between them are caught by the register as usual.

## One copy per company

Both readers file through one register door, `POST /v1/entities/{id}/documents/ingest`,
which decides under a per-company lock:

| outcome | when | what happens |
|---|---|---|
| `seen` | this exact source item was filed before | nothing |
| `duplicate` | the company already holds these exact bytes (any source, or a person's upload) | the source is linked to that document; no copy |
| `version` | a new revision of a Drive file filed before | filed in the same place, supersedes the old one |
| `new` | none of the above | filed in the suggested folder |

A document a person removed or rejected is not brought back by the same file arriving
from another mailbox. Every source is recorded (`document_sources`, migration 0032), and
the Data Register shows **E-mail** / **Drive** tags on each file with every place it was
seen on hover. A person uploading a file the company already holds is told where it is
("already on file as … in Financials") instead of creating a second copy.

### The log and its brief (release 427)

Every conversation the reader files becomes an entry on the company's timeline. **Documents
› Evam Intelligence › VOCX** (named VOX before release 435) opens on the company's VOCX
conversations, under one brief of its whole timeline — e-mails, calls and meetings as well.
The folder's count is its VOCX conversations; **E-mails**, **Phone calls** and **Everything**
beside the list show the rest.

The brief is written with Sarvam, by PULSE, on the key the mail reader already uses. It is
asked for when somebody opens the folder and the brief is missing or older than the log; it
appears about a minute later. It says where things stand, where it stands with each lender,
the open next steps and what to watch, and under it: when it was written, from how many
entries, and how many were added since. **Write again** asks for a fresh one.

If the brief does not come: the panel shows Sarvam's own reason (no key, no credit, an
outage) with **Try again**; "Still waiting after ten minutes" means PULSE is not running or
`PULSE_BRIEFS_ENABLED` is off. Settings, all optional: `PULSE_BRIEFS_ENABLED` (true),
`PULSE_BRIEFS_TICK_S` (45), `PULSE_BRIEFS_BUDGET_CHARS` (14000) and
`PULSE_BRIEFS_CHUNK_CHARS` (9000) — how much of a log one Sarvam request reads, and the size
of the parts a longer log is read in.

**What the brief holds (release 435).** A long log is read in parts; each fact taken from it
names the organisation it is about, and the facts are gathered by organisation before the
brief is written. So:

- *Where it stands with each* lists every lender in the log, from the first month to the
  last, each with the dates it was first and last heard of. A lender the writer passes over
  is still listed, with the last fact logged about it and no stage. People — a guarantor, the
  company's officers, a banker by name — and the company itself are never listed.
- *How it got here* is the handful of events that moved the financing, in order of date.
- *Open next steps* come newest first, each with the entry it is from; one that is ten days
  or more older than the log's last entry is marked **check it is still open**.
- An entry whose next step says there is none ("None stated…") has no next step.

What the brief cannot do: it is as right as the entries under it. An entry that misreads its
mail, or a VOCX note with a wrong day, is carried into the brief as written.

**PULSE** in the same place shows the news about the company. From release 438 the list is
what **Tools › PULSE** lists when the company's name is searched there — the same search, the
same results and grades — with *All / Good / Bad / Ugly* chips above it. Stories PULSE has
filed for the company that the search does not return are added when they name the company
(official records always are). Filed stories that do not name it — the monitor also files
namesakes — are folded under the list, never mixed in.

### Whose paper it is (release 426)

Under Promoter KYC a paper goes into its person's folder. The person is, in this order: the
one a person chose (`meta.person`); the one the file's name means among the people already
known for the company, or a full name spelt out in it (`persons.match`, `persons.from_name`);
the name read off its first page (`meta.person_read`). Spellings of one person are one folder
(`persons.canonical`). "Known" are the names on the company's promoter, guarantor and tax
papers only — a first page of anything else yields "names" such as "HDFC Bank" or "Mobile No".

A reader-filed PAN, return or computation in the company's folders whose name means a known
person, and any Aadhaar or passport, is shown in Promoter KYC (`folders._whose_by_name`). A
person's upload, and a file a person moved or accepted, stay where they are.

### Everyone connected at once (release 425)

With every analyst's mailbox and Drive connected, one paper is seen many times: in each
recipient's mailbox (To and CC), in forwards, and in the shared Drive folder through each
person's Drive. It is filed once:

| Seen again as | Known by | Answer |
|---|---|---|
| the same mail in another mailbox | the mail's Message-ID + the attachment's position | `seen`: nothing new |
| the same Drive file through another person's Drive | Drive id + version | `seen` (not even downloaded again) |
| a forward, a renamed copy, a person's upload | the bytes | `duplicate`: linked as a source |
| saved again, exported again, downloaded on another day | the content (download stamps left out) | `duplicate` |
| an edited Drive file | Drive id, new version | `version`: replaces the old one |

The folder is not the first arrival's for good (`ingest.later_folder`): an unsorted file takes
the folder a later source gives, and a reader's own placing gives way to the folder the team
keeps the file in on Drive (`meta.team_folder` and `meta.folder_placed`). Order of connecting
therefore does not matter; connecting Drive first only means fewer files wait in "To be
sorted" in the meantime.

### By content, not only bytes (release 401)

The same document very often arrives with different bytes: downloaded again as
"… (2).xlsx", re-saved by Excel, mailed by one person and put in Drive by another. The
register now fingerprints what a file SAYS (`documents.content_key`, migration 0037):

| format | what is compared |
|---|---|
| Excel (.xlsx, .xls) | every filled cell's value and position |
| Word, PowerPoint | the text, and the pictures inside (same words with different charts are two documents) |
| PDF with text | the text |
| text, CSV | the text |
| scanned PDF (no text) | no key — small pictures of up to 8 pages (`documents.scan_print`) |

Formats are never mixed: a Word file and its PDF are both kept.

### Viewing a file in place (release 411)

**View** in the Data Register, a click on a file's name there, and the Documents explorer's
preview all show the file where you are. PDFs, pictures and text files are the file itself.
Word (.docx), Excel (.xlsx, .xlsm, .xls) and PowerPoint (.pptx) files are a *reading view*
made by the Register (`GET /v1/documents/{id}/rendition`): what the file says, as text and
tables — not its fonts, colours, charts, pictures or page layout. Hidden sheets are not
shown; a workbook shows the values Excel last saved (a file never opened in Excel after a
formula changed shows what was saved). Long files are cut (500 rows, 40 columns, 15 sheets,
1,500 paragraphs) and say so. Old .doc and .ppt files, password-protected files and
anything else offer **Download**. The answer is plain text structure, never HTML, so
nothing in a file can run in the browser; read access is the same as for the file's bytes.

### A name for a file whose name says nothing (release 410)

"document (8).pdf", "scan0012.pdf", "IMG-20240312-WA0007.jpg", "New Microsoft Excel
Worksheet.xlsx": a file whose name is only generic words, numbers and dates is named from
its **first page** — the text, or OCR for a scan or a photo. A month alone is a name
("April-25.pdf" among bank statements) and is left as it is.

A PDF's first page is read in the order it looks, by position — many store the heading
after the table (release 413).

The name is *what it is - whose - when*:

- **What**: about seventy kinds of paper are known by their own heading words (ITR-V,
  Form 26AS, GST registration, GSTR-3B, PAN, Aadhaar, certificate of incorporation, auditor's
  and directors' reports, balance sheet, bank statement, sanction letter, MCA forms, …). The
  one nearest the top of the page wins; everyday words only count near the top.
- **Whose**: the bank on a statement or sanction; a person or another company only when
  the page is NOT about the company the file is filed under ("… - Inframat Industries
  Private Limited" inside Inframat Alloys' folder says the file is a group company's).
- **When**: the assessment year, financial year, month or dates the page states.
- When no kind fits, the page's own heading (or a letter's "Sub:" line) is the name, only
  if it reads as a title. A table, an OCR smear or a sentence gives no name: the file keeps
  its own.

Never in a name: Aadhaar, PAN, account or acknowledgement numbers. Two different files that
read alike get "(2)", "(3)". The name the file came with is kept (`meta.original_name`),
shown under the new one ("came as document (8).pdf"), still found by search, and one click
puts it back (the file's details → **Use the name it came with**); PRISM then leaves that
file alone. Downloads carry the new name. New files are named as they are filed (mail,
Drive, a person's upload); files already on record are named by the background pass that
reads every file (`REGISTER_DEDUPE_INTERVAL_S`), a few hundred an hour where OCR is needed.
Rules only — no model is called.


* **Arriving** (ingest, and a person's upload): a file with the same content as one the
  company holds is a `duplicate` (linked, no copy — `matched_by: content` on the source);
  a person uploading it is told where it is ("a file with exactly the same content is
  already on file as …").
* **Damaged PDFs are repaired** before anything else: a PDF wrapped in a Java envelope
  (some portals deliver ITRs this way; header `AC ED 00 05`) is unwrapped, and a PDF
  padded with zero bytes after its end is trimmed. `meta.repaired` says how; for a file
  already on record the repaired bytes are stored beside the old object, which is kept.
* **Already on record**: the register's background pass (every `REGISTER_DEDUPE_INTERVAL_S`,
  default 1800; 0 = off) reads every live document once, then FOLDS same-content (or
  same-bytes) copies of one company into the best one: accepted first, then one on a
  checklist row, then one in a proper folder, then a person's upload, then the earliest.
  The other copies become *Superseded* by it (`meta.duplicate`: of, was, how), and the one
  kept gains their sources. A copy on a DIFFERENT checklist row is left alone.
* **Scans (release 405)**: a scanned PDF has no text, so PRISM draws its pages (up to 16)
  and reads the numbers off three of them by OCR. Two scans are the same only when the
  pages look the same AND those numbers agree (≥ 80 % on every page read). Same-name scans
  whose numbers could not be read well enough are asked about; anything else is a
  different document. Files with the same name but different content (versions, other
  months) are never duplicates.
**Tools → Review queue → Duplicates** shows per company what was folded (each can be **Put back** — that
pair is then never folded or suggested again) and what is **To check** (keep one and
remove the others, or "They are different documents"). **Check now** reads one company's
files at once instead of waiting for the background pass.

Routes: `GET /v1/documents/duplicates/overview`, `GET /v1/documents/duplicates/company/{id}`,
`POST /v1/documents/duplicates/check?entity_id=`, `POST /v1/documents/duplicates/keep`,
`POST /v1/documents/duplicates/not-same`, `POST /v1/documents/{id}/unfold`. The older
`GET /v1/documents/duplicates` (same-bytes groups, Admin / Management) remains.

## Set-up, once

1. **Google.** In Google Cloud, the OAuth client the login button already uses
   (`GOOGLE_SSO_CLIENT_ID`) needs its **client secret** on the box, and the consent
   screen published as **Internal** to the evamfinance.com workspace. In Testing
   mode Google expires every refresh token after seven days and people would be asked
   weekly; an Internal app needs no Google review for the read-only Gmail scope. Add
   the Gmail API to the project if it is not enabled.
   **For the Drive reader (release 370):** enable the **Google Drive API** in the same
   project, and add the scope `https://www.googleapis.com/auth/drive.readonly` to the
   consent screen's scopes (Data access → Add or remove scopes).
   **For Choose folders (release 372):** enable the **Google Picker API**, create an
   **API key** (APIs & Services → Credentials → Create credentials → API key) restricted
   to the Google Picker API and to PRISM's web addresses (HTTP referrers, e.g.
   `https://<prism-host>/*`), and note the project NUMBER (Dashboard → Project info).
   In `.env`: `GOOGLE_PICKER_API_KEY=` and `GOOGLE_PROJECT_NUMBER=`. Without them people
   paste a folder link instead.
2. **`.env`** in `deploy/compose/`:
   ```
   GOOGLE_SSO_CLIENT_SECRET=<the client's secret>
   # optional
   PULSE_MAIL_ENGINE=sarvam:sarvam-105b-conversations   # the default
   PULSE_MAIL_TOKEN_KEY=           # blank = a key file generated on the pulse volume
   PULSE_MAIL_INTERNAL_DOMAINS=evamfinance.com
   PULSE_MAIL_EXCLUDE_LABELS=Private,HR
   PULSE_MAIL_ENABLED=true
   ```
   The model that reads mail and meeting notes is **Sarvam** (`sarvam-105b-conversations`,
   `SARVAM_API_KEY`) — the desk's choice, Dec 2026 (release 378). Pulse is not given a
   Claude key. Without `SARVAM_API_KEY` reading pauses (nothing is lost) until the key is
   set. One model call per conversation, about 2–4k tokens each. Filing documents
   (attachments, Drive files, zips) uses no model at all.
3. `./prism-deploy.sh upgrade …` then recreate `pulse`, `gateway`, `register`, `ui`.
   Migration 0031 adds `email_domains` to the client master.
4. **Tell people.** Reading a work mailbox is a company decision as much as a
   personal one: a short note on what is read, what is kept and who sees it, before
   the first person connects.

## Settings

| `.env` | default | meaning |
|---|---|---|
| `PULSE_MAIL_ENABLED` | true | off = no Connect, nothing read |
| `PULSE_MAIL_ENGINE` | sarvam:sarvam-105b-conversations | the model that reads a conversation (`auto` = Sarvam if its key is set, else stub; never Claude) |
| `PULSE_SARVAM_MAX_TOKENS` | 4096 | Sarvam's answer budget; doubled (to 16k) when it reasons past it |
| `PULSE_MAIL_ENGINE_CONCURRENCY` | 3 | Sarvam calls at once |
| `PULSE_READER_FILES_AT_ONCE` | 4 | Files downloaded and handed in at the same moment, per reader (mail, Drive), over everyone's passes together (release 442) |
| `PULSE_MAIL_INTERVAL_S` | 3600 | each mailbox is read this often |
| `PULSE_MAIL_MAX_THREADS_PER_RUN` | 150 | per mailbox per pass; the rest wait an hour |
| `PULSE_MAIL_BACKFILL_PAGES_PER_RUN` | 3 | history pages (100 conversations each) per pass |
| `PULSE_MAIL_INTERNAL_DOMAINS` | evamfinance.com | who counts as "us" |
| `PULSE_MAIL_EXCLUDE_LABELS` | Private,HR | Gmail labels never read |
| `PULSE_MAIL_MIN_CONFIDENCE` | 0.6 | below it, the queue |
| `PULSE_MAIL_QUEUE_DAYS` | 60 | queue entries older than this fall off |
| `PULSE_MAIL_TOKEN_KEY` | (key file) | Fernet key for the tokens at rest |
| `PULSE_MAIL_ATTACHMENTS` | true | file the attachments of filed conversations |
| `PULSE_MAIL_ATTACHMENT_BACKFILL_THREADS` | 300 | per pass, for mailboxes connected before 370 |
| `PULSE_MAIL_LINKS` | true | open Drive links in filed conversations; others to the Fetch list |
| `PULSE_MAIL_EXCLUDE_SUBJECTS` | (none) | an extra regex of subjects never read |
| `PULSE_DRIVE_ENABLED` | true | off = no Drive Connect, nothing read |
| `PULSE_DRIVE_INTERVAL_S` | 3600 | each Drive is read this often |
| `PULSE_DRIVE_MAX_FILES_PER_RUN` | 300 | downloads per person per pass; the rest wait |
| `PULSE_DRIVE_MAX_DEPTH` | 5 | subfolder levels read under a customer folder |
| `PULSE_DRIVE_MIN_CONFIDENCE` | 0.75 | a folder name matched below this waits for a person |

## The routes (through the gateway, `/pulse/v1/mail/…`)

| route | who |
|---|---|
| `GET /me`, `POST /connect`, `POST /disconnect`, `POST /read-now` | the signed-in person, their own mailbox |
| `GET /queue` | the person's own items; Admin / Management everyone's |
| `POST /queue/attach`, `POST /queue/ignore` | `log_interaction` gate; own items, or Admin / Management |
| `GET /coverage` | `edit_employee` gate: Admin / Management |

The Drive reader's routes, `/pulse/v1/drive/…`: `GET /me`, `POST /connect`
(`{code, folder}`), `POST /folder`, `POST /disconnect`, `POST /read-now` for the person's
own Drive; `GET /queue`; `POST /queue/map` (`{folder_id, entity_id}`) and
`POST /queue/ignore` behind `upload_remove_documents`; `GET /coverage` behind
`edit_employee`.

The reader's memory is `/data/pulse/mail.json` on the pulse volume (connections,
what was filed, the queue) with the tokens encrypted; `mail.key` beside it is the
key when `PULSE_MAIL_TOKEN_KEY` is blank. Neither is in any backup set by default:
a lost volume means people connect again, and what was filed is in the Register.


## A growing desk (release 442)

Every colleague connects their own mailbox and the shared Drive; the readers are built and
tested for a desk larger than today's (thirty-two at once, `tests/test_large_team.py`).

- **Once, whoever holds it.** A conversation is one entry however many mailboxes hold it; a
  file is one document however many Drives show it or mails carry it.
- **Reviews.** A conversation PRISM could not place waits ONCE, in the Review queue of every
  connected colleague who holds it. Any of them may place it or drop it; it is read again
  from the mailbox of whoever places it, and can still be placed after the colleague whose
  pass queued it has disconnected. A Drive folder nobody could name works the same way.
- **One person's trouble stays theirs.** A withdrawn permission or a Gmail error shows on
  that person's card; everyone else is read as usual.
- **A few files at a time.** At most `PULSE_READER_FILES_AT_ONCE` files are in hand at once
  per reader, so memory does not grow with the number of people.
- **The hourly round** reads one person after another. If a round of everyone takes longer
  than the interval, nobody is skipped: the next round starts when this one ends, and each
  pass picks up what the last one left (150 conversations, 300 Drive files per pass).

## Password-locked files (release 440)

A customer sends a statement or a return locked with a password and writes the password
in the mail. PRISM opens it:

- The reader finds a password the conversation **writes out** — "Password for the
  statement is Hdfc@4521", "PWD: 12041986", "Passcode - ABCDE1234F", or the password on
  the line below the word. Up to eight candidates, the latest mail's first.
- They go to the Register with each attachment. On a locked file the Register tries them;
  when one opens it, an **unlocked copy** becomes the document (same folder, sources,
  year and person), and the locked file is kept behind it as *Superseded*.
- **The password is not kept**: not in the Register's database, not in the reader's
  memory, not in a log, not in the timeline note.
- A file that stays locked is marked **Locked · needs a password**. Opening it offers a
  password field; anyone who may upload for the company can unlock it.
- The same conversation gaining a later mail with the password unlocks the file sent
  before. A password sent in another conversation is typed by a person.
- Opened: PDFs, Excel / Word / PowerPoint, zips with the ordinary lock (a mailed zip is
  opened by the reader and filed document by document). Not opened: AES-locked zips, and
  passwords the mail only describes ("your PAN in capitals and date of birth").

An attachment PRISM could not file after three readings is no longer dropped: it is
listed in Tools → Review queue → Files to fetch, next to the links it could not open.
