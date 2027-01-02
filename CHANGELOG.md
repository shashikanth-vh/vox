# Changelog — PRISM Register

Newest first. Use the top entry to confirm you have the latest build (the zip filename
carries the short git hash; match it against `git rev-parse --short HEAD` if you clone the
bundle, or just check that the newest item below is present in your copy).

## Unreleased (working branch: feature/docrag-service)

### Upgrading production from e4c99f7 (13 Oct 2026): read this first

Production runs e4c99f7. Everything below the line `- **PULSE: the daily check …**` back
to that release arrives with this upgrade. In order:

1. **Confirm the box.** Resolve `prism-evamfinance.com` (13.126.158.13 on 22 Dec, tree
   `~/aug_20/prism`, Compose files base + prod-posture + services). The AI host (Cipher)
   now needs a DocRAG deploy (Sarvam parse, pages sent only when scanned, the new
   `/v1/fields` route — see the Sarvam cost entry); the only Chitti change is the chat
   agent, which is off unless `CHITTI_AGENT_ENABLED=true` (see its entry). Deploy the
   Register first if the agent is to be turned on there.
2. **The engine.** CAM and IRG default to `sarvam:glm5.3` now (was `bedrock:zai.glm-5`).
   Before the upgrade, check that `SARVAM_API_KEY` (or `WORKFLOWS_SARVAM_API_KEY`) is set
   and has credit: a draft without it stops at once with "out of credit". `SARVAM_BASE_URL`
   is no longer read by workflows; set `WORKFLOWS_SARVAM_BASE_URL` if the default
   (`https://api.sarvam.ai/v2`) is wrong. New defaults: `WORKFLOWS_SARVAM_MAX_TOKENS=32000`,
   `WORKFLOWS_SARVAM_REASONING_EFFORT=high`, `WORKFLOWS_CAM_PIPELINE_CONCURRENCY=8`. If
   `.env` pins `WORKFLOWS_CAM_ENGINE=sarvam:sarvam-105b-conversations`, set the values the
   Compose comment next to `WORKFLOWS_SARVAM_MAX_TOKENS` gives for it.
3. **What starts by itself.** PULSE's monitor (nightly, 00:00 to 06:00 IST, up to 300
   Google News queries an hour, plus SEBI, IBBI, NSE, the rating agencies and NCLT) and its
   live channel (feeds every 5 minutes) both file findings into the production Register.
   The mailbox and Drive readers start but do nothing until `GOOGLE_SSO_CLIENT_SECRET` is
   set and a person connects. Migrations 0031 to 0039 run at Register start. 0031, 0032,
   0037 and 0039 add columns or replace a policy; 0033 to 0036 and 0038 (from fixes406)
   update document rows: the team-Drive review marks and the Data Register folders.
   (develop's 0033, the document_sources policy, is 0039 in this build.)
4. **What stays off until set** (for the same features as the test box):
   `PULSE_BOT_KEY` (32+ characters) and `PULSE_BOT_BASE_URL` (the search agents' door);
   `PULSE_CLAUDE_FIRE_URL/_TOKEN` and `PULSE_CLAUDE_RESEARCH_FIRE_URL/_TOKEN`;
   `PULSE_GROK_API_KEY`; `WORKFLOWS_CAM_HARNESS=v2`, `WORKFLOWS_CAM_WHOLE_REVIEW=true`,
   `WORKFLOWS_CAM_REPAIR_TOGETHER=true`, `WORKFLOWS_DIGITAL_PRESENCE_ENABLED=true`,
   `WORKFLOWS_STUDIO_ENABLED=true`. `PULSE_MAIL_TOKEN_KEY`: generate one
   (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
   and keep it in `.env`. Blank, the key is written beside the tokens on the PULSE
   volume, so one backup holds both. A value that is not a Fernet key stops PULSE at start.
5. **PULSE's memory: carry it once, before the agents move.** The test box holds what
   the agents built since 1 Dec: identity cards for 488 firms, the deep checks, the record
   of what was filed. Production's PULSE has none of it, so without it every firm is due
   again on the first night. Copy `monitor.json` and `presence.json` from the test box's
   `compose_pulsedata` volume into production's with PULSE stopped (back up production's
   first). Findings filed only on the test box since 19 Dec, and the 21 lead companies made
   there, are not carried by this. Decide separately whether they go across.
6. **Point the agents at production.** In the cloud scheduled tasks (nightly search,
   research) change the base URL to production's `/pulse/v1/news/bot`, and the network
   secret that attaches `X-Bot-Key` to production's `PULSE_BOT_KEY`.
7. **Make the test box a copy** (see the mirror entry below): on the test box set
   `PULSE_MIRROR_OF=prism-evamfinance.com`, blank its `PULSE_BOT_KEY` and
   `PULSE_CLAUDE_*` values, and recreate `pulse`. Then install `mirror-send` on production
   and `mirror-receive` on the test box (cron).
8. **Known, not done here:** the upgrade's backup does not cover the `studiodata` volume
   (Studio's saved chats); `up -d` runs without `--remove-orphans`; a manual upload of
   bytes the company already holds is now refused with 409;
   DocRAG re-reads every PDF once (its cache key changed).

- **A brief whose answer is followed by more text is read, not refused (release 444).** Seen in
  production after the 443 upgrade (2 Jan 2027), on a company with 50 interactions: "Sarvam
  could not write the brief: the model's JSON did not parse: Extra data: line 2 column 1
  (char 7725)". This is not the cut-off answer 443 fixed: the model had finished its answer —
  a whole JSON object — and then written more after it (the object again, or a remark with a
  brace in it). PULSE read from the first `{` to the LAST `}` and so tried to parse both
  together. It now reads the fullest complete object in the reply and leaves the rest; a small
  object before the answer does not stand in for it. Applies to every model answer PULSE reads
  (briefs, conversation notes, document placing). An answer with no complete object in it is
  still an error, with the same message as before. "Try again" on that company writes the
  brief after the upgrade. PULSE only; no database change, no new setting.

- **A long company's brief is no longer lost to a cut-off answer (release 443).** Seen in
  production on the day of the 442 upgrade (2 Jan 2027): Masters → Documents → VOCX showed
  "Sarvam could not write the brief: the model's JSON did not parse: Unterminated string
  starting at: line 1 column 5081" on a company with 40 interactions, and kept the previous
  brief ("Not updated"). Sarvam's answer had stopped at its length budget, half way through
  a sentence; PULSE asked again with more room only when the answer came back EMPTY, and
  read half an answer as a finished one. Now an answer that stopped at the budget and does
  not parse is asked again with twice the room (4096 → 8192 → 16384 tokens), for every
  Sarvam call (briefs, conversation notes, document placing). If it is still cut off at the
  most room, the message says so in plain words ("Sarvam's answer was cut off at its length
  limit…") instead of a parser's. An answer the model finished and still got wrong is not
  asked again. The brief also starts with 8192 tokens of room rather than 4096. "Try again"
  on that company writes the brief after the upgrade; nothing was lost meanwhile — the
  earlier brief stayed on screen. PULSE only; no database change, no new setting.

- **A desk of thirty-two, all connected; and a tidier Data Register (release 442).** Evam has
  about twenty people and is growing, and every one of them connects a mailbox and the shared
  Drive. New tests (`services/pulse/tests/test_large_team.py`) run thirty-two mailboxes and
  thirty-two Drives together, and through the hourly round:
  - *Nothing twice.* Ten customer conversations held by 1 to 32 mailboxes each, four with a
    paper attached, and three from companies PRISM does not know: each conversation is one
    entry, each paper one document handed in once, each unknown conversation waits once;
    a second round in another order files and queues nothing. Twelve customer folders of six
    files shown by thirty-two Drives: 72 documents, 72 downloads, the unknown folder waits
    once. No reader code had to change for this; the tests now hold it there.
  - *One person's trouble stays theirs.* With one mailbox's permission withdrawn and another's
    Gmail answering with an error, the hourly round reads the other thirty and each of the two
    says what is wrong on its own card.
  - *A few files at a time (new).* On the day the desk connects, thirty passes start side by
    side and a file may be 50 MB. Each reader (mail, Drive) now downloads and hands in at
    most `PULSE_READER_FILES_AT_ONCE` files (default 4) at the same moment, over everyone's
    passes together, so PULSE's memory no longer grows with the number of people.
  - *Reviews: a waiting conversation belongs to everyone who holds it (new).* A conversation
    PRISM could not place was listed only for the colleague whose pass reached it first, and
    could only be placed while THAT mailbox was connected. It now records every connected
    mailbox that holds it (`holders`): each of them sees it in their Review queue and may
    place or drop it, it is read again from the mailbox of whoever places it (else any holder's
    that can still be opened), and it can be placed after the first colleague has left. It
    still waits once and is filed once. Entries queued before this release keep working and
    gain their other holders on the next pass. Someone who never received it still cannot act
    on it (403); Admin and Management see everything, as before.
  - *Data Register dialog.* An **X** at the top right closes it, as well as Close at the bottom
    right (and Esc). Checklist rows with nothing on file ("Loan outstanding / SOA — Required",
    "Repayment track record") no longer fill a folder: one line says "2 expected documents are
    not on file here yet · 1 required" with **Show them to upload**, which brings the rows and
    their Upload buttons back. Rows holding files, the "N of 17 required on file" count and
    everything it feeds are unchanged; nothing was removed. On a phone the title no longer
    runs into the progress bar and a file's name keeps room beside its review pill.
  - *Masters → Documents says why a zip is still a zip.* The open file's panel shows "This zip
    is empty — there are no files inside it…" for an empty archive, or "PRISM kept this zip as
    it came (it is locked with a password)…" — the reason the deal's Data Register already
    showed on its review pill.
  - *Checked.* PULSE full suite; ruff and mypy; UI type-check and build; the dialog and the
    zip note opened in a browser at 1600 and 390 px with invented data (X, Close and Esc each
    close it; Show/Hide by keyboard; no sideways scroll; no page errors). No Register code,
    no migration, no new required setting.

- **An upgrade from production's 369: documents stored before PRISM kept details are read too
  (release 441).** Found by rehearsing the upgrade: a database was built and filled by the
  369-era Register (six companies, 89 documents in the old six folders, interactions, deals,
  lending lines), upgraded with this release's migrations, and the new Register started on it.
  - *The bug.* A document uploaded on 369 has no `meta` at all (NULL). The background reader
    (fingerprint, name from content, year, duplicates by content) asked "is nobody else
    reading this one?" with `meta ? 'fp_claim'`, which is NULL on a NULL `meta` — so it never
    took any of them. In the rehearsal 59 of 71 live documents were left unread for ever;
    with the fix all 71 are read. Staging did not show it because its documents came from
    the readers, which always write `meta`.
  - *Locked files already on record.* 440 marked a locked file only when it was stored. The
    background reader now marks the ones stored before ("Locked · needs a password"), and
    `POST /v1/documents/{id}/unlock` looks at the bytes of a file not yet marked, so a
    person can unlock an old file before the reader has come to it.
  - *What the rehearsal showed otherwise* (from both possible 369 schema versions, 0031 and
    0032): all migrations to 0041 apply; every document is still there with the same bytes;
    Verified stays Verified; the old folders map into the new tree; byte-identical loose
    copies are folded behind the checklist file (kept, Superseded); "document (1).pdf" is
    named from its content with "came as" kept; a reader handing in a file an old upload
    already holds answers "duplicate"; PULSE's schedules, monitor memory and mailbox files
    written by the old version load in the new one.
  - *PULSE: the news search's "today" is India's.* The analyst took the date from the
    server's clock (UTC), so between midnight and 05:30 IST its search window closed a day
    early and the model was told yesterday's date. It now uses the desk's time zone, like
    the rest of the monitor. (A test failed for this only late in the UTC day.)
  - Tests: `test_duplicates.py::test_a_document_stored_before_prism_kept_details_is_read_too`,
    `test_locked.py::test_a_locked_file_stored_before_this_release_is_marked_and_can_be_unlocked`.

- **Password-locked files are opened with the password the customer gave (release 440).** A
  locked bank statement, ITR or zip was filed as it came: PRISM could not read it, place it by
  what it says, name it or show it, and the preview said "it may be password-protected or
  damaged". The password the customer wrote in the same mail was not used.
  - *The mail's password.* The mailbox reader looks in the conversation for a password that is
    written out ("Password for the statement is …", "PWD: …", "Passcode - …", or on the next
    line) and hands it to the Register with each attachment. The Register tries it on a locked
    file; when it opens, an UNLOCKED COPY becomes the document people open, and the file as it
    came is kept behind it (Superseded, nothing deleted). Sources, year, person and folder go
    with the copy, which is then fingerprinted, named and placed like any readable file.
  - *The password is kept nowhere.* It travels once from the reader to the Register and is
    not stored, logged, shown or put in a note. A test searches every table of the Register's
    database for it after an unlock and finds none; another checks the reader's own memory.
  - *A password in a later mail.* A file still locked is handed in again when its conversation
    gains a mail with a password. A password in a DIFFERENT conversation is not found: a
    person types it.
  - *A person types it.* A locked file says "Locked · needs a password" and opening it (in
    Masters → Documents or in a deal's Data Register) offers a password field. Wrong password:
    "That password does not open this file." `POST /v1/documents/{id}/unlock`; it needs the
    same right as uploading. Typing "locked" in a company's find box lists its locked files.
  - *One document.* The same locked file from another mailbox leads to the unlocked copy; a
    copy the company already holds unlocked takes its place instead of a second one; six
    hand-ins of a locked file with its password at the same moment make one document.
  - *What opens:* PDFs (RC4 and AES), Excel / Word / PowerPoint files old and new, and zips
    with the ordinary zip lock — a locked zip that came by mail is opened by the reader and
    its documents filed one by one. A zip locked with AES is not opened (it says so). A
    password the mail only DESCRIBES ("your PAN and date of birth") is not worked out. A PDF
    that only forbids printing is not treated as locked.
  - New libraries in the Register image: `cryptography`, `msoffcrypto-tool` (installed from
    PyPI when the image is built).
  - *The name a file came with, in the Data Register dialog.* Masters → Documents already
    showed "came as …" for a file PRISM named from its content; a deal's Data Register now
    shows it under the name too.
  - *An attachment that never files is listed.* It was retried on three readings and then
    dropped with only a log line. Now it appears in Tools → Review queue → Files to fetch
    (with the unopened links), with the mail it came in, until someone dismisses it.
  - Tests: `services/register/tests/test_locked.py`, `services/pulse/tests/test_locked_files.py`.

- **The whole desk connected at once; meeting notes under the companies they name (release 439).**
  A check before the production upgrade, where everyone connects their mailbox and the
  shared Drive on the same day. Three faults were found and fixed, one gap closed. Long
  meeting notes are also read whole now (60,000 characters, was 20,000).
  - *A conversation could be filed more than once when several mailboxes read it at the
    same moment.* A pass starts the moment its owner connects, so on the first day the
    passes run side by side. Each one looked up "is this filed?", then waited for the model
    to write the note, then filed — so six copies of one conversation all found "not filed".
    Where the copies ended on the same message the Register's once-only key still made one
    entry (but the model was paid six times); Gemini's meeting notes, which every attendee
    gets as their own mail, became one entry PER ATTENDEE. Now one copy of a conversation is
    read at a time (`app/turns.py`); the others wait and find it filed. Read one after the
    other (the hourly loop) this never happened, which is why staging did not show it.
  - *The same Drive file was downloaded and handed in once per person* when several
    people's passes over the same shared folder ran together. The Register answered "seen"
    so no duplicate was made, but every copy was fetched. Now a file is fetched by one pass
    and the rest find it filed.
  - *A shared folder that needs a person waited under one person only.* A customer folder
    PRISM cannot name by itself waits until someone says whose it is. In a shared folder
    it waited under whoever connected first: the colleagues who see the same folder were
    not shown it and were refused ("Not your folder") if they tried, and if that first
    person disconnected, the folder stayed stranded in the list. Now it waits for everyone
    whose Drive shows it — any of them (or whoever oversees) may map or ignore it, once,
    for all; when a person disconnects, it stays with the others.
  - *Notes of the desk's own meetings now appear under the companies they name.* Gemini's
    notes of a meeting with no outside invitee and no company in the title were left out
    as "internal meeting notes" even when they were about a customer. Now such a meeting is
    filed once under each company its notes name (up to six), as an Internal meeting, and
    each entry keeps to that company's part: the model is told to leave out the other
    companies and internal matters. The whole notes are searched (a company may come up an
    hour in), by the client master's names and by a company's own first word written as a
    name ("Inframat"). Naming no company, the meeting is left out as before; naming more
    than six (a roll call of clients), it waits in the Review queue. Labels and subjects
    that are never read (Private, HR, `PULSE_MAIL_EXCLUDE_SUBJECTS`) still apply.
    `PULSE_MAIL_INTERNAL_MEETINGS=false` turns this off.
  - Not changed: mail that only colleagues exchanged (minutes one colleague sends another)
    is still never read. Notes left out before this release are not read again by
    themselves; they can be placed from Left out.
  - Tests: `services/pulse/tests/test_whole_team.py` (six mailboxes and six Drives reading
    together; meetings), `services/register/tests/test_document_ingest.py` (fourteen
    hand-ins of one paper at the same moment make one document).

- **Documents › PULSE shows what PULSE shows (release 438).** On staging the PULSE screen
  listed 22 articles for "Srichakra Polyplast (India) Pvt. Ltd." while the company's PULSE
  folder listed 21 others, most about TVS Srichakra, the tyre maker. The folder showed what
  PULSE's monitor had *filed* under the company — namesakes included, unsifted — and sifted
  the search's own results by name.
  - The folder lists the results of the PULSE screen's search for the company's name: the
    same call, every result, the same grades.
  - *All / Good / Bad / Ugly* chips (and *Policy* when there is any) with a count on each.
  - A story PULSE filed that the search does not return is added when it names the company;
    an official record always. Filed stories that do not name the company are folded under
    the list ("3 stories PULSE filed under this company do not name it").
  Seen in a browser at 1600 and 390 wide with invented news, and with PULSE answering 502.
  Not on staging. The folder's count in the tree is still the number filed, so it can differ
  from the list. **Not fixed here:** PULSE's monitor still files a namesake's news under the
  company, which is why those stories exist and show on the PULSE screen's own stored list.

- **"Download all" works for a large company (release 437).** The team could not download
  Greenpill (266 files): "The files are over 200 MB together". The Register built the zip
  in memory and so refused anything over 200 MB; the gateway then held the whole zip a
  second time.
  - The zip is written to a temporary file on the Register's disk and sent from there; the
    gateway and the edge pass it on as it arrives. The limit is 2 GB
    (`REGISTER_ARCHIVE_MAX_MB`). The Register's memory does not grow with the size of the
    company: packing a 600 MB sample (150 files) took about 4 seconds and no extra memory.
  - Files that are already compressed (PDF, pictures, Office files, zips) are stored in the
    zip as they are, not compressed a second time — most of the packing time, for nothing.
  - A file kept in the database is read when its turn comes, not all of them at the start.
  - The dialog says what is happening ("Packing the files on the server", then how much has
    arrived). A refusal is shown in the Register's own words: over the limit together, or
    the server short of disk room (it keeps 512 MB free).
  - **Also fixed: a file named "scan.pdf" or "document (8).pdf" could not be uploaded from
    the screen** (server error) unless a year, person or deal folder was chosen. Present
    since release 410; found while testing this.
  **Not run through the real edge and gateway together** — each piece is tested on its own
  (the Register end to end, the gateway's pass-through against a stand-in Register, the
  screen against a stand-in server); the nginx line is one that file already uses elsewhere.
  A browser holds the zip until it is saved, so a 2 GB download needs that much free memory
  or disk on the person's computer.

- **Overview always opens the overview (release 436).** From a recording on staging: inside a
  folder (Borrower KYC, Sanction Letters) the Overview button was pressed and nothing changed —
  it was already lit, and the folder's files stayed on screen. The overview is one screen, the
  whole register, so the button now goes there from any folder, from any other view and from a
  search within the company, in Masters › Documents and in the Data Register on a deal. Inside
  a folder the lit button is the view the files are actually shown in (Icons), not Overview.
  Seen in a browser at 1600 and 390 wide with sample data; not on staging.

- **VOCX, and a brief that covers the whole period (release 435).** From a review of the
  brief written for Inframat on staging (99 entries, Feb–Dec 2026).
  - **The folder is VOCX**, not VOX, in Evam Intelligence, and so is the word on its entries.
    It opens on the company's VOCX conversations and counts those; *E-mails*, *Phone calls*
    and *Everything* beside the list show the rest. The brief above still covers all of it.
  - **What was wrong with the brief.** It told of the last fortnight and one bank: the log
    has about fourteen lenders in it and the brief named two. A guarantor and the company's own CFO
    stood under "where it stands with each". Six open steps carried no date, and at least
    three look overtaken by later entries. "74 with a next step" counted steps months old and
    entries whose step read "None stated". The cause of the first: a long log's minutes were
    condensed a second time and then cut from the front, so the early months never reached
    the writer.
  - **What changed.** Each fact in the minutes names its organisation; the facts are gathered
    into a ledger by organisation, and the writer is handed the whole ledger with the newest
    entries word for word. Every lender in the ledger is answered for — the writer's line, or
    the last fact logged where it wrote none — with the dates it was first and last heard of.
    People and the company are not parties. Open steps are dated by their entry and come
    newest first; one ten days older than the last entry says *check it is still open*. The
    brief has a timeline, *How it got here*. The prompt now asks for the whole arc (who was
    approached, who fell away and why), for old red flags that nothing later settles, and for
    who did what exactly as the entry says.
  - Also: a summary cut mid-word at the end of its column is shown to its last whole word; a
    next step that says there is none is not one; "Sept" is "Sep".
  **Not checked with Sarvam itself** — there is no key here. The gathering, the dating and the
  lists are tested with a stand-in that answers as Sarvam did on staging; whether Sarvam
  writes better sentences from the new prompt will show on staging. Briefs already written
  keep their old shape until **Write again**. The entries themselves are not corrected: one
  that misreads its mail is still carried into the brief.

- **The summary band above the folders is gone (release 434).** Review comment: remove the
  strip showing "On file / Required papers / Coverage · last 24 months". It is removed from
  both screens that showed it — Masters › Documents and the Data Register on a deal — which
  now open straight on the folders. Still shown elsewhere: the count of required papers on
  file (the Data Register's header), and the amber count of files to review on each folder.
  No longer shown anywhere: the names of the missing required papers as one line, the
  month-by-month coverage of bank statements and GST returns, and the e-mail / Drive split.
  The "to review" shortcut lived on the band, so the filter it switched on went with it.
  Screens only.

- **The Data Register's button reads Close (release 433).** The dialog only shows what is
  on file; nothing in it waits to be confirmed, so "Done" promised a step that does not
  exist. It now matches the drawer behind it and the other viewing dialogs.

- **Deploy: the fix of 428 did not take effect on staging; now it does (release 432).** The
  431 upgrade on staging stopped writing its log at 07:59:47, the second its SSH session
  was reset, with the new script installed. 428 showed the log through `tail -f --pid` and
  switched that on only where `tail --version` said GNU; staging's Ubuntu ships another
  coreutils, the test failed, and the script went back to `tee` without a word — the very
  path that stalls. Reproduced here with that other coreutils installed: 428's script hangs
  on a terminal that is not read, exactly as on staging.
  - The viewer is now a few lines of shell that ask nothing of `tail` beyond `-c +N`, and
    when both ends are a terminal there is no way back to `tee`. If the viewer cannot show
    anything, the run still goes to the file and carries on.
  - It shows the file a piece at a time and records how far it has got, so the end of a run
    waits for a slow terminal and gives up only on one that has stopped (three seconds
    without progress).
  - Checked with GNU coreutils and with the other family, each against a terminal read
    normally, read slowly, never read and closed mid-run, with Ctrl-C and a hard kill, and
    with the real script's own output: every run finishes, and what the terminal shows is
    exactly what the log holds. Not run on staging.
  **Replace the script on the server from this zip** (`unzip -o -j prism_fixes432.zip
  prism/deploy/prism-deploy.sh -d ~/prism_staging/`), when no upgrade is running;
  `grep -c "_size()" ~/prism_staging/prism-deploy.sh` then prints 1.

- **The Data Register on a deal opens like Masters › Documents (release 431).** The Files tab
  was a folder tree down the side and one folder's list beside it; Documents showed the
  same folders as a summary band over three columns. They are now one picture.
  - **Files** opens on the overview: the company's summary (on file, to review, required
    papers, the 24 months of bank statements and GST, the audited years) over Customer
    Provided Info, Evam Intelligence and Evam Workings, with the year grid — the very
    components Documents uses, on the dialog's own folders and counts.
  - A folder opens across the whole width with the trail "All folders / Customer Provided
    Info / Company Record / Borrower KYC"; every step of it goes back. Everything the
    dialog did is as it was: Upload, the checklist rows and their Add files, drag and drop,
    review and the row menu, Download folder, New folder, New person.
  - The folder tree down the side is one click away (the switch at the top right) and the
    choice is kept for next time.
  - Conversations, Tasks, Decisions and Lenders are untouched. The dialog is wider, so the
    three columns have room.
  Screens only: no service changed.

- **The brief reads at a glance (release 430).** On staging the brief was one block of ten
  lines with the things to act on at the bottom.
  - **Summary:** Sarvam is asked for three or four short sentences (80 words); the first
    stands as the lead. The lender-by-lender detail is no longer repeated in it.
  - **Where it stands with each:** every lender has a row and a **stage** — Disbursed,
    Sanctioned, Term sheet, In discussion, Stalled or Declined — with the count of each
    above the rows. The stage is Sarvam's reading of the log, from a fixed list; one it
    does not give, or gives in other words, is simply not shown.
  - **Open next steps** and **To watch** stand beside the summary, not under everything:
    each step says who owes it and by when, where the log says. On a phone they come
    straight after the summary.
  - The counts of e-mails, calls and VOX conversations are set out under the title.
  - A brief written before this release still shows, in the new layout, without stages;
    its dates read "3 Dec 2026", and the company is left out of its own list of parties.
    **Write again** gives it the stages and the owners.

- **Cipher holds what PRISM writes: IRG reports and CAM drafts are filed; and what a
  recording of staging on 427 showed (release 429).**
  - **IRG → Cipher › IRG.** A finished Full IRG report was kept as a version and handed over
    as a download; the folder made for it stayed empty. The orchestrator now sends the Word
    report with the version (`report_docx_b64` on `POST /v1/irg-versions`) and the Register
    files it in the company's Cipher › IRG folder as "IRG v3 – AMBER (58.5) – 30 Dec 2026".
    It is filed by the Register itself under the rule for recording a grade, so a Credit
    Head who cannot upload still gets it. A version with a file is listed once, as the file.
    The quick "Grade risk" reading is not an IRG version and is not filed.
  - **CAM → Cipher › CAM.** A CAM draft lived only in the workbench until it was finalised.
    Generating one (from Company 360 or from the lending line, both generation routes) now
    files it as a Word file, "CAM v2 draft – 30 Dec 2026", as the person who generated it.
    A refusal to file never costs the draft: the reason is shown beside it. Finalising
    still files the committee copy as before.
  - Both screens say where the copy went when the job ends.
  - **PULSE folder: news about another firm with a similar name is set apart.** The search
    by name brought back TVS Srichakra (tyres) for Srichakra Polyplast and Bio Green Med for
    Quality Bio Green. Results that name the company are listed; the rest are counted under
    "other results of the search" and opened on request (they open by themselves when they
    are all there is). Nothing is dropped. Excerpts no longer show `&nbsp;` or repeat the
    headline, and "PULSE has found no news" no longer stands under a list of news.
  - **A program is not a person.** Srichakra's Promoter KYC had a folder "Microsoft Excel
    Worksheet", and a "WhatsApp Image" would have made one called "Whats App".
  - **The brief:** dates read "29 Dec 2026" not "2026-12-29"; "EVM Finance" is put right;
    the company itself and Evam are no longer listed among the parties. Applied to each
    brief as it is written (and asked of Sarvam); a brief already written changes when it
    is next written — **Write again** does it at once.
  - **The filter boxes** on the Documents screen no longer drop the browser's own
    suggestions over the files.

- **Deploy: an upgrade no longer stops when its terminal freezes (release 428).** The 427
  upgrade on staging sat for an hour at "Preparing metadata" with the machine idle (load
  0.25, the console log untouched for fifty minutes); killing the build made the script
  retry, and the retry froze the same way. Since 423 every line the script and the build
  printed went through `tee` to the terminal and to a copy, and `tee` writes the terminal
  first: a terminal that is still there but has stopped taking output — a click in a
  Windows console pauses it, so does Ctrl-S, or a laptop asleep — stopped the copy, then
  the build behind it. 423 had covered a terminal that goes away, not one that freezes.
  Reproduced here with a terminal that is never read: the old script hangs after 1,251
  lines; the new one finishes.
  - Nothing the script runs writes to the terminal now. Every line goes to
    `backups/deploy-<stamp>.console.log`, and a separate viewer (`tail`) shows that file on
    the terminal. If the terminal freezes or goes away, only the viewer waits or dies.
  - At the end the script lets the viewer show what is left, but only while it is getting
    somewhere (three seconds without progress and it stops waiting).
  - The viewer does not hold the deploy lock, and ends with the script even if the script
    is killed outright.
  - Checked here against a terminal read normally, read slowly, never read, and closed
    mid-run; with Ctrl-C and a hard kill; and the real script's own output through a
    terminal. Not run on staging.
  - No application change: the images of 427 are reused as they are.
  **The script on the server is the old one until you replace it**: take the new one out
  of the zip (`unzip -o -j prism_fixes428.zip prism/deploy/prism-deploy.sh -d
  ~/prism_staging/`).
  The slow part of the 427 build is separate and still there: 427 changed the two shared
  packages, which every image installs first, so every image reinstalled its dependencies.

- **Documents: the company's whole log under VOX, with a brief of it written by Sarvam; the
  company's news under PULSE (release 427).** Inframat's timeline held over a hundred
  entries — e-mails PULSE read, VOX conversations, a phone call — and Documents › Evam
  Intelligence › VOX showed one.
  - **VOX** lists every entry on the company's timeline (up to the newest 500), each marked
    as e-mail, VOX conversation, call or meeting, with a filter by kind and a find box.
  - **A brief of all of it** stands above the log: where things stand, where it stands with
    each lender, the open next steps, and what to watch. It is written with Sarvam by PULSE
    (`app/briefs.py`), on the key PULSE already has (`SARVAM_API_KEY`); nothing new to
    configure. Opening the folder asks for it when it is missing or the log has moved on;
    PULSE looks at the waiting list every 45 seconds, so it shows about a minute later, and
    the screen waits for it. A log too long for one request is read in parts (minutes of
    each part, then the brief from the minutes), so every entry is read. If Sarvam refuses
    or has no key, the screen says so in Sarvam's words and keeps the last brief.
  - The Register keeps one brief per company (`interaction_briefs`, **migration 0041**) with
    what it covers, so the screen can say "written 30 Dec from 104 entries, 2 added since".
    PULSE reads a company's log only through `GET /v1/interactions/briefs/owed` — only for a
    company somebody who may read it has asked about — on a new grant, `write_briefs`.
  - **PULSE** shows the news about the company: what PULSE has filed, plus what PULSE's own
    search finds for the company's name now (the same search as the PULSE screen), graded
    good, bad or ugly. The search results are shown, not stored.
  - These entries now show in every view of the Documents screen (they showed only in two).
  - **Company 360** opens from Masters › Documents too, beside Data Register, for the
    company whose documents are open.
  - Sarvam is sent the one-line summaries, decisions, amounts and next steps of the entries,
    as it already is sent the e-mails themselves; no file is sent.

- **Documents: a file-by-file review of placement, and what it changed (release 426).** All
  661 files of two companies on staging were judged against the folder each sat in: 425
  right, 236 not (wrong folder, wrong year, no person, unsorted, or not placeable). The
  rules behind the mistakes:
  - **Whose paper it is, from the file's name** (`app/repositories/persons.py`). A promoter's
    papers go under that person — but only the name read off the page was used, so
    "AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf" sat loose beside the folder "Ajay Kumar Talwar".
    The file's own name is now read: spelt out, misspelt ("CHHARBA"), run together
    ("Chandrasekhar"), one name with initials ("M Srinivas", "PV Ravindra"), or initials alone
    ("GCSR", "MSC", "PVR") matched to the people the company's papers are known to be about.
    One person has one folder however the name was written ("Ajay K Talwar" / "Ajay Kumar
    Talwar"). A name that could mean two people means nobody. Worked out when the folders are
    shown; nothing stored changes.
  - **A person's paper filed with the company's.** A PAN, return or computation named after a
    known person ("MSC PAN" in Borrower KYC, "GCSR ITR Computation" in Financial Statements)
    and any Aadhaar or passport (a company has none) show in Promoter KYC. On the page, a
    computation is the assessee's: "Father's Name" and "Date of Birth" make it a person's
    even when the page goes on to name a bank. A company is no longer read as a "person"
    ("Srichakra Polyplast" from "Srichakra Polyplast (India) Private Limited").
  - **The word that says what the paper is, before a looser one.** "Debtors ageing … Bank" is
    not debt, "Top 10 Customer and Suppliers List-Bank" not banking, "Siemens
    Financial-CHECKLIST of Docs required" not a financial statement. Named outright, and moved
    once where a reader had filed them elsewhere (PULSE `PLACE_VERSION` 426): debtors and
    creditors ageing, top customers and suppliers, sales and purchase registers, order book,
    stock-statement formats, a bank's statement ("… Bank stmt 01Apr2025 to 31Mar2026", "UBOI
    01.04.25 to 22.03.2026"), TAN, board resolutions, drawdown and RTGS letters, the loan's
    own documents (facility agreement, guarantee deeds, DPN, letter of continuity, indemnity,
    UDC — with the agreements), a purchase or supply agreement, a family tree.
  - **Queries and replies in one place.** "Reverts", "Queries", "Reply" lay in five folders
    (Bureau reports, Customer Clarifications, Debt Profile, Lender-wise Submissions, Analyst
    Workings). They are the lender's queries and the company's answers: Syndication › Queries
    & Responses, or the customer's correspondence when the company has no syndication.
  - **No lending line: nothing under "Lending – not started".** Every paper a reader filed
    there shows with the company's own debt papers (sanction and drawdown letters, repayment
    schedules) or under its syndication (workings).
  Left for a person, and listed in the review: suppliers' quotations filed as the company's
  profile, another company's paper, files whose name and page say nothing, and seven `.rar`
  archives — PRISM opens `.zip` only, so the papers inside a `.rar` are not in the register.
- **Documents: a company's files past the first 200 were not shown (release 425).** Seen in a
  recording of staging: the company list said 372 documents for Srichakra and the screen
  showed 193; Inframat 290 against 174; a company with 216 showed exactly 200. The list of a
  record's documents came as one page with no way to ask for the next, so the Documents
  screen, the Data Register on a deal and the CAM's document picker all worked from the
  newest 200 only — the zips, packed by the Register, had every file. The coverage strip said
  "Bank statements: 1 month" for the same reason. The list now takes an `offset`, in a
  settled order, and the screens read every page.
- **The PULSE and VOX folders hold what their names say (release 425).** Seen in a recording
  of staging: PULSE listed "E-mail: Sanction Letter from Northern Arc…" four times in a day
  (51 such entries for one company, no news), and VOX listed "Conversation recorded by
  prateek · post_meeting" six times.
  - **PULSE** is the news about the company — good, bad and ugly, each marked — and what the
    official records say (NCLT, SEBI, the rating agencies), with the publisher, why it was
    graded so, and the link to the story. PULSE's gradings of the company's e-mail are no
    longer listed there: they are on the timeline with the mail itself.
  - **VOX** is the interactions logged through VOX, as they read on the timeline: what was
    said, with whom, who logged it and the next step.
- **Documents: one copy when everyone's mailbox and Drive are connected (release 425).**
  Production will have every analyst's own mailbox read (the same mail reaches several, as To
  or CC) and every analyst's Drive showing the same shared customer folders. What was checked,
  and what changed:
  - *Already so, now pinned by tests for this exact case.* A mail is known by its own
    Message-ID, the same in every recipient's box: a CC'd copy files no second conversation
    and no second attachment. A Drive file is known by its Drive id and version, whoever's
    Drive shows it; a shared folder is matched to its company once and waits in one queue
    entry. The same bytes from any other route (a forward, a renamed copy, a person's upload)
    are linked to the document on file. Eight readers handing in one file at the same moment
    file it once.
  - **The folder no longer depends on who arrived first.** A file was filed by the first
    source to reach it — often a colleague's mail, before the team's Drive — and the Drive
    copy was only linked: the file stayed in "To be sorted" or where its name put it. Now a
    file nobody could place takes the folder a later source gives, and a file a reader placed
    gives way to the folder the team keeps it in on Drive. A person's upload, and a file a
    person moved, accepted or rejected, never move.
  - **The same statement downloaded twice is one document.** Two analysts download one bank
    statement months apart: the only words that differ are "Statement Request/Download Date".
    Stamps that say when a copy was downloaded, generated or printed are left out of the
    content key (found on staging: both ICICI copies were kept, in two folders). Every file is
    read once more for this (`FINGERPRINT_VERSION` 5), by the one paced background reader.
  Still kept apart, by design: an edited version of a file (drafts of one agreement), the
  same paper as a scan and as its original, and one file filed for two companies of a group.
- **Documents: a company's file at a glance, find, and stepping through files (release 424).**
  Masters → Documents, with a company open:
  - **At a glance.** One band above the folders: how many files, how many wait for review or
    are still to be sorted (each opens that list), the latest file, and where the files came
    from (e-mail, Drive, uploaded). The **required papers** on file out of those that apply to
    the company's kinds of deal, with what is missing. **Coverage**: the last 24 months of
    bank statements and GST returns as a strip — a missing month between two that are on file
    is marked and named — and the last four financial years of audited accounts and ITRs.
    Counted from the files and the periods PRISM read off them; nothing is estimated, and a
    statement whose months PRISM could not read does not count as covering any.
  - **Find in this company.** Type part of a name, a folder, a checklist row or a month:
    the company's matching files are listed with their folder. "/" puts the cursor there,
    Enter opens the first, Esc clears.
  - **Previous / next in the preview.** ← and → (or the arrows by "3 of 14") step through the
    files of the folder, or of the find, without closing the preview.
  - The folders show their outline while a company opens, instead of a sentence.
- **Documents: what a cross-check of two companies on staging found (release 424).** Every
  file of Srichakra Polyplast (371) and Inframat Alloys (290) was downloaded from staging and
  read again with the Register's own reader. Duplicates: none with the same bytes or the same
  content survive, and monthly stock statements on one form are rightly kept apart. Most
  folders are right. What was wrong, and what changes:
  - **VOX, PULSE and Cipher › IRG showed "empty" in Masters → Documents.** Filed conversations,
    PULSE findings and IRG versions are entries, not files; only the Data Register on a deal
    listed them. The Overview and the folder view now count and list them ("From PRISM"). A
    VOX recording shows once it is *submitted* against the company; one still in the VOX
    queue does not.
  - **The year.** A GSTR-3B for March sat in the next year (its page carries the April filing
    date); a deposit advice sat in FY28 (its maturity date); "Mar16,2026" was read as March
    2016 and "Aug03,2026" as August 2003. A name that states its date now comes before what
    was read off the page, and names are read as people write them: "31Mar2026", "01Apr26 to
    19Aug2026" (a range: where it ends), "BC 31032026", "GSTR3B_<GSTIN>_032025", "FY2324",
    "Assessment year 23-24", and a period beside the day a statement was downloaded
    ("…_03062026 Oct 25 to March 26": the period). An ITR acknowledgement is filed under its assessment year's
    financial year, not the year it was filed in. A page-read year that has not begun, on a
    paper that is not a projection, falls back to the year the paper came.
  - **Names that say outright what a paper is** now place it, whatever looser word they
    contain (PULSE `sure_for`): a cancelled cheque (the company's own → Borrower KYC; another
    party's, e.g. "BIOCRUXINDIA-CANCELCHEQUE" → Supplier & Customer Data — eleven of these
    sat unsorted and two in Debt Profile because "ICICI" was in the name), a credit rating or
    D&B report (→ Other independent reports), a balance confirmation (→ Debt Profile), a DCCO
    letter (→ Sanction Letters), "Documents asked / Data required / Doc pending" (→ Customer
    Clarifications), a factory licence (→ Borrower KYC). The team's own Drive folder still
    speaks first. Files a reader filed elsewhere by such a name are moved once (PULSE
    `PLACE_VERSION` 424) unless a person accepted or moved them.
  - **Spellings and short forms**: "Adhaar", "Pancard", "SHP", "Share Holders Pattern", "BR",
    "TAN", "Stmt", "CC INR", "EEFC", "Current Ac", "TL / WCTL / GECL … Stmt" (a loan
    statement → Debt Profile, not Bank Statements), "DPN", "UDC", indemnity, undertaking,
    power of attorney (loan documentation, with the agreements), "Acct_Statement", and
    declarations (OFAC, UBO, relatives → Borrower KYC). "pancard - Rajasekhar" is a person's
    (Promoter KYC); a PAN named only by initials is left to its first page.
  - **A promoter's ITR or PAN filed with the company's.** "M Srinivas FY2324 ITR Ack" says
    ITR, so it went to Financial Statements. The first page says whose it is: a paper made
    out to a person moves to Promoter KYC under that person (Register `whose_from_page`; the
    background reader goes over the ones already filed, once).
  - **"Lending – not started" for a company Evam only syndicates for.** The older folders
    assumed Evam was the lender. With no lending line, a sanction letter filed under them
    shows in Sanction Letters, a repayment schedule or RTR in Debt Profile, and an analyst
    working under the Syndication. A person's upload, and a paper a person moved or accepted,
    stay where they are.
  - **Board-meeting minutes** ("certified true copy of the minutes of the 6th board
    meeting") are recognised as a Board Resolution; one sat in the VOX folder.
  - **"Could not download the archive (HTTP 403)".** The screen threw the reason away. It now
    shows it; and when the reason is that the Register picked the request up too late (the
    gateway's signed context lives two minutes — likely here, on a box at 100% CPU before
    release 422), it says so in plain words. The zip is also compressed off the Register's
    event loop, so packing a whole company no longer holds up other requests. The cause on
    staging is not confirmed: the gateway and Register logs of that minute would say.
  Not changed: versions of one file (same name, edited content) are all kept — about a dozen
  for Srichakra; a person's PAN named only by initials ("MSC PAN") cannot be told from the
  company's when its scan is unreadable; genuinely nameless files ("New Microsoft Excel
  Worksheet", "Adobe Scan …") wait for a person.
- **Deploy: an upgrade no longer dies when its terminal goes away (release 423).** On staging
  two upgrades (420, 422) stopped after their backups with nothing built, and the box
  stayed on 418. The log ended `✗ aborted at line 86` / `line 292` straight after "11G
  written and verified". The document-store backup had taken over an hour on a box at
  full load; the SSH session the upgrade was started from dropped in that time; the next
  line the script printed could not be written to the dead terminal; and `set -e` took the
  failed print for a failed step. Reproduced here by taking the terminal away mid-run.
  `prism-deploy.sh` now ignores a hangup, never treats a failed print as a failure, and
  sends everything printed (its own lines and the build's) through `tee`, which keeps a
  copy in `backups/deploy-<stamp>.console.log` and carries on without a terminal. To see
  how far a run you were cut off from has got: `tail -f` that file.
  **The script on the server is the old one until an upgrade succeeds**: take the new one
  out of the zip first (`unzip -o -j prism_fixes423.zip prism/deploy/prism-deploy.sh -d
  ~/prism_staging/`).

- **Register: the background reading of files no longer holds every processor (release 422).**
  On staging the server sat at 100% CPU for hours after each upgrade. Since 401 the
  Register reads every file on record in the background (its fingerprint; from 410 its
  first page for a name; from 414 for its year; from 417 for its folder), and a scanned
  page is read by OCR. Two things multiplied that work:
  - every worker process of the Register (four by default) ran the reading loop, and each
    read a file at the same time as the others. **Now one reader for the whole service**
    (a database lock held for the length of a pass; the other workers leave it);
  - OCR started a thread per core for each page. **Now one thread** (`OMP_THREAD_LIMIT=1`
    for the OCR program only), which is as quick for a page.
  The reader also rests a quarter of a second after each file (`REGISTER_DEDUPE_PAUSE_MS`,
  default 250; 0 = no rest), so people's requests are served in between. The pass takes
  longer to finish than before — it is one processor's work, not four — and nothing waits
  for it: a file not yet read is where its folder code says, in the year it came.
  `REGISTER_DEDUPE_INTERVAL_S=0` still turns the background pass off altogether.

- **ATLAS: an upgrade shows at once (release 421).** After an upgrade a browser could go on
  showing the previous screens until a hard refresh: the page that names each release's
  script files was served with no caching rule, so the browser kept it by its own guess.
  It is now always asked for again (`Cache-Control: no-cache` on `index.html`; the hashed
  script files stay cached). One hard refresh (Ctrl+Shift+R) is still needed the first
  time, to drop the copy the browser already holds.

- **Documents: "Download smaller" no longer ends in HTTP 502 (release 420).** On staging a
  27-page scanned audit report (2.4 MB) answered "The smaller copy could not be made (HTTP
  502)". The copy was being made, but slowly: every page's picture was taken out, re-saved
  and put back, once for each size tried, and the gateway stops waiting for the Register
  after 60 seconds. Three changes:
  - **Several times quicker.** Each picture is re-saved where it sits in the file, read at
    a reduced scale, and the size to start from is found on a sample of the file's own
    pictures instead of trying every size on every page. The same kind of file: 15 to 27
    seconds before, about 3.5 now.
  - **A time cap.** One file gets 40 seconds; what was made by then comes back (marked
    as not reaching the size when it did not), so the answer always arrives.
  - **A longer wait for these two routes.** The gateway and nginx give
    `/v1/documents/{id}/smaller` and `/v1/entities/{id}/documents/archive` their long
    window (a whole company at a size is minutes of work). **nginx must be reloaded** for
    its part (`deploy/nginx/nginx.conf`).
  Also: a scan whose pictures were already compressed could fall straight to having its
  pages drawn again, or come back unchanged; the next sizes are now tried. Pages stored as
  bitmaps (not JPEG) are made smaller too.

- **Masters → Documents: the Overview (release 419).** A company now opens on one screen
  laid out as the team drew it: **Customer Provided Info** (Company Record as a tree, with
  each promoter's folder; Business Data as a grid, its folders down the side and the
  financial years across), **Evam Intelligence** (each folder with what goes in it, Cipher
  included) and **Evam Workings** (year, deal, its folders). Every folder is shown, empty
  ones faint, each with how many files it holds and how many wait for review; "To be
  sorted" and "Other folders" sit below when they hold something. Pressing a folder or a
  grid cell opens it. The other views (Icons, List, Columns, Gallery) are a press away and
  the choice is remembered; everyone sees the Overview first once. Screens only: no change
  to the Register.

- **Documents: a smaller copy to send, and Management may move files (release 418).**
  - **Download at a size.** A bank's upload page or mailbox takes files up to a size, so a
    download can now ask for one: *Largest size of each file* — 5 MB, 2 MB, 1 MB, 500 KB or
    any size in KB. In the Data Register: a file's menu → *Download smaller…*, and *Download
    folder* (that folder and those inside it as one zip, as the files are or each made to
    fit). In Masters → Documents: *Download all* / *Download folder* ask the same, and a
    file's preview has *Smaller…*.
    - You get a COPY. The file on record is not changed and the copy is not kept.
    - What is made smaller is pictures: a PDF's scanned pages and pictures, a picture
      (it comes back as a JPG), and the pictures inside a Word, PowerPoint or Excel file
      are drawn at a lower resolution, a step at a time until the file fits. Text stays
      text. A scan that still does not fit is, last, drawn page by page.
    - The size is a request. A PDF that is mostly text, a zip, an old .xls have nothing to
      give and come as they are; a file that cannot be brought under the size comes at
      the smallest PRISM could make it. The screen says what size each download came to.
      Small print gets harder to read at the smallest sizes: look at the copy before it
      goes out.
    - Routes: `GET /v1/documents/{id}/smaller?max_kb=`, and `max_file_kb=` / `under=` on
      `GET /v1/entities/{id}/documents/archive`. Making a large scan smaller takes some
      seconds of the Register's processor per file; a whole company at a size can take
      minutes. No new library and no new setting.
  - **Move to folder: Admin and Management** (it was Admin only).

- **Fewer files in "To be sorted": placed by name, then by what the file says (release 417).**
  A found file (mail, Drive) is placed in this order, and stays in "To be sorted" only when
  none of the steps can say where it belongs:
  1. **its name and its Drive folders** (the readers' rules, a reviewer's earlier choice);
  2. **the model's reading of its words**, when the file has words (unchanged);
  3. **what its first page is** — new. The Register reads the first page of every file (a
     scanned page and a photo by OCR, as it does to name a file) and knows some seventy
     kinds of paper: "STATEMENT OF ACCOUNT" goes to Bank Statements, a balance sheet to
     Financial Statements, a GSTR-3B to GST Statements, a sanction letter to Sanction
     Letters (Evam's own to the lending line), a valuation to Other independent reports, an
     Aadhaar or passport to Promoter KYC. A return, PAN card or net worth certificate goes
     to the company's folder or the person's by whose name is on it; when the page does not
     say whose, it is not placed by rule. No model call;
  4. **the model's reading of a scan** — new. For a file with no words of its own (a scan,
     a photo) the Register hands back the words it read by OCR and the model places it.
  A file placed this way is on file as "placed by PRISM", shows in Review queue → Documents
  placed by PRISM with how it was placed ("its first page (Bank Statement)"), and an Admin
  can move it.
  - **Files already in "To be sorted" are gone through once after the upgrade.** The
    Register's background pass asks each one's first page (no model). Pulse then reads
    again every unsorted file it could not place before, now against the new folders and
    with scans included: one model call each, at most 600 per start of Pulse, continuing
    at the next start.
  - A file an Admin moved, or one a person accepted or rejected, is never placed again.
    "Other folders" (folders people made) are left alone.
  - Fixed on the way: a company's name on a form was read as a person ("Name: Acme Steels
    Private Limited" made a Promoter KYC folder), and so was a father's name on a PAN card.
  - New route for the readers: `GET /v1/documents/{id}/head`. The ingest reply carries
    `head` for a new file nothing placed. Deploy the Register and Pulse together.

- **Data Register: the new folder structure (releases 414 to 416).** The structure the team and
  Kannan proposed, with Cipher added, replaces the thirteen folders on every screen:
  **Customer Provided Info** (Company Record: Borrower KYC, Guarantor KYC, Promoter KYC by
  person, Business Profile; Business Data by financial year: Financial Statements, Debt
  Profile & Sanction Letters, Project Documents & Agreements, Operational Data, Customer
  Clarifications & Correspondence), **Evam Intelligence** (VOX, PULSE, Probe, ScoreMe,
  Bureau reports, Lender & market inputs, Other independent reports, Cipher: CAM, IRG,
  Chitti) and **Evam Workings** (by financial year, then each lending line, syndication and
  asset sale of the company, each with its own folders). One folder the proposal did not
  have was agreed on 29 Dec 2026 and sits under each lending line: *Monitoring &
  Collections*. (Releases 414 and 415 also had *Agreements, CP/CS & Disbursement* there;
  release 416 takes it out, as decided later the same day: Evam's signed facility agreements are in
  *Project Documents & Agreements*, CP/CS compliance and disbursement proofs in *Final
  Sanction Letter & CAM & Spreads*. Files filed there move by themselves at the upgrade.)
  "To be sorted" holds what mail and Drive
  brought that nothing could place; "Other folders" holds folders people made themselves.
  - **Nothing is moved in the database.** A document keeps its folder code and row; the
    Register says which new folder each code and row is (`app/repositories/folders.py`),
    so every document already on file is in the new structure at once, the mail and Drive
    readers keep working unchanged, and a rollback to 413 loses nothing. No migration.
  - **The year a paper is for.** Under Business Data a document goes in the financial year
    it is FOR: the period PRISM read, else the year on its first page, else the year its
    own name says ("BS FY 2024-25", "Debt Profile 31.03.2026"), else the year it was
    received, and the screen then says so. The Register reads the first page of files
    already on record in the background after the upgrade (the same pass that names
    files); until a file is read it is in the year it came.
  - **Promoter KYC by person**: the name on the paper makes the person's folder; a paper
    whose name was not read stays in Promoter KYC itself. "New person" makes a folder.
  - **The 17 required papers** are counted once each, wherever they are filed; twelve
    months of statements and three years of accounts are counted across the year folders.
  - **Move to folder, Admin only.** In the Data Register, a file's menu has *Move to
    folder…* for an Admin: any folder, and its row, year, person or deal. The Register
    refuses anyone else (`POST /v1/documents/{id}/move`, 403). The file, its name, its
    status and its history stay; where it was is kept in the audit trail.
  - Masters → Documents, the Review queue and Duplicates show the new folders. A reviewer
    moving a file PRISM placed (Review queue) chooses from the new folders, and PRISM
    learns that kind of name as before. A reader's own re-sorting never undoes an Admin's
    Move.
  - **Mail and Drive.** What the readers find lands in the new structure: the thirteen
    older codes they file under are mapped by the Register (a row decides; a loose file
    goes by its name, so a CIBIL report reaches Bureau reports, a Probe or ScoreMe report
    its own folder, a valuation or legal opinion Other independent reports, a guarantor's
    papers Guarantor KYC). New for files found from now on:
    - **Drive folders laid out in the new structure are read as such**: "Guarantor KYC",
      "Business Profile", "Debt Profile", "Sanction Letters", "GST Statements", "Supplier &
      Customer Data", "Order Book", "Probe", "ScoreMe", "Bureau reports", "Lender & market
      inputs", "Other independent reports", and the Evam Workings folders by the deal they
      sit under ("Syndication – Nov 2026 / Analyst Workings", "Asset Monetisation … /
      NBOs"). "Customer Provided Info", "Business Data", "Operational Data" and the like
      name no folder themselves: the folder inside, or the file's name, decides.
    - **A year folder is the year** ("FY26", "FY 2025-26", "2025-26"), and a folder under
      Promoter KYC named after a person is that person: the file goes to that year's or
      person's folder without being read.
    - **A file whose name and folders say nothing** is read as before; the model now
      chooses from the new folders (never PRISM's own: VOX, PULSE, Cipher).
    Files already on record are not sorted again by these rules (no re-sort runs at the
    upgrade): they are where the mapping puts them, and an Admin moves what is wrong.
  - **What PRISM itself made is listed in its folder**, above the files: filed VOX
    conversations under VOX, PULSE alerts under PULSE (with the source link), IRG versions
    under Cipher › IRG. Titles and dates only; each opens on its own screen. A CAM draft
    is a file in Cipher › CAM already. Cipher › Chitti is empty until Chitti saves answers
    (it does not yet).
  - **Elsewhere.** "Download all" packs the zip in the new folders ("Customer Provided
    Info/Business Data/FY26/Financial Statements/…"). The "already on file" notice, the IRG's
    list of files read, the mailbox activity report (`deploy/mailbox-report.py`) and what
    Chitti is told about a company's documents name the new folders. If
    `WORKFLOWS_RISK_GRADE_DOC_SECTIONS` was set to folder names (the default is `all`), add
    the new names for files uploaded from now on.
  - New routes: `GET /v1/documents/folders`, `GET /v1/entities/{id}/documents/places`,
    `GET /v1/entities/{id}/documents/records`, `POST /v1/documents/{id}/move`. Upload takes
    `fy`, `person`, `product_id`; a reader's ingest takes `meta.fy`, `meta.person`.
  - Deploy the Register, Pulse and the ATLAS screens together. No migration, no new
    setting. After the upgrade the Register reads the first page of files on record in
    the background, as it did for names in 410.

- **Documents: a PDF whose heading is stored after its table is now named (release 413).**
  "document (10).pdf" on staging kept its name although its first page is plainly a
  balance sheet. The file stores the table first and the heading ("BALANCE SHEET AS ON
  MARCH 31, 2023") last, and the page was read in the file's order, so it began with table
  rows. The first page is now read in the order it LOOKS (by position), so the heading is
  where a reader sees it; that file becomes "Balance Sheet - Inframat Industries Private
  Limited - FY 2022-23.pdf". A balance sheet with no heading at all is recognised by its
  first rows ("Equity and liabilities … Equity share capital"). An all-capitals line is
  taken as a title only when it names a kind of paper (a village or panchayat in a
  letterhead is not), and never when it is cut off at the line's end. Files that kept a
  generic name under the earlier rules are tried once more by the background pass; a name
  a person put back stays. No operator step.
- **Register: a disbursed lending line that ended at 'CP/CS Completed' no longer blocks
  deal closure.** The lifecycle ends a line there once the money has moved and the last
  condition subsequent settles, but `GET /v1/deals/{id}/open-items` (and the close it
  guards) counted only 'Disbursed' and 'Rejected' as finished. 'CP/CS Completed' now counts
  when the line has a disbursement date or amount; the same stage reached before any
  disbursement still blocks. No operator step.
- **Workflows: an asset-monetisation run with two offers, and a two-facility credit note,
  no longer stall.** The Register lets one `decision_ref` back only one evidence record of
  each kind. An AM run filed every offer (and every NDA) under the run's id, so the second
  one, the normal NBO-then-binding sale, was refused and the run retried it forever. A
  structuring run filed the credit note on each lending line under one reference, so a
  deal with two facilities was refused on its second line. Each offer, NDA and per-line
  note now carries its own reference. New runs are fixed at once. **Operator step:** a
  run already stuck on that refusal keeps retrying the old reference: look for
  `This decision already backs an evidence record of this kind` in the workflows worker
  log, then cancel that run and start the mandate again. Found by the E2E journey.
- **Orchestrator: the approver's list and run reads accept the gateway's signed identity
  when no OIDC is configured.** `GET /v1/workflows/pending`, `GET /v1/workflows`,
  `GET /v1/workflows/{id}` and the actions list answered 401 to every caller on a stack
  with the signed channel on but no `WORKFLOWS_OIDC_ISSUER` (the dev Compose posture),
  although the same caller could start a run there. They now take the gateway's signed,
  route-bound context as the reader's identity. With OIDC configured nothing changes;
  `WORKFLOWS_REQUIRE_AUTH` without OIDC still refuses; an unsigned, mis-signed or
  wrong-route context is still a 401. Decisions (approve/reject) are untouched. No
  operator step.
- **CI green again, and the fixes its checks turned up.** GitHub CI (lint, types, tests,
  Helm, compose smoke) had failed on every run since August. Now:
  - **Helm:** the chitti chart is listed in the umbrella (`chitti.enabled`, default false —
    it runs on the AI host); `validate-secrets.yaml` reads a plain-map copy of the values
    (`dig` on `.Values` failed the prod render); chitti renders in CI from `ci/values.yaml`.
  - **Compose smoke:** MinIO no longer serves its image anonymously (Docker Hub removed,
    quay 401, dl.min.io 410). `deploy/compose/minio/Dockerfile` builds the same release
    (RELEASE.2025-04-22T22-12-26Z, commit 0d7408fc) from Bitnami's frozen copy; CI sets
    `MINIO_IMAGE` to it. A fresh machine that cannot pull MinIO can do the same.
  - **Lint and types:** the pinned ruff and mypy pass on every service (about 626 ruff and
    144 mypy findings, almost all line length and annotations; no behaviour change).
  - **Workflows:** a revision, lender/buyer move or control signalled just before a
    committee, syndication or asset-monetisation decision is handled before the decision
    instead of being dropped; the covenant monitor no longer swallows a `sweep_now` sent
    during a sweep. Both are `workflow.patched`, so runs in flight replay unchanged. The
    workflow tests' fake Register answered committee decisions 404 (a duplicate route).
  - **Register:** a key-only call to the prospects routes answered 500; it is now refused
    (403) when RBAC is enforced and read otherwise, like the audit trail.
  - **PULSE:** news feeds (Google News, Bing, SEBI, configured feeds) are parsed with
    `defusedxml`: entity expansion and external references in a feed are refused.
  - **Operator steps:** none for the services beyond a normal rebuild (PULSE gains the
    `defusedxml` dependency). Helm users who render chitti set `chitti.enabled=true`.

- **The living IRG: every full IRG is kept, and Company 360 says what has changed since.**
  The IRG is the risk grade kept up to date over time (the CAM is one-time work inside it).
  A regrade is still started only by a person, one company per click; nothing grades in bulk.
  - **History in the Register (migration `0040_irg_versions`).** Each finished Full IRG
    report is stored as a numbered version: rating, score, confidence, pillars, the report,
    its Q&A and a **manifest** of what it stood on — every file (id, kind, checksum), the
    records (hashed), product lines and their stages, open early warnings, news, the
    dossier. Append-only (`POST`/`GET /v1/irg-versions`, `/latest`, `/{id}`; no update or
    delete), tenant RLS, the `clients` view and company scope as for any client read, and
    written AS the person who ran the IRG. If the history cannot be kept, the report is
    still delivered and the job says why ("not kept in the IRG history (…)").
  - **What changed since the last grade (`GET /orchestrator/v1/panorama/risk-grade/changes`).**
    No model call, seconds. Today's inputs against the last version's manifest: files
    added, replaced or removed; new news (RED/AMBER material); new lines and stage moves
    (sanctioned, disbursed, on hold, dropped, NPA … material); early warnings opened or
    closed; monitoring breaches; negative intelligence; new financials. Each change names
    its rubric pillar and whether it can move the grade; any material change → **regrade
    due**. It also names **data due by now** (financial statements for the last FY after
    30 Sep, a bank statement older than 90 days, a bureau report older than 180, GST returns
    older than 120) and anything it could not read this time, so "nothing new" is never
    claimed blind.
  - **Company 360 → Risk report** shows "Since the last IRG": the version, its age and
    author, the material changes first with their pillars, data to ask the client for,
    other changes folded away, and the version history.
  - **Not built yet:** a "regrade due" line in the 7 AM desk digest (needs a scan across
    companies) and incremental regrades of only the changed pillars.
  - **Operator steps:** deploy the Register first (it runs migration 0040), then the
    orchestrator/workflows and the UI; reload nginx. No new settings.

- **Register ingest: a source item filed for one company is refused for another without
  its details.** The source ref (`drive:<file>:<version>`, `email:…`) is unique across the
  tenant; handed in again for a different company, the ingest door used to answer "seen"
  with the first company's document. It now answers 409 and names nothing of it. The mail
  and Drive readers count such a file as "on another company" and do not retry it.
  Operator steps: deploy the Register and PULSE together.

- **CAM and IRG: reasoning stepped up only where a cheap pass failed a check.** The same
  lesson as Chitti's. Fact sheets and repairs already ran at `low`; now:
  - **Step-up retries (`WORKFLOWS_CAM_ESCALATE_REASONING`, default on).** A fix that still
    fails PRISM's checks (figures in no source, a document called missing that was read,
    a statement misread, internal terms; or the v2 reviewer's points) is tried once more at
    the engine's own effort instead of again at `low`. v1 keeps the retry only if it fails
    less. Logged as stage `repair_hard`, so its cost shows on its own.
  - **CAM sections at a lower effort (`WORKFLOWS_CAM_SECTION_REASONING_EFFORT`, default
    empty = unchanged).** Sections below the summary at e.g. `low`; the summary and
    recommendation keep the engine's. The IRG already does this for its pillar sections.
  - **Operator steps:** none required. To try cheaper CAM sections, set
    `WORKFLOWS_CAM_SECTION_REASONING_EFFORT=low` and rebuild/recreate the orchestrator;
    compare the job's `cost` and Machine QA with a run at the default.

- **Chitti: right answers without paying for reasoning on every turn.** With
  sarvam-105b's reasoning off, Chitti answered fast and cheap but stopped working things out:
  "What's happening with Bhavna?" was answered from the name lookup alone, and a missing
  "pending with" was filled with a guess ("ball with Disbursement"). The judgement now sits in
  code (`services/chitti/app/agent/shape.py`, `ground.py`):
  - **Reads the result calls for are run by code.** A name the Register says is a colleague's
    → their workload; a lookup with one clear company → its record. Still AS the caller,
    through the same tools (`CHITTI_AGENT_AUTO_FOLLOW`, default on).
  - **Results carry a headline with every count labelled** (product lines vs deals vs leads,
    amounts per product added in code) and "not recorded" where no one holds the ball.
  - **Grounding check after writing.** Who holds the ball, "N days", rupee amounts and bold
    names must be in what the reads returned (a follow-up with no new reads is checked
    against the last ones). Anything unsupported is named under the answer as unverified;
    no model call (`CHITTI_AGENT_GROUNDING`, default on). The reply's `chitti.grounding`
    and the `agent_turn` log (`unsupported`) carry the count.
  - **Reasoning only on hard turns.** `CHITTI_AGENT_HARD_REASONING_EFFORT` (blank = same as
    `CHITTI_AGENT_REASONING_EFFORT`) applies when the question says "those"/"why", or the
    reads came back ambiguous, failed, or named someone else. `agent_turn` logs `efforts`.
  - Worked examples (made-up names) in the cached head of the prompt; a conversation
    remembers who it has pinned down, so "her" and "those" need no working out.
  - **Measured on cipher-test, 24 Dec, the 10 desk questions:** default reasoning ₹1.58,
    first words 3–19 s; reasoning off ₹0.20, 0.3–0.8 s, but the "which of those" follow-up
    still invented a holder (flagged by the check); **off + `low` on hard turns ₹0.25,
    0.35–1.25 s, all ten right**, one genuine flag (₹170 Cr written for ₹169 Cr).
  - **Operator steps:** to run the measured setting, set `CHITTI_AGENT_REASONING_EFFORT=none`
    and `CHITTI_AGENT_HARD_REASONING_EFFORT=low` in the Chitti env; Chitti rebuild only.
    Defaults are unchanged (the model's own reasoning everywhere).

- **Sarvam: what every call costs, and paying for less.** One price list
  (`evam_backend_core.sarvam_cost`, Sarvam's rates of 24 Dec 2026: sarvam-105b ₹10 in /
  ₹0.25 cached / ₹25 out per 1M tokens to the end of 2026, glm5.3 ₹126 / 20 / 390, Doc AI
  ₹0.50 a page to parse, ₹1 / ₹2.50 to extract) prices every Sarvam call. Reasoning tokens
  are billed as output and counted; a model the list does not price is reported as
  unpriced, never as free.
  - **CAM:** each job's `usage` carries `cost` (`inr`, `llm_inr`, `ocr_inr`, `fields_inr`),
    `reasoning_tokens` and `cache_hit_pct` per stage; `cam_llm_call` and `cam_draft_usage`
    log the rupees.
  - **Chitti:** the closing chunk and `agent_turn` carry `inr` and `reasoning_tokens`. The
    date, the asker and the reply language moved to the end of the instructions, so the
    long head of the prompt is the same for every user and day and Sarvam bills it at the
    cached rate (2.5% of the input price on sarvam-105b), not only within one person's chat.
  - **DocRAG OCR:** only the pages with no text go to Sarvam, cut into jobs of at most 20
    pages (parse's limit), mapped back to their page numbers. A 40-page ITR with two scanned
    pages was billed 40 pages; now 2. It calls `/doc-ai/v1/job/parse` (digitise renamed,
    same price; the old path still answers). A page Sarvam reads and finds empty (the last
    page of a bureau report) is cached as blank instead of re-sent on every read (OUR_SIDE P2:
    95 pages billed for nothing on 27 Oct).
  - **PULSE mail notes:** `mail_llm_call` logs tokens and rupees per Sarvam note.
  - **Chitti reasoning, measured (cipher-test, 24 Dec, the 10 desk questions):** with
    sarvam-105b's default reasoning, ₹1.44 in all, 85% of output tokens are reasoning, first
    words in 8–18 s. With `CHITTI_AGENT_REASONING_EFFORT=none` (now sent as `null`, the
    only form Sarvam accepts; the string "none" is refused with 400): ₹0.39 and 0.3–1.7 s,
    but one answer of ten was wrong (a colleague's book mixed with a look-alike company)
    and two invented who holds the ball. The default stays as it is; `none` is there to try.
- **KYC fields with Sarvam's confidence, and a PAN the documents disagree on.** DocRAG's
  new `POST /v1/fields` (kind `kyc`, mode `basic` or `advanced`) runs Sarvam Doc AI Extract
  on an identity document: PAN, name, father's name, date of birth, GSTIN, CIN, the last four
  Aadhaar digits (the full number is never asked for), each with a confidence and the page it
  came from; cached per tenant, file, schema version and mode. The CAM sends short documents
  that read like an identity document to it and adds the fields, with confidence, to that
  document's text; a failed read is a warning on the document. A new check names a PAN
  that the CAM writes in the form one document gives when a form one character away is
  printed more often (Pulze: one card's text layer read KWOPS2099A; the CIBIL report, the
  net-worth form, the ITRs and Sarvam Extract on the card, at 0.977, read KWDPS2099A).
  Operator steps: none required. `WORKFLOWS_CAM_KYC_FIELDS=false` (Helm
  `api.cam.kycFields`) turns the Extract reads off; `SARVAM_PRICES` (JSON, e.g.
  `{"sarvam-105b":[15,5,60],"doc_ai:parse":0.5}`) overrides a price when Sarvam changes
  one — set it on workflows, Chitti, DocRAG and PULSE when the sarvam-105b introductory
  price ends after 2026. `DOCRAG_SARVAM_DOCAI_DIGITISE_PATH` still overrides the OCR path;
  `DOCRAG_SARVAM_DOCAI_MAX_PAGES` (20) and `DOCRAG_SARVAM_DOCAI_EXTRACT_PATH` are new. The
  AI host needs DocRAG rebuilt for any of the DocRAG part.

- **Chitti: an agent on Sarvam that knows who is handling what.** Ask "what is Bhavana
  handling?", "we gave money to Zeon, what's happening there?", "what's stuck?", "what
  happened today?" — in any language — and Chitti answers in seconds from the Register.
  The old chat ran seven model stages to plan a query and, on the AI host, answered none
  of the five questions it got in 90 days (each stopped after 8–42 s on a model output
  that failed validation). The agent gives one Sarvam model (sarvam-105b; ~0.3 s to pick
  a tool) six read-only tools and lets it choose: a company's whole status, a person's
  workload, the desk (pipeline, stuck lines, workload, loans, early warnings, covenants
  due, overdue follow-ups), full-text search of notes and remarks, the Activity Log
  (Admins), and a name lookup. Reads run in parallel AS the signed-in caller (the
  gateway's context re-bound per GET), so the Register's RBAC decides what is seen and
  hidden sections are named. The answer streams; the widget now renders its markdown
  (as React elements — still escaped) and shows the reads it used and a read-down table
  of the person's lines or the stuck lines. If Sarvam fails after the reads, the user gets
  the facts plainly with the reason; if before, the reason (credit exhausted, key refused,
  timeout). Reads are cached 60 s per caller and permissions, so a follow-up is instant.
  - New Register routes (GET, delegated caller required): `/v1/assistant/company`
    (Company 360 + the loan book, tranches, days in stage, pending approvals, recent
    activity for Admins; a short or misspelt name resolves by trigram, two close matches
    answer `ambiguous`), `/v1/assistant/person` (every name the roster knows the person
    by — handle, full name, e-mail, first name when unique — plus their active
    assignments via Access; the raw names matched are returned), `/v1/assistant/portfolio`,
    `/v1/assistant/notes` (Postgres `websearch_to_tsquery` + `ts_rank_cd` + `ts_headline`,
    falling back to a contains match and saying so), `/v1/assistant/activity` (Admin) and
    `/v1/assistant/find`. With servicing off (`REGISTER_LMS_ENABLED=false`, the default)
    the loan book says `servicing: off` and the answer says repayments are not tracked in
    PRISM yet — never "no repayments".
  - Operator: Chitti `CHITTI_AGENT_ENABLED=true`, `CHITTI_AGENT_API_KEY` (Compose falls
    back to `SARVAM_API_KEY`), optional `CHITTI_AGENT_MODEL` (default `sarvam-105b`;
    `glm5.3` needs `CHITTI_AGENT_BASE_URL=https://api.sarvam.ai/v2` and
    `CHITTI_AGENT_REASONING_EFFORT=low`). The agent also needs `CHITTI_REGISTER_API_KEY`
    and `CHITTI_INTERNAL_SIGNING_SECRET` and refuses to start without them. Single host
    (`docker-compose.chitti-grader.yml`): set `CHITTI_AGENT_ENABLED=true` and
    `CHITTI_LOCAL_CHAT_URL=http://chitti:8000` in `.env` to open the widget's door (never
    `GATEWAY_CHITTI_URL` on a single host: `prism-deploy.sh` reads it as a split box and
    loads `docker-compose.services.yml` instead); rebuild
    `register`, `chitti`, `gateway`, `ui`. AI host: deploy the Register (services host)
    first, then set the two agent values in `.env.chitti` and rebuild `chitti`. Helm:
    `chitti.agent.enabled` (off by default) with the key in `credentials.existingSecret`.
    Nothing to migrate.
  - From the first test on cipher-test (ten desk questions as the demo Admin):
    - the last step keeps the tools declared and sets `tool_choice: none`, because Sarvam
      refuses (400) tool messages in a call with no tools. That had turned a
      three-read answer into a facts dump.
    - `CHITTI_AGENT_MAX_TOKENS` now defaults to 8192, because sarvam-105b's reasoning
      counts against it and a 135-line "what's stuck" answer was cut off.
    - Long lists are summarised: a count, then the ten that matter, then "and N more".
    - A misspelt colleague ("Bhavna") is found by spelling similarity.
    - A company matched only inside a word (Bhavnagar) answers `looks_like_person`
      instead of describing the wrong company.
    - A notes search for a short name that fits several companies ("Zeon") searches
      them all and names each hit's company.
    - The desk workload folds every spelling onto the roster name and says what it
      counts (product lines, not deals or leads). A person's answer gives the same
      `product_lines` count, so the two agree.

- **Documents: View opens the file in place (release 411).** In a company's Data Register,
  **View** (and a click on a file's name) used to download the file. It now opens a viewer
  over the register: a PDF, a picture and a text file are shown by the browser; a Word,
  Excel or PowerPoint file is shown as a **reading view** — sheets as tables (visible
  sheets, the values Excel last calculated, first 500 rows and 40 columns), a document's
  headings, paragraphs, lists and tables, a deck's slide text. The reading view is not the
  file's layout, charts or pictures, and says so; **Download** is in the viewer and is a
  menu item of its own. The Documents explorer shows Office files the same way instead of
  "cannot be shown in the browser". Register: `GET /v1/documents/{id}/rendition`
  (`app/repositories/rendition.py`) answers with text and tables only, never HTML, under
  the same read access as the file's bytes. No migration, no settings, no new libraries.
- **Documents: a file whose name says nothing is named from its content (release 410).**
  "document (8).pdf", "scan0012.pdf", "IMG-…-WA0007.jpg", "New Microsoft Excel
  Worksheet.xlsx" become what their first page says they are, e.g. "Independent Auditor's
  Report - Inframat Industries Private Limited - FY 2024-25.pdf", "Bank Statement - HDFC
  Bank - Apr 2025 to Mar 2026.pdf", "ITR-V Acknowledgement - Namita Banka - AY 2024-25.pdf".
  The page is read as text, or by OCR for a scan or a photo; about seventy kinds of paper
  are recognised, with the bank, the other party (only when it is not the company the file
  is under) and the period. A page that does not say what it is leaves the name alone.
  Identity and account numbers never go into a name. The original name is kept, shown and
  searchable, and **Use the name it came with** (the file's details) puts it back for good.
  New files are named as they are filed; files on record by the background reading pass
  ("Still reading N older files" now counts them). Register: `app/repositories/naming.py`,
  `POST /v1/documents/{id}/restore-name`. No migration, no settings, no model calls.
- **Mail reader: less waits for a person (release 409).** Four changes to what reaches
  Tools → Review queue. (1) A company the subject writes out that PRISM does not have is
  recognised; the queue lists each such company once with its conversations and Drive
  folders, and **Add to PRISM and file all** adds it and places them. A lender's mail
  whose subject names a company no longer drops to "Probably not needed". (2) The queue is
  read again whenever a company is added, renamed or given a domain (it was read again
  only once per release), so mail that waited for a company files by itself once the
  company exists. A waiting conversation is no longer taken off the queue before being
  read again. (3) Left out instead of queued: conversations whose only outside party is a
  machine's address, privacy and terms notices, temporary passwords, support tickets with
  their surveys, portal log-in errors, and bare Teams / Meet / Zoom invitations. What
  already waits and is now left out leaves the queue, except what a person sent there.
  (4) A name found only in the text is no longer offered as a guess when the subject
  names another company or the text names several; the queue says which. After the
  upgrade every mailbox re-reads its queue once on its next pass (no model calls for what
  still waits). No migration; no new settings.
- **Tools: one Review queue (release 408).** The Duplicates card and the Mail review
  queue are one card, **Review queue**, with tabs: Needs you, Duplicates, Filed by PRISM,
  Documents placed by PRISM, Left out. Needs you and Duplicates carry their counts. Needs
  you shows one list at a time (Mail conversations, Drive folders and files, Links to
  fetch) instead of one page several screens long. Drive: the items of a group's folder
  sit under the group's row and are no longer repeated below; **Add as a new company** on
  a folder adds the company to PRISM (name offered from the folder, editable) and places
  the folder on it, and **New company…** does the same for a conversation with no company
  picked. Links to fetch: by company, a link once however many mails carried it, Dismiss
  all per company. Duplicates: the company list no longer times out on a large register
  ("Could not load duplicates (HTTP no response)"): it asked every company with two
  documents for its scans, and now asks only those with two scans already read; the screen
  waits 90 s instead of 15 s, a failed read no longer says "No duplicates found yet", and
  it has Try again. No change to what the reader files or to what counts as a duplicate.
- **Security: a door open without sign-in can no longer be walked out of.** The search
  agents' door (`/pulse/v1/news/bot/*`) and the enquiry links are open without a bearer,
  by prefix. The gateway tested the prefix on the path as received, but the client that
  forwards it tidies the path first, so `/pulse/v1/news/bot/../monitor` reached PULSE's
  `/v1/news/monitor` with PULSE's key and no user. On the test box that returned the watch
  list. The same route reached PULSE's mailer and its filing routes. Production (e4c99f7)
  does not have the bot door, so this path was not open there. Its older enquiry prefix has
  the same form, but the Register refused the attempt we tried (403). A path with a `.`
  or `..` segment (plain or percent-encoded), an empty segment, a backslash or a hidden
  `?`/`#` is now refused with 400, by the edge and again by the gateway. Deployed to the
  test box on 22 Dec. The radar routes that had no role entry (live channel, agents' runs,
  re-check, sweep, stored digest, diagnostics) now need the news-scan permission. The
  agents' door and the re-check are on the long lane at the edge and the gateway, so a
  batch is no longer cut at 60 s while PULSE goes on filing.
  - Operator: nothing to set. The edge change is in `deploy/nginx/nginx.conf` (the
    upgrade reloads it).
- **ATLAS: the company drawer has Company 360, the news names and Save again.** The
  develop merge of 1 Dec replaced the drawer with an older copy while adding Close deal,
  which removed Company 360, the News digest section (where a firm's news names are set)
  and staged edits with Save. All three are back, and Close deal is kept.
- **PULSE: quiet firms can be checked once a week, in the last nights of the usage week.**
  A quiet firm (not a client, no adverse news in three months, no open lead) can now wait
  for one of the nights named in `PULSE_BOT_QUIET_WEEKDAYS`, e.g. `sun,mon`: each gets
  one of them, so the quiet part of the book is split across them, and is searched over
  the whole week since its last check, with a day's overlap. That places the bulk of the
  week's searching at the end of the plan's usage week, when the allowance left is known.
  A firm whose night failed is due the next night. Clients, flagged firms and firms with a
  lead are still checked every night, and a quiet firm with adverse news stops being quiet.
  - Operator: `PULSE_BOT_QUIET_WEEKDAYS` (empty by default: the every-N-nights rule
    `PULSE_BOT_QUIET_EVERY_DAYS` applies as before). The nights are the desk's dates of
    the runs: the nightly task starts at 00:30 IST, so `sun,mon` means the runs that start
    early on Sunday and Monday. A name PULSE does not know stops it at start. Helm:
    `bot.quietWeekdays`.
- **ATLAS News Radar and queues: no false all-clear.** A status that failed to load
  now says so and the last good one stays on screen (polling backs off), instead of an
  empty screen that read as "nothing found". The mail and Drive queues say a read failed
  rather than "nothing waiting". The radar says when a report was a headline only, when a
  run filed fewer firms than it was given, and when Grok last failed and last worked. The
  live feeds are marked stale when they stop. Run now asks first. A stored grade is not
  overridden by a guess on screen. Undo goes through the acknowledge route. Outside links
  are checked before they are made clickable. Editing a story's intel needs one of Admin,
  Management, BD Head, BDRM, Syn Head, Syn RM, AM Head or AM RM. On a copy (mirror) the
  screen says so and the run buttons are off.
  - Operator: nothing to set.
- **PULSE: nothing is marked done that the Register did not take, and nothing is passed
  over in silence.** A batch whose filing failed moves no marker, so the next run tries it
  again. A firm's card is replaced only by one at equal or higher confidence; a weaker one
  is kept beside it as `card_candidate`. A story's text is kept to 2,000 characters and the
  cut is stated. A page read stops at 30 s, and NAT64 addresses are refused like any other
  private address. Files are written with fsync. Drive files skipped are counted. ICRA's
  `[ICRA]D` reads as a default, a passed stress test is not an alarm, a throttled ICRA walk
  resumes where it stopped and names its gaps, and an Indic headline keeps its own words in
  the story key (ASCII keys are unchanged). Grok's last error and last success are kept per
  day, so the radar can say whether the error is current.
  - Operator: no new settings. The monitor file gains `bot_night.reported_ids`,
    `card_candidate`, `official.<source>.not_filed` and the ledger's time fields; an old
    file is read as before.
- **CAM, IRG and digital presence: figures held to their own precision, paid work kept,
  nothing unconfirmed printed as fact.** A review of the whole report path found fourteen
  faults; all are fixed, each with a test that fails without it.
  - Figures: two figures on two lines are never read as one; a figure a line break cut is
    read whole and the join is counted on the document's row. The base-case check tests
    the base case's own figure, not the CMA's or management's beside it. A proof from the
    pages must match the answer's figure at the answer's own precision and unit; a look-up
    that failed says "could not be looked up", not "not found".
  - Whole-memo correction: a wording fix may not move a figure or swap its year; a figure
    fix may bring in only the figure its fix names and PRISM holds. QA names what changed,
    and a point whose words still stand is not counted fixed.
  - Cost: a draft with a part not written keeps what it paid for (only those parts are asked
    again) and says the earlier memo was replaced; a run resumed the next day reuses the
    context it read; a timeout or a reply that is not JSON is retried, not the end of the
    job. A finalise retried after a failed submit submits the copy already on file instead
    of stopping at the Register's 409.
  - Checks: the public-checks log goes to the reviewer as a log, with unavailable sources
    left open; a checks call or a critic that failed is said in the notes.
  - IRG: a report written before the digital-presence research finished is kept, and gives
    way to one with it once the dossier is on file (no rebuild on every click).
  - Digital presence: an unconfirmed allegation is never given as a headline, and the
    researcher's summary is no longer printed in the annex.
  - Operator: nothing to set. A whole-memo correction is stricter, so more points may be
    left for the analyst, named.
- **PULSE: the test box can be a copy that runs nothing itself (mirror).** With
  `PULSE_MIRROR_OF` set to the box it copies, PULSE starts none of its loops (monitor,
  live channel, digest schedules, mailbox and Drive readers). Its agents' door, scan,
  re-check, sweep, schedules and agent runs answer 409 with the reason. A research request
  gets the dossier the source already made, or the reason, and never starts a run. The
  monitor, live and agents status carry `mirror: {of, taken_at, applied_at, revision}`,
  and the News Radar shows whose copy it is and how old.
  - `prism-deploy.sh mirror-send ubuntu@<test box>` (on production) takes the `register`
    database and PULSE's `monitor.json` and `presence.json`, checks the dump reads back and
    pushes it one way over SSH (the test box holds no key to production).
    `mirror-receive` (on the test box) checks the checksums, refuses a migration revision
    its code does not have, restores into `register_incoming`, checks the revision and
    table count, then swaps it in. It keeps `register_prev` and `*.before-mirror`, and
    swaps back by itself if the stack is not healthy. `mirror-undo` and `mirror-status`
    are there too; a `PAUSE` file in the mirror folder stops receiving.
  - Never copied: the access database (who can sign in), Temporal, mail tokens and digest
    schedules, VocX recordings, **document files** (a copied document row has no file on
    the test box), `.env` and every secret.
  - Operator, once:
    1. On production: `ssh-keygen -t ed25519 -f ~/.ssh/prism-mirror -N ""`.
    2. On the test box: add the public key to `~ubuntu/.ssh/authorized_keys`, then run
       `sudo mkdir -p /opt/prism/mirror/incoming && sudo chown ubuntu /opt/prism/mirror/incoming`.
    3. On production, cron (server time UTC, 07:30 IST, after the night's work):
       `0 2 * * * sudo PRISM_ROOT=<production root> PRISM_MIRROR_SSH_KEY=/home/ubuntu/.ssh/prism-mirror <root>/prism-deploy.sh mirror-send ubuntu@16.4.181.14`.
    4. On the test box, cron:
       `*/15 * * * * MIRROR_QUIET=1 /opt/prism/prism-deploy.sh mirror-receive`.
       Register and PULSE stop for about a minute while a copy is swapped in.
  - Tried on the test box as a loopback (send to itself, receive, undo): 597 companies and
    7,011 findings before and after, healthy each time.
  - Also: the deploy script now adds `docker-compose.public-record.yml` when `.env` carries
    `PUBLIC_RECORD_FETCH_KEY`. A scripted upgrade used to drop the fetcher silently.
    Ignoring a mail conversation or Drive folder that is not queued is refused, an
    agents' batch is capped at 20 calls, and the watch-list limit is shown on the monitor
    status. Settings documented but never passed through are now wired: the bot lease,
    Drive depth and confidence, attachment backfill,
    `WORKFLOWS_RISK_GRADE_DOC_SECTIONS` and `WORKFLOWS_IRG_SECTION_REASONING_EFFORT`.
- **Register: a Drive file that moved company is never filed on the first one.** The
  earlier revision of an item was looked up across the whole tenant, so a file moved
  between customer folders was stored on, and superseded, the other company's copy. 0039
  repairs `document_sources`' tenant policy (an empty setting read as "no tenant", as 0026
  did for the enquiry tables).
- **PULSE: the daily check searches every promoter by name, and a short daily report is
  sent back.** A night's reports were measured firm by firm: the search agent ran a middle
  13 searches a firm, but one firm in four with promoters on record had none of them
  searched by name, and PULSE accepted any daily report as it came (another agent's run of
  one search a firm was recorded as a full night).
  - The daily depth now asks for every promoter and director the entry names, by full name
    with adverse words: three names to a query, all the queries in one search call, so a
    whole board costs the agent one call.
  - PULSE measures a daily report against its own short list: the Hindi and state-language
    searches, and a search under each name on record (first and last name in one query).
    A report short of it is filed as before, counted as shallow, and answered
    `"depth_ok": false` with who is missing, so the agent searches them and reports again.
    No number of searches or pages is asked for at this depth. A lead and an open sweep
    are not held to it.
  - Operator: no setting. An agent whose own instructions repeat the daily list (the
    scheduled task's prompt) needs the same line added, or its first report of each firm
    is sent back.
- **CAM: a draft that cannot finish costs nothing twice, and a finished one costs less.**
  On 20 Dec the engine's account ran out of credit in the middle of a CAM: 32 calls were
  refused, five parts were written as "could not be drafted", and that memo was saved over
  the complete one before it (the same fault as 27 Oct).
  - Out of credit (HTTP 402, or the provider saying so) is told apart from a refusal a retry
    may pass. The draft stops at the first one: nothing more is asked of the engine, the job
    fails with the reason in plain words, and **the memo on file is left as it was**. One
    word is asked of the engine before any document is read, so an empty account is said in
    a second (stage `preflight` in the usage).
  - What a stopped run had already paid for is kept (`app/cam_run.py`, under `runs/` on the
    fact-sheet volume, for 3 days) and taken by the next run on the same report instead of
    being asked again; a finished run clears it. Only identical requests are taken, so a
    changed document or prompt is written afresh. The workpaper says how many steps were
    kept, and `cam_draft_usage` logs `resumed_steps`.
  - Cheaper input, with nothing taken from the writers: every call of a draft now opens with
    what they all share (manifest, locked dataset, findings, tables, quality bar) and puts a
    part's own sources after it, and the first call with a given opening goes alone, so the
    provider holds the opening, at its lower rate, when the rest arrive. Usage now records
    `cached_tokens`, per call, per stage and per draft.
  - `WORKFLOWS_CAM_REPAIR_TOGETHER` (default off; Helm `api.cam.repairTogether`): a part's
    sub-sections that were sent back are corrected in one call instead of one each. Every
    rewrite is still checked on its own, and one that fails or does not come back is asked
    for once more. Compare a memo both ways before leaving it on.
  - Operator: rebuild `orchestrator`. To try the single repair call, set
    `WORKFLOWS_CAM_REPAIR_TOGETHER=true` in `deploy/compose/.env`. No migration.

- **CAM: the memo agrees with itself, and the amount it recommends with the term sheet.**
  From the credit review of a finished v2 draft.
  - `WORKFLOWS_CAM_WHOLE_REVIEW` (default off; Helm `api.cam.wholeReview`): once every part is
    written, the memo is read end to end, once for contradictions and once for clarity. Each
    point must quote the words it objects to, and only that sub-section is rewritten. A rewrite
    is kept when it holds on to the rest and fails no more checks than before. Machine QA says
    how many points were corrected and fails while any is left. PRISM corrects only what its own
    figures or arithmetic settle; where two passages disagree and neither does, both are named
    for the analyst. Before that, an open point goes back to the pages the document reader gave
    the draft: an answer counts only when the words that prove it are found on the page it
    names, with every figure in them. Machine QA shows the words, the file and the page, and for
    a point the file does not settle, what each document says. A rewrite that makes an open check read as done is refused. It costs three
    reads of the whole memo and one call per sub-section corrected.
  - Breaks in a document are not breaks in its meaning (`app/text_breaks.py`): a figure or word
    cut by a line, page, column or cell break is read whole, what runs over a page is searched
    and quoted as one (without the running header between), a table that goes on overleaf keeps
    its column names, and a long page is cut between lines, never inside a figure. A figure
    quoted in two pieces, one from each page, proves an answer only where the pieces run on.
  - The sizing is worked on the amount recommended as well as the amount asked for: cover,
    interest and DSCR. The term sheet's minimum security cover is read, the largest facility it
    allows is computed, and Machine QA fails a recommendation above it.
  - The Recommendation separates what is settled before sanction from what precedes the first
    disbursement (the borrowing entity, a covenant unmet on the first day, undisclosed debt).
  - A v2 repair is checked as the draft was. It was accepted on its length alone, so it could
    add a wrong figure or lose a table. One that still fails goes back once with more sources.
  - New checks: an event dated inside a year but placed after its end, "three concerns" followed
    by four, a malformed PAN, a certificate that nothing is open while checks are, and a base
    case that is not the stated growth on the latest sales.
  - Clean-up: HTML tags, "No finding set" columns and the "… is under PROPOSAL SUMMARY" lines are
    gone; file names read as names; a balance above its sanction is noted under the debt table.
  - Word export: a semicolon inside a cover date no longer makes a row of its own, and an
    underscore inside a word is no longer italics.
  - Operator: rebuild `orchestrator`; set `WORKFLOWS_CAM_WHOLE_REVIEW=true` in
    `deploy/compose/.env` to turn the whole-memo read on. Financial datasets are built again
    once, as their instructions changed.

- **PULSE: NCLT lists read properly, stories brought over from another report, research that finishes.**
  - NCLT: a cause list with no full stop after the serial number (Chennai) is split into its
    matters. Before, neighbouring matters read as one, with the wrong case and parties. A
    one-word brand is found under its registered name ("Solvanta Energy Private Limited").
  - `POST /v1/news/bot/findings` takes `"only_file": true`: stories from another desk's report
    are checked and filed, and the firm's own search record and window are left alone.
  - Digital presence: a run that asks again for the request it is working on gets it again.
    It was told "nothing is waiting" and stopped before its last call, so the report waited
    out its full time.
  - Capture is never cut in silence. A report's stories beyond the 15th were dropped; the
    answer now counts them (`items_not_taken`) and asks for them in a second report, and an
    e-mailed answer is taken whole. 25 leads are kept per firm and all are handed over, not 5.
  - The agents do not repeat PULSE's own work. Each firm on the worklist carries
    `pulse_covers`: whether its name was searched in the last day, and which official sources
    were read. The daily check skips those and goes to the local-language press, linked
    companies, misuse of the firm's name and the natural sources.
  - A report's search list is kept whole. It was cut at 60 entries, and the pages opened come
    last, so the most thorough deep checks were marked short and handed out again. The firm's
    card is taken under the name `card` as well as `identity_card`; it was dropped before.
  - `PULSE_BOT_QUIET_EVERY_DAYS` (default 1, every night): at 2 the search agents check a quiet
    firm (not a client, no adverse news in three months, no lead) every second night, half of
    them each night, over all the days since the last check. PULSE's own daily search of every
    firm is unchanged, and the digest counts resting firms apart from missed ones.
  - Operator steps: rebuild and recreate `pulse`, then reload the edge nginx. Cause lists read
    before this build are not read again.
- **CAM and IRG: a page that would not open is reported by its headline.**
  - The research keeps each page's headline. A page PRISM could not open or confirm is now
    one row in the report's last part: headline, what it is reported to say, why it is not
    confirmed, and the link. Adverse ones come first.
  - An adverse headline is told in the report's text as a headline to be checked. Before, the
    writer was given only a count. It never supports the rating.
  - The area tables hold confirmed findings only. The writer puts the findings that most
    change the credit view in the executive summary.
  - Operator steps: rebuild and recreate `pulse` and `orchestrator`, then reload the edge
    nginx. A dossier saved earlier shows the page's quoted words where it has no headline.
- **Digital presence: "confirmed" is stricter, repeats are dropped, every area is searched.**
  - A fact is confirmed only when its quoted words carry every figure in the statement.
    Something not found is no longer accepted as a fact: it goes in the "not found" list.
  - The same fact from the same page is kept once, whichever areas it was sent under and
    however it was worded.
  - Each area needs at least three searches of its own, listed under its name. The
    researcher is told not to retry a page that refused it by posing as a browser or
    through a proxy or copy.
  - Operator steps: rebuild and recreate `pulse`, then reload the edge nginx. Dossiers
    already saved keep their standings until they are researched again.
- **CAM and IRG: the firm's digital presence is researched when the report is asked for.**
  - Asking for a CAM draft or a full IRG report starts one research run on that firm, while
    its documents are read. It covers the registered identity, directors, website and
    plants, customers and tenders, ratings and funding, courts and regulators, news in
    English, Hindi and the state's language, reviews and hiring, and competitors. No firm
    is researched otherwise, and a dossier under 14 days old is reused.
  - PULSE opens every page and looks for the quoted words. Each fact reaches the writer
    with its standing. An adverse report PULSE could not confirm is kept out of the
    analysis and listed for a person to check.
  - Both reports gain a last part, "Digital presence and public information", written by
    code: every fact with its source, and what was looked for and not found. If the
    research failed or ran out of time, the report says so and why. Such an IRG is not kept
    for reuse.
  - The dossier is saved on the Register as the caller (`intel_type` `digital_presence`).
  - The IRG now also reads the saved public-record checks. It used to get titles only.
  - New PULSE routes: `/v1/research/requests` (services only) and
    `/v1/news/bot/research/{skill,next,findings}` (the task, with `X-Bot-Key`).
  - Operator steps: create the research task and its API trigger in claude.ai, set
    `PULSE_CLAUDE_RESEARCH_FIRE_URL`, `PULSE_CLAUDE_RESEARCH_FIRE_TOKEN` and
    `WORKFLOWS_DIGITAL_PRESENCE_ENABLED=true`, rebuild and recreate `pulse` and
    `orchestrator`, then reload the edge nginx. Off until then. See
    `docs/DIGITAL_PRESENCE.md`.
- **PULSE news: a full or deep check is held to Hindi and the state's own language.**
  - The agents were asked for both, but either one passed: a Karnataka firm searched only
    in Hindi counted as complete. PULSE now works out the firm's state from its identity
    card (the CIN, then the registered office) or the desk's record, and asks for each by name.
  - Marathi is told from Hindi by its own words and letters. Where the state is not known,
    any one Indian language still passes.
  - The worklist gives each firm its `languages`.
  - Operator steps: rebuild and recreate `pulse`, then reload the edge nginx. Firms checked
    before this keep their result until their next check.
- **PULSE news: the link check knows a firm by its brand, its group and its documents.**
  - A page is confirmed when it prints any name on the firm's identity card: a brand, a
    former name, the name its website carries, or its one coined word. Names match as whole
    words, and "ZEVO" matches "ZE VO". A card marked unconfirmed gives no names.
  - A story about a parent, subsidiary, sister, shareholder, guarantor or promoter is
    confirmed by a page naming that company, when the identity card ties it to the firm.
    The reading says so. The same page never confirms a story told as the firm's own.
  - PDFs on any public site are read (first 12 pages, up to 10 MB). Scans are still held.
  - Operator steps: rebuild and recreate `pulse`, then reload the edge nginx.
- **PULSE news: good news is no longer tagged Bad.**
  - A search agent's story whose link PULSE could not confirm lost the agent's verdict
    and was filed as `VERIFY`, which the screen showed as BAD. Order wins and funding
    rounds reached the desk as bad news. The verdict is now kept as `claimed`. Held good
    news is filed GOOD with category `unconfirmed`; anything else held stays amber.
  - News Radar names the kind of amber: BAD, WATCH, GROUP, VERIFY or CHECK. It says why a
    story is not confirmed, and lists a firm's bad stories before the ones to check.
  - Held stories still stay out of the email.
  - Operator steps: rebuild and recreate `pulse` and `ui`, then reload the edge nginx.
    Stories held before this change have no `claimed` and keep their amber.
- **PULSE news: a deep sweep of the whole book.**
  - A sweep can now be opened **deep**: every firm is handed at the deep depth over the
    sweep's window, past the nightly numbers. A firm is covered only when its deep check
    passes.
  - A firm short three times is covered and named in the sweep's `short` list (its
    stories are filed each time). A firm deep-checked in the last day is covered from the start.
  - Pages the agent labels as opened (`OPENED: https://…`) now count. Ones it says it
    could not read do not.
  - A promoter written with a role beside the name ("Ravi Menon (Managing Director)") is
    matched as the name. Before, a report that searched every promoter was still sent
    back for "the promoters and directors by name".
  - A firm short three times is covered and named in `short`, but stays owed. A later
    deep check that passes takes it off the list.
  - `GET /v1/news/bot/sweep` tells a scheduled batch whether a sweep is open and how far
    it is. A batch stops at once when none is, so an hourly schedule retries by itself
    after a usage limit and costs nothing once the sweep is done.
  - Route: `POST /v1/news/agents/{agent}/sweep` takes `"deep": true`. CLI:
    `python -m app.news.sweep_cli --deep`.
  - Operator steps: rebuild and recreate `pulse`, reload the edge nginx, then open the
    sweep. The CLI needs PULSE stopped: `stop pulse`, `run --rm --no-deps pulse python -m
    app.news.sweep_cli --agent claude --days 30 --deep`, `up -d pulse`.

- **PULSE news: a weekly deep check, and readings that say whether the story was opened.**
  - A week of runs showed the agent skimming: about 2 searches a firm, almost no pages
    opened, and stories judged on their headlines.
  - Each night PULSE hands up to 15 firms at a new **deep** depth: the full method with
    at least 15 searches, 5 pages opened and read, and the natural sources.
    - Order: clients (the Register's lifecycle) and firms with adverse news in the last
      90 days, weekly; the rest of the book monthly.
    - A deep report short of that is filed and answered with what is missing. The firm
      stays owed until one meets it.
  - Readings count `opened`. When most of a batch was judged on the headline, the answer
    tells the agent to open the stories.
  - News Radar's Claude row shows the week's deep checks; the run log shows stories opened.
  - Settings: `PULSE_BOT_DEEP_PER_NIGHT` (15, 0 = off) and `PULSE_BOT_DEEP_EVERY_DAYS` (7),
    in Compose and Helm (`bot.deepPerNight`, `bot.deepEveryDays`).
  - Operator steps: rebuild and recreate `pulse` and `ui`, reload the edge nginx. Update
    the agent's scheduled task to fetch the new skill (it does, each run).

- **News Radar: the top of the screen is a brief for the desk, not an operator's log.**
  - The monitor strip, the "what the radar caught" tiles and the agents' run table are
    replaced by one section, *Today on the book* (`pages/Tools/NewsBrief.tsx`):
    - *Waiting for a look*: the ugly and bad stories nobody has marked seen, grouped by
      firm. Firms with money out come first, then those with an ugly story. Each story
      shows why it was flagged (the agent's reading, the record's terms or the rule)
      and who found it, with Seen and Not relevant in place. Six firms are shown;
      "show them in the list" filters the list to the rest.
    - *How the book is watched*: one row each for the name search, the live feeds, the
      official records (SEBI, IBBI, NSE, CRISIL, ICRA, CARE, NCLT), Claude and Grok.
      Each row has a state mark and the number that matters, in words. Gaps, failed
      feeds and sources out of reach open on click. The agents' run log is one click
      down, and settings names no longer appear on screen.
    - *Who found the ugly or bad stories first*: one bar across the four finders. A
      finder filters the list.
  - The seven secondary toolbar buttons are now one *More* menu, each with a line
    saying what it does. Icons drawn as emoji are gone from the toolbar and the brief.
  - Filters set from the brief show as chips above the list, so a narrowed list
    always says why.
  - The live channel's "latest catches" list is no longer shown. It kept stories an
    agent had already set aside. The brief reads from the Register's findings, which
    leave dismissed stories out.
  - Operator steps: rebuild and recreate `ui`, then reload the edge nginx.

- **PULSE news: rating-agency actions and NCLT cause lists, read by PULSE itself.**
  - Scored against the desk's own events, 5 of 22 misses were a rating action (4) or an
    NCLT listing (1) that no news outlet carried. Both are now official sources, read
    once for the whole book and matched by registered name, like SEBI, IBBI and NSE.
  - *Ratings* (`app/news/ratings.py`), filed as `Regulatory` rows:
    - CRISIL's rating list: the last 400 actions each pass, 1,500 once a day.
    - ICRA's rationales, walked forward by id from the last one read.
    - CARE's rating list: 2 pages each pass, 8 once a day.
    - A default grade is red. A downgrade, negative outlook or watch, or "issuer not
      cooperating" is amber. Other actions are filed green.
    - India Ratings, Acuité, Brickwork and Infomerics have no list a server can read,
      and the screen names them as not covered.
  - *NCLT* (`app/news/nclt.py`): the index at `nclt.gov.in/all-cause-list` lists one
    PDF per court per day. Each new list is read once (pypdf) and searched for every
    watched firm.
    - The name must stand as a party: followed by a company-form word or "Vs", and
      preceded by "Vs", "M/s", a number or a column word. A name inside a longer
      company's name never matches.
    - The filing states the case number, the parties, the section and the purpose.
      It says whether the firm is the respondent ("a petition, not an admission") or
      the petitioner (owed money). A 230-232 scheme is filed as restructuring.
    - A list that cannot be read is named in the status and tried on the next pass.
  - Operator: rebuild `pulse` (new dependency `pypdf==5.1.0`), then reload nginx. New
    settings `PULSE_OFFICIAL_RATINGS` and `PULSE_OFFICIAL_NCLT` (both default true) are
    in Compose and Helm (`monitor.ratings`, `monitor.nclt`).

- **PULSE news: the search agents read every story PULSE filed unread.**
  - The rules grade a story from its headline. The paid analyst reads only adverse ones,
    and only while it has credit. The rest reached the screen unread. Scored against the
    desk's own list of 64 events for 17 Nov – 6 Dec (on cipher-test's Register), PULSE
    had 28 and 3 more partly: two filed GREEN that were stress (a margin squeeze headlined
    "Q2 results", payables tripling), and namesakes (a Nasdaq chip maker sharing a firm's name) on screen.
  - A reading queue (`app/news/reading.py`): `GET /v1/news/bot/reading` and
    `POST /v1/news/bot/readings`, and the MCP tools `get_stories_to_read` and
    `file_readings`, all behind the Bot's key. It hands out stories filed unread in the
    last 7 days, adverse first, then the newest. Each story goes with the firm's public
    facts and known events, and is leased to one agent for 2 hours.
  - The agent sends back the analyst's verdict. PULSE checks it the same way
    (`analyst.clean_verdict`, now shared). A link to another page is kept only when PULSE
    opens it and finds the firm named. Then the row is re-graded with the reading kept,
    or set aside as a namesake, noise or a repeat of a known event. A story set aside is
    dismissed with the reason (`set_aside`, `dismissed_by: reader`, and the reading under
    `reading`), never deleted. A low-confidence "not ours" is not dismissed: it stays
    on screen as SCREENED, saying so. A reading the Register refused is offered again
    and leaves no event behind.
  - Claude's brief makes it the reader: it reads up to 50 stories at the start of each
    run, then works the worklist. Grok reads after its worklist. The agents' runs table
    gains a Read column (read · re-graded · set aside), and a news line shows
    "📖 Claude: …" with the reading.
  - Operator: rebuild `pulse` and `ui`, then reload nginx. No new settings. Update the
    Claude scheduled task's prompt to start with the reading queue.

- **PULSE news: a live channel, leads for the agents, natural sources, and the proof
  on screen.**
  - *Live channel* (`app/news/live.py`): every 5 minutes, all day, PULSE reads ~50
    publishers' feeds (ET, Business Standard, Mint, BusinessLine, CNBC-TV18, Mercom, pv
    magazine, Saur Energy, LiveLaw, IBC Laws, Bhaskar, Amar Ujala, Jagran, Manorama,
    Sakshi, RBI, NSE announcements …) and 4 of ~30 sector-wide Google News searches
    with no firm name in them (English, Hindi, Marathi, Gujarati, Tamil, Telugu,
    Kannada), in turn. A new story that names a watched firm, by the monitor's own name
    rules, is filed at once through the monitor's door (same dedupe, the analyst reads
    it when one is set up), with `seen_at` and `published_at` in its payload. Exchange
    announcements are filed only when adverse. Stories older than 3 days are left to
    the night's search. SEBI, IBBI and NSE are read hourly all day, not only at night.
    Every feed that fails is named with its reason. `GET /v1/news/live`.
  - *Leads*: an adverse story PULSE found itself (feed, search, official record)
    becomes a lead. The search agents get lead firms first, at a new `lead` depth: take
    the story to its primary record, state the role, stage and amounts by the desk's
    reading rules, and look at the group and the natural sources.
  - *Natural sources*: the agents' brief now covers LinkedIn (through their search
    engine only; never signed in), X, the firm's website, employee and customer reviews,
    tenders and local TV. Grok leads on X; Claude on leads, LinkedIn and websites. A
    LinkedIn or X post is never opened by PULSE: it is filed on the agent's verbatim
    quote when that quote names the firm (otherwise not filed, and counted). A red
    resting on one post is filed amber until a second source says it, and the other
    agent is handed the post as a lead to corroborate. No person in the loop.
  - *News Radar*: a "What the radar caught" panel. It counts the window's stories by who
    found them first (live channel, agents, official records, night search) with
    red/amber, gives the median minutes from publication to filing, and shows the live
    channel's health and latest catches. A tile filters the list. Lines show ⚡ lag,
    and a LINKEDIN/X tag with the quoted words. The runs table adds leads and posts.
  - Operator: rebuild `pulse` and `ui`, then reload nginx. New settings (Compose and
    Helm, all defaulted): `PULSE_LIVE_ENABLED`, `PULSE_LIVE_EVERY_S`,
    `PULSE_LIVE_GOOGLE_PER_CYCLE`, `PULSE_LIVE_OFFICIAL_EVERY_S`,
    `PULSE_LIVE_MAX_AGE_DAYS`, `PULSE_LIVE_EXTRA_FEEDS` (`name|url,…`). Point the
    Claude task at `GET …/bot/skill` with `X-Bot-Agent: claude` so it reads its focus.
- **PULSE news: every firm, every day, over the last day.** With `PULSE_BOT_DAILY_ONLY`
  (on in Compose and Helm) the agents give every firm one search, two when there is a
  lead, whether or not its identity is settled. A firm missed for some days is searched
  from its last good search, up to 7 days back. An open sweep is worked at the same short
  depth: two searches a firm over its whole window, then the daily search takes over.
  Operator: rebuild `pulse`; schedule enough Claude runs to cover the book.
- **PULSE news: a sweep — every firm again, at full depth, over the last N days.**
  - Once a firm's identity is settled, the agents search it only over a day or two
    since its last good search. A sweep hands every watched firm to the agent once
    more at full depth over a set window (default 30 days, at most 90), searched
    today or not, until all are covered. It is a record in PULSE, not a session:
    the agent's scheduled runs and any started from the screen work through it
    together, and leases still keep two sessions off the same firm.
  - `POST /v1/news/agents/{claude|grok}/sweep {"days": 30}` (Admin or Management);
    `GET /v1/news/agents` now carries `sweeps` (days, total, covered, open).
  - Operator, without a sign-in: stop `pulse`, then
    `docker compose … run --rm --no-deps pulse python -m app.news.sweep_cli --agent claude --days 30`,
    then `up -d pulse` (the service holds the monitor file in memory).
- **News Radar: the agents' finds are marked on the screen.** Each finding a search
  agent found carries a small Claude or Grok logo (hover names the agent); the runs
  table in the Search agents panel uses the same logos. The mark is read from the label
  PULSE already files it under. Logo paths are from the MIT-licensed LobeHub icon set. A **🤖 Found by agents**
  chip shows only those finds, and combines with the colour and Live exposure filters.
  Operator: rebuild `ui`.
- **News Radar: the agents' full sweep is about breadth, not page reads.**
  - The agents may judge a story from its title and snippet, and open a page only
    when those leave who or what unclear. The 2-page minimum is gone.
  - A full sweep is now at least 10 searches, and adds (h): anything else about the
    company (plants, projects, customers, offtakers, products, tenders, jobs,
    complaints, reviews).
  - Operator: rebuild `pulse`, and update the Claude task's prompt to match.
- **Fix: a thin agent report answered 500 after it was filed.** The answer's `message`
  field went into the log line as an extra field, and Python's logging reserves that
  name. The story was already saved, but the agent saw a server error. Reserved keys
  are now kept out of the log line. Operator: rebuild `pulse`.
- **News Radar: the agents' full sweep goes beyond PULSE's own name search, and its depth
  is measured.** The first Claude run reported 19 firms with one or two searches each and
  no pages opened.
  - The served rules (REST `/skill` and the connector) now spell out what a full sweep
    covers: the registry; adverse news in English; Hindi and the state's language; the
    promoters by name; the rating agencies' sites; the exchanges, SEBI, NCLT, IBBI and
    the courts; the group; and X. It needs at least 8 searches and 2 pages opened.
  - The agent takes 3 firms at a time and is told never to skim to get through a list.
  - PULSE measures each full-depth report against that method and answers `depth_ok`
    with what is `missing`. It is never a gate: every story is filed to the Register
    and graded as usual.
  - Thin reports are counted per run and per night, and shown on the screen.
  - The agent's `searched` list now keeps up to 60 entries (it was 10).
  - Operator: rebuild `pulse` and `ui`. Update the Claude scheduled task's prompt
    (3 firms at a time; re-report a firm when `depth_ok` is false).
- **News Radar: run Claude from the screen, and a record of every agent run.**
  - A *Search agents* panel under the monitor shows the Claude and Grok runs, newest
    first. Each row shows: who started it (a person, or its schedule); firms reported
    against its limit; searches and pages the agent used, and searches per firm;
    stories filed, held and already on file; minutes; and a link to the run.
  - Admin and Management get **▶ Run Claude now** with a firm limit. PULSE enforces
    the limit: it stops handing out firms there, and refuses a second press while a
    run works.
  - Claude's service reports no tokens per run, so the panel says so and links the
    plan's usage page instead of showing a number it does not have.
  - New routes: `GET /v1/news/agents` and `POST /v1/news/agents/claude/run`.
  - Operator: in claude.ai/code/routines, open the PULSE task → Trigger → API →
    Generate token. Put the URL in `PULSE_CLAUDE_FIRE_URL` and the token in
    `PULSE_CLAUDE_FIRE_TOKEN` (`.env`; Helm `claudeAgent.*`, off by default).
    Optionally set `PULSE_CLAUDE_RUN_FIRMS` (default 50). Rebuild `pulse` and `ui`.
- **News Radar: the agent door accepts a proxied key and says why it refused.** An agent
  whose key is injected by a network proxy (Claude's cloud environments add `Bearer ` in
  front by default) now gets in: PULSE strips a leading `Bearer ` before comparing.
  A refusal now logs `key_len`, `want_len` and `had_bearer` beside `has_key` — never
  the value — so a wrong length (wrong secret) can be told from a wrong character.
  Operator: none; rebuild `pulse`.
- **News Radar: Claude joins Grok as a search agent.** The same worklist, connector and
  filing serve any outside agent; each says who it is in `X-Bot-Agent` (`claude` or
  `grok`, default grok). Claude's finds are filed as *Claude search* with a rust CLAUDE tag
  in the morning email (Grok's stay purple GROK BOT); the coverage lines name every agent
  and how many firms each searched, and say in amber when none ran or a night fell short
  of the whole book. Claude runs as a Claude Code scheduled task on the account's
  subscription (no per-call API), calling `/pulse/v1/news/bot/*` with the key added by the
  task environment's network secret. *Operator:* recreate `pulse`; see `docs/NEWS_RADAR.md`.

- **News Radar: a daily depth, so the whole book fits a flat Grok plan.** A firm whose
  identity was settled on an earlier sweep comes with `depth: "daily"`: no identity
  work, at most two searches over its day-or-two window, a page opened only to confirm
  a hit. The full method stays for a firm's first sweep. *Operator:* recreate `pulse`.

- **News Radar: the connector tells the model to call its tools directly.** In a Grok
  chat the model web-searched the connector's own tool names before calling them, a
  wasted search on every run. The instructions now say these are the connector's tools.
  *Operator:* recreate `pulse`.

- **News Radar: every firm, every day — and the Bot files ten firms a call.** The Bot's
  nightly cap is gone by default (`PULSE_BOT_FIRMS_PER_NIGHT=0`; a number is an emergency
  brake only). The digest says in amber when the Bot's last night swept fewer than all
  firms, and how many it missed. New connector tool `file_findings_batch` files up to 10
  firms' reports in one call; the instructions ask for 10 firms a round.
  *Operator:* remove `PULSE_BOT_FIRMS_PER_NIGHT=60` from `.env` if set. Recreate `pulse`.
  In Grok Bot, refresh the connector's tool list.

- **News Radar: the paid analyst's daily cap is $1, not $5.** The searching runs on the
  flat Grok Bot seat; the per-call API reads only the day's new ADVERSE stories (UGLY/BAD
  by the rules) — positive and policy news is filed by the rules unread
  (`PULSE_ANALYST_ADVERSE_ONLY`, default on) — and past $1 the rest are graded by
  headline (the digest counts them). *Operator:* set
  `PULSE_ANALYST_DAILY_USD=1` in `.env` if it holds 5; recreate `pulse`.

- **News Radar: the morning digest marks the Grok Bot's finds, and the Bot has a nightly
  allowance.** A story the Bot found carries a purple GROK BOT tag (GROK TASK for the
  e-mail route) and each firm's card counts them; the coverage lines say what the Bot
  searched, added, found already on file and held — or, in amber, that it did not run, so
  the digest is PULSE's own search only. PULSE now hands the Bot at most
  `PULSE_BOT_FIRMS_PER_NIGHT` firms a desk day (default 60, flagged firms first) so the
  seat's weekly usage pool lasts the week; past it the worklist answers `done` with the
  reason.
  *Operator:* optional `PULSE_BOT_FIRMS_PER_NIGHT` in `.env` (Helm `bot.firmsPerNight`).
  Keep Auto Top-up off on the Grok account. Rebuild and recreate `pulse`, reload nginx.

- **News Radar: a Bot story the desk already has is answered as "already on file", not
  as "held".** The Bot's report counted every unconfirmed story as held for a person, even
  one the nightly search had filed days before and PULSE rightly did not file again — so
  the Bot told the desk two stories awaited review when none did (first live Grok Bot run
  on cipher-test, 9 Dec). `file_findings` and `/v1/news/bot/findings` now answer
  `already_on_file`, count `held` only among new stories, and keep the count on the firm.
  *Operator:* rebuild and recreate `pulse`, reload nginx.

- **News Radar: a Grok seat without the Bot's computer can work the book — as an MCP
  connector, or by e-mail.** The Bot bridge needed the Bot's cloud computer to call PULSE;
  a seat without one could not. Two routes that need no computer:
  - `POST /pulse/v1/news/bot/mcp` — PULSE as a remote MCP server (three tools:
    `get_sweep_instructions`, `get_next_firms`, `file_findings`) that a Grok Bot custom
    connector calls from xAI's connector service. Same key, worklist, link checks and
    filing as the bridge.
  - The Grok app's scheduled task: `GET /pulse/v1/news/grok-task` (Admin/Management)
    gives the prompt; the task e-mails its answer to a mailbox connected to the mail
    reader, which hands a message carrying the `PRISM-NEWS v1` block to the news monitor
    (only from `PULSE_GROK_MAIL_SENDERS`; others counted and left). Firms travel by a
    short code, not the Register id; a firm the answer does not mention is not marked
    searched; each message is read once. Findings are labelled *Grok task search*.
  - *Operator:* no new secret. The MCP path sits under `/pulse/v1/news/bot/*`, already
    exempt at the gateway. Add `PULSE_GROK_MAIL_SENDERS` to `.env` only to change the
    default `x.ai,grok.com`. Rebuild and recreate `pulse`, reload nginx. The connector
    needs an edge certificate a public client trusts. In Grok Bot: Connect apps → Add a
    custom connector → Remote HTTPS, `https://<edge>/pulse/v1/news/bot/mcp`, header
    `X-Bot-Key`. See `docs/NEWS_RADAR.md`.

- **News Radar: the nightly search can run on a monthly Grok Bot seat instead of the
  paid API.** Searching the whole book through the API is hundreds of dollars a day; a
  Grok Bot routine on an X Subscription seat is a flat monthly price. PULSE now has a
  narrow door for it — `/pulse/v1/news/bot/skill`, `/worklist`, `/findings` — that hands
  out firms (public identity only, the search window, the known events) and takes back
  findings. PULSE opens every link itself (public addresses only, redirects rechecked):
  a page that names the firm, or an official site's document, is confirmed; anything
  else is held as `VERIFY` saying why. Findings then go through the same event memory
  and filing as the analyst's. Off until a key is set.
  - Gateway: `/pulse/v1/news/bot/*` joins the paths that need no user sign-in; PULSE
    checks `X-Bot-Key` itself and answers 404 while it has none.
  - *Operator:* generate a secret of 32+ characters (`openssl rand -hex 24`), put
    `PULSE_BOT_KEY=<it>` and `PULSE_BOT_BASE_URL=https://<edge>/pulse/v1/news/bot` in
    `deploy/compose/.env`, set `PULSE_ANALYST_DISCOVER_PER_NIGHT=0`; rebuild and
    recreate `pulse` **and `gateway`**, then reload nginx. In Grok Bot: a skill that
    fetches `/skill` each run, the key through its credential flow, a nightly routine;
    Additional Usage capped at $0. See `docs/NEWS_RADAR.md` § The Grok Bot bridge.

- **News Radar: the search desk covers the whole book every night, and the record
  builds.** A firm's first search sweeps 30 days; each night after that looks back from
  its last good search (a day's overlap), so a missed night loses nothing. The news desk
  first settles which registered company a firm is (legal name, CIN, parent, promoters
  and directors), keeps it on the firm, and searches the promoters by name from then on.
  Two more desks search only the rating agencies' sites and the exchanges, SEBI, NCLT and
  IBBI. A later report of a known matter is an `UPDATE` saying what moved. Rules tuned
  against the desk's 20-day benchmark: namesakes only on a fact that rules the firm out,
  a parent's or offtaker's event always `GROUP`, results judged by their figures,
  growth news kept, stock screens and routine exits screened.
  - Review fixes: a failed Register write no longer loses its story or pays for it twice;
    a lead contact's name never leaves; a story refused by the name rules is filed only
    if confirmed; the provider's own error text (which can carry the account id) no
    longer reaches rows or the email; unpriced or timed-out calls count against the
    budget; three failures pause the analyst; a malformed answer no longer ends the
    pass; official history is not sent to the reader; the email lists adverse-looking
    stories the analyst set aside, and an event leads with its latest state.
  - *Operator:* to cover the whole book set `PULSE_ANALYST_DISCOVER_PER_NIGHT` to the
    number of watched firms and size `PULSE_ANALYST_DAILY_USD` for it (≈ $0.30–0.50 a
    firm). New optional settings: `PULSE_ANALYST_FIRST_SWEEP_DAYS` (30),
    `PULSE_ANALYST_DISCOVER_WINDOW_DAYS` (now 2), `PULSE_ANALYST_DISCOVER_DESKS`,
    `PULSE_ANALYST_EFFORT`, `…_READ_TOOL_CALLS`, `…_DISCOVER_TOOL_CALLS`,
    `…_X_SEARCH`, `PULSE_GROK_BASE_URL` — now passed through Compose and Helm. Rebuild
    and recreate `pulse`.

- **News Radar: an analyst reads every new story before it is filed, and searches for
  the firms that matter.** Compared with the desk's own morning note over twenty days
  (17 Nov–6 Dec 2026), the radar's digest found a quarter of the risk events it should
  have, and a quarter of its headlines were about someone else: namesakes, a parent's
  event under its subsidiary, a dismissed petition shown as live, one sale counted nine
  times. The rules read headlines; nothing opened the story.
  - Now, with a key set, a model that can search and open pages reads each new story:
    is it this firm or a namesake, who it happened to, the firm's role, the stage in
    words that do not overstate, how serious, and whether the desk already has the
    event. A namesake is set aside with the fact that tells it apart (remembered, not
    filed, not read twice). A second report of an event is counted on it, not filed
    again; a change of state is an `UPDATE`; an old fact never sent is a `LATE FIND`.
  - The digest email prints the reading under each headline — What, Evam, Next, whose
    event it is, the stage, the page the analyst read — and groups reports by event.
    `GROUP` and `WATCH` are amber and say which they are. Unconfirmed and low-value items
    stay on the screen and out of the email, counted in its coverage line.
  - For a few firms a night (off by default) the analyst searches for itself: filings,
    rating rationales, tribunal orders, regional and foreign press, X.
    `POST /v1/news/monitor/scan {"scope":"firm","entity_id":…,"deep":true}` does one firm.
  - **Only public facts leave**: names, sector, city, CIN, website, analyst-listed
    directors and the public story. Never our relationship with the firm, a lead's
    contact, an amount or a remark. A link the model did not open is dropped. A story it
    could not read is filed by the rules and says so. The daily re-check leaves a
    reading alone.
  - The day has a dollar budget; `GET /v1/news/monitor` → `analyst` shows spend, counts
    and what was set aside, with reasons. Measured: 4–12 cents a story, ~20 cents a
    firm's search.
  - Without a key nothing changes. See `docs/NEWS_RADAR.md` § The analyst.
  - *Operator:* put `PULSE_GROK_API_KEY=<key>` (or `GROK_API_KEY`) in
    `deploy/compose/.env`; optional `PULSE_ANALYST_DAILY_USD=5`,
    `PULSE_ANALYST_DISCOVER_PER_NIGHT=0`, `PULSE_ANALYST_MODEL=grok-4.7`. Rebuild and
    **recreate** `pulse` (a restart does not pick up new environment). PULSE needs
    outbound HTTPS to `api.x.ai`. Check: `GET /pulse/v1/news/monitor` shows
    `analyst.enabled: true`.

- **Studio → CAM: the documents are read once, whatever the number of models.** In a
  comparison each model redid the groundwork: 64 documents' fact sheets and the locked
  dataset, per model. That doubled the tokens and gave each CAM its own "facts".
  - Now, with models picked, the deployment's CAM engine does the groundwork once:
    fact sheets, financial dataset, its correction, public checks (`GROUNDWORK` steps).
    Each chosen model writes the CAM (plans, sections, review, repairs, title) from the
    same facts.
  - Calls asked by several models at once are made once; the others wait for the same
    answer.
  - The groundwork has its own meter. It is shown once ("Shared groundwork by …"), each
    card counts only its model's writing, and the ledger has one `cam groundwork` row.
  - Fact sheets are cached on the CAM engine, so **writing again with another model skips
    the reading**. Stop on the last running model also stops the shared groundwork.
  - Only fact sheets and datasets are cached; sections never are, so one model can never
    be handed another's writing.
  - The option **Same groundwork for every model** is on by default. Off = each model
    does everything itself (`shared_groundwork: false`).
  - Operator step: rebuild `orchestrator` and `ui`.

- **A model at its own default no longer reasons away its whole budget, again and
  again.** On 23 Nov DeepSeek V4.1 Flash, run at its default effort in a Studio CAM,
  spent 32,000 tokens thinking with no answer on each dataset correction call.
  - The engine's "ask again at low" safety net only covered an explicit effort above
    "low". `OpenAICompatEngine.fallback_effort` now extends it to a model sent no effort.
  - Studio sets it for every model it picks that takes "low" (GLM, DeepSeek); Sarvam 105B,
    which takes no "low", is unchanged.
  - The deployment's CAM engine is unchanged (it is sent an explicit effort).
  - Operator step: rebuild `orchestrator`.

- **Studio → CAM: a long step shows that it is working.** Calls and tokens only moved
  between steps, so a step of many minutes looked frozen. On 23 Nov a DeepSeek dataset,
  continued four times past the 32k output limit and then corrected, sat at "Locking the
  financial dataset — 0 of 1" for 15 minutes.
  - The job view now carries the live counts. Each card shows what it is doing: "working:
    correcting the financial dataset · 3 calls in this step · last answer 40s ago (it hit
    the output limit — continuing)".
  - `UsageMeter` records the last call's step, time and finish.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Fix: a CAM no longer crashes on a long reference number in a document.** On
  23 Nov a Studio CAM from 64 real documents failed after 13 minutes with
  `[<class 'decimal.InvalidOperation'>]`.
  - **Cause:** the pipeline's number checks index every figure in the documents at
    rupee, lakh and crore scale, rounded. A long digit run, such as a 21-digit bank
    reference (UTR) or an account number, times 10,000,000 and rounded, runs past
    Python Decimal's 28 digits and raised.
  - The same pattern existed in six places (`figure_index`, `_indexed`, `_traced`,
    `statement_math._matches` and `_inr`, `cam_ratios.trace`, `cam_eval`). A figure no
    rounding can hold is now skipped (it is no amount); real figures match as before.
  - **This is the CAM pipeline itself, so it also fixes the CAM workbench, and
    production has the same bug until deployed there.**
  - **Failures say what happened.** An internal error now reads "PRISM's drafting
    stopped at <stage> on an internal error (<type>) — a fault in PRISM, not in your
    documents", and the full traceback is logged (`cam_draft_failed`,
    `studio_cam_draft_failed`). Before, only the bare repr was shown and logged.
  - Operator step: rebuild `orchestrator` (and `workflows`, which shares the image).

- **Studio usage no longer resets to zero on a restart or deploy.** The usage ledger
  (tokens, calls, characters, audio) was held in the orchestrator's memory, so every
  restart or deploy set it back to 0.
  - Each call is now also appended to a month's file in Studio's data folder
    (`<WORKFLOWS_STUDIO_DATA_DIR>/usage/usage-YYYY-MM.jsonl`, backed up with the chats).
    The totals, per person and per model, and the recent calls are rebuilt from those
    files at start. A line cut short by a crash is skipped; the rest still count.
  - The Usage tab says the counts are kept and since when. A failure to write is shown
    there, and never breaks the call being counted.
  - Without a data folder it is memory only, as before, and the tab says so.
  - Counts made before this change were never written down, so they cannot be
    recovered.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio → CAM: choose the model that writes the CAM, or several side by side.**
  Step 3 has a **Written by** choice:
  - **PRISM's CAM engine** (the default, as the workbench: `WORKFLOWS_CAM_ENGINE`, GLM 5.3
    at the deployment's effort).
  - **Any Studio model**, or **Compare**: several models, each writing its own complete CAM
    side by side, with one shared reasoning setting.
  - Each card shows live progress, calls and tokens, and marks the fastest and the
    leanest. When done it shows parts and length, a **Preview**, and **Work on this CAM**,
    which opens it for section rewrites. Every CAM is kept in *Your CAMs*, titled
    "<title> — <model>". Each card has its own **Stop**.
  - A model needs at least 100k context to write a full CAM. Sarvam 105B Conversations
    (32k) is not offered for it and is refused by name; it can still rewrite a part. A
    128k model (Sarvam 105B) has the pipeline's per-call budgets cut to fit
    (`cam_budgets`).
  - Checked against Sarvam (23 Nov): GLM 5.3, GLM 5.3 Flash, Sarvam 105B and DeepSeek
    V4.1 Flash all answer through the CAM engine's path.
  - Cost: each model writes a whole CAM (one full CAM has run to about 2M tokens). The
    screen says so before Compare.
  - API: `POST …/packs/{id}/draft` takes `models` and `reasoning_effort`; with several
    models it answers `{group, jobs}`.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio → CAM: Stop while it is being written.** A **Stop** button sits beside the
  progress while the CAM is written (`POST /v1/studio/cam/jobs/{id}/stop`). It cancels the
  calls in flight. The pipeline only returns the CAM at the end, so nothing partial is
  kept. The screen says where it stopped, and the tokens already spent are still counted
  in the usage ledger. A section rewrite already had Stop.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio → CAM: rework any part with any model, and keep every version.**
  - **Part by part.** A written CAM shows one card per `## ` part (title page, Proposal
    Summary, each SECTION and ANNEXURE). Each card has **Suggest edits and rewrite**.
  - **Your suggestion, any model, or several side by side.** Write what should change,
    pick one Studio model or compare several (the Chat's chips and reasoning settings),
    and the rewrites stream in side by side.
  - **What each model reads:** the credit team's rules (Block A), that part's own
    instruction from the master prompt (as the pipeline composes it), the locked
    financial dataset, the documents as reviewed, the rest of the CAM (for consistency),
    the part as it stands, and the suggestion. A model with a smaller context gets what
    fits, and is told in a notice what was cut.
  - **Use this version** replaces the part. It keeps its heading and place, even if a
    model renamed it or added `## ` headings. Each part shows how often it was rewritten,
    by which models and why.
  - **Every kept change is a version.** Written CAMs are now kept on the server in
    Studio's data folder (`<WORKFLOWS_STUDIO_DATA_DIR>/cam`, backed up with the chats),
    together with what they were written from. They survive restarts and deploys.
  - **Your CAMs** reopens one to keep rewriting its parts. **Versions** lists every
    version, and restoring one makes it the newest. Delete moves a CAM aside rather than
    destroying it.
  - A CAM is marked done only once its first version is saved. A save that fails is
    shown on the CAM, never swallowed.
  - Studio's chat call is now shared (`_model_check`, `_answer`), so a part's rewrite
    has the same model gate, streaming and usage counting as the chat. It is counted as
    `cam-section` in the ledger.
  - Routes: `GET /v1/studio/cam/jobs/{id}/sections`, `POST …/sections/{i}/rewrite`
    (streamed), `PUT …/sections/{i}`, `GET …/versions`, `POST …/restore`,
    `GET /v1/studio/cam/saved`, `DELETE /v1/studio/cam/saved/{id}`.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio → CAM: review and edit what the CAM reads, before it is written.** After the
  files are read, **Review and edit the content** opens every document as the CAM will
  read it.
  - Each document is shown page by page (DocRAG's `[page N]` markers), laid out as
    Markdown with tables as tables. Its warnings are shown, and what could not be read
    is listed beside it.
  - **Edit** a page as text (correct a figure, delete lines), **remove a page**, **leave a
    document out** (its tick box), or **reset** it to what was read. What was read is kept
    beside every edit.
  - The CAM is written from exactly that: the documents left in, with their edits. The
    draft records how many were left out and edited, and step 3 says so before writing.
    Leaving everything out, or emptying a document, is refused by name.
  - Routes: `GET`/`PUT /v1/studio/cam/packs/{id}/documents/{key}`
    (`{text}`, `{excluded}`, `{reset}`).
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio chats are kept on the server, with versions.** They lived only in the
  browser, so they were lost when its storage filled (a chat with files holds their
  text), on another machine, or when site data was cleared.
  - Each Admin's chats are saved in the orchestrator's new `studiodata` volume, one
    folder per Admin.
  - Every saved change is a **version**: one per finished answer, plus one when the chat's
    instructions change. A save identical to the newest version is skipped, and the newest
    50 are kept (`WORKFLOWS_STUDIO_CHAT_VERSIONS`).
  - The **History** button on a chat lists its versions. Any version can be **restored**
    (it becomes the newest; later ones stay in the history) or **opened as a copy**.
  - Versions are written atomically, and a deleted chat is moved aside
    (`.deleted-<time>-<id>`), not destroyed. A chat may be up to 25 MB
    (`WORKFLOWS_STUDIO_CHAT_MAX_MB`); past that it is refused by name.
  - Chats already in a browser are **imported once**, the first time Studio opens there.
    The browser's copy is left untouched.
  - **Nightly backup:** `filebackup` now also archives the volume
    (`/backups/studio-<ts>.tar.gz`, verified, kept `PGBACKUP_KEEP` days).
  - Without `WORKFLOWS_STUDIO_DATA_DIR` the routes answer 404, and the screen says chats
    stay in this browser. Helm: `api.studio.dataDir` (mount a volume yourself; the chart
    does not create one).
  - Routes: `GET /v1/studio/conversations`, `GET`/`PUT`/`DELETE …/{id}` (`?version=n`),
    `GET …/{id}/versions`.
  - Operator step: rebuild `orchestrator` and `ui`, then recreate `filebackup`.
    The image now creates `/data/studio` owned by the worker, so the fresh volume is
    writable.

- **Studio → CAM: drop one zip of a borrower's papers, get a CAM written by the credit
  team's rules.** A new **CAM** tab in Studio (Admin only):
  1. **Drop the folder as a zip, or several zips or files.** Zips inside zips are opened up
     to 5 levels down. The archive's limits still cover every level: 200 files and 250 MB
     unpacked. Each upload may be up to 45 MB (the edge takes 64 MB a request), and a bigger
     folder goes in as several zips added to the same pack.
  2. **Every file is read the way the CAM workbench reads it.** DocRAG gives the structure
     and tables, and Sarvam OCR reads scans. Each file is listed as read (pages,
     characters, warnings) or not read, with the reason: password-protected, nested too
     deep, no text, not a document, or "the same file as … — read once".
  3. **Pick the master prompt** from the Register (the same list as the Prompts tab, read
     as the Admin) or upload your own. You can add an optional instruction.
  4. **The CAM's own staged pipeline writes it**, with the deployment's CAM engine and
     harness: a fact sheet per document, a locked financial dataset, then section by
     section, reviewed and repaired. Progress and tokens show live. The result shows the
     CAM, the financial workpaper and the drafter's notes, and downloads as Word.
  - **Nothing is stored or filed.** The files, the text read from them and the draft live
    in the orchestrator's memory for 6 hours, at most 4 packs and 10 drafts per Admin. A
    restart clears them. The fact-sheet cache is in memory too, never the workbench's
    disk cache. Nothing goes to the Data Register.
  - **Honest about what is missing.** There is no deal record and no public-source check
    behind a Studio CAM. The pipeline is told so, and writes "not on record" or
    "checks pending" rather than assuming. Only a sectioned master prompt (three or more
    `SECTION n:` / `ANNEXURE <Roman>:` headings) is taken.
  - Each pack read and each CAM is a row in Studio's usage ledger, with tokens.
  - `archive.unpack_zip` takes `max_depth`. The Register's readers (CAM workbench, risk
    grade, Company 360) keep one nested level, unchanged.
  - Routes: `POST /v1/studio/cam/packs`, `POST …/packs/{id}/files`, `GET`/`DELETE
    …/packs/{id}`, `POST …/packs/{id}/draft`, `GET /v1/studio/cam/jobs/{id}`,
    `POST /v1/studio/cam/docx`.
  - New setting: `WORKFLOWS_STUDIO_CAM_MAX_FILE_MB` (default 45; Compose, and Helm
    `api.studio.camMaxFileMb`).
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio offers only what works for this key, and every reasoning effort is a real
  setting.** Every effort word was measured live (23 Nov 2026) by sending it to Sarvam and
  counting reasoning tokens, over two questions with two or three runs each:
  - **GLM 5.3 and GLM 5.3 Flash** take low, high and max only. Each step reasons more:
    on GLM 5.3 the median was 190, then 324, then 1,587 tokens. Unchanged.
  - **DeepSeek V4.1 Flash**: "none" turns thinking off (0 tokens), and low to max rises
    steadily (568, 619, 653, 804). Unchanged. "None" is now shown as "off (no thinking)".
  - **Sarvam 105B** accepts any word, even "xhigh". Low, medium and high made no
    measurable difference (medians 3,286, 2,686 and 2,821), so they are removed. It now
    offers its default (thinking on) or "off". With thinking off it got the harder
    question wrong 2 times in 3. A saved chat that used a removed effort reopens on the
    default.
  - **Not available = not shown.** Beta models this key cannot call (DeepSeek V4 Pro,
    Kimi K3) are left out of the Chat model menu, the Compare chips and the Prompts menu.
    The "send pictures to…" hint names only models the key can use. The 12 text-to-speech
    languages that need Sarvam beta access are left out of the Speech list, and read-aloud
    says so for them. All of these return on their own once Sarvam enables them for the
    key.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio: fixes from a live test of every combination (23 Nov 2026).** 282 calls against
  Sarvam on cipher-test covered each model × reasoning effort, temperature, system prompt,
  history, max tokens, pictures, compare, stop, ~200k-token prompts, every language on
  each language and speech API, and each file type. Chat, compare, files, translation and
  detection all worked. What did not, and what changed:
  - **Transliteration takes 11 languages, not 23.** Sarvam answered a bare 400 for the
    other twelve. The Language tab now lists only the eleven, and the orchestrator refuses
    the rest by name.
  - **Saarika hears 11 languages; Saaras v3 hears all 23.** The Speech tab's language
    list now follows the chosen model. Saarika with, say, Urdu is refused with "use
    saaras:v3" before anything is sent to Sarvam.
  - **Text to speech: 12 languages are a Sarvam beta for this key.** They stay on the
    list, marked "Sarvam beta, needs access", so they work the day Sarvam enables them.
  - **Field errors are named.** A temperature over 2 or max tokens under 16 used to show
    "One or more fields are invalid". The browser now catches both before sending, and
    any 422 names its field. An empty upload is named ("x.txt is empty") rather than
    called invalid.
  - **Pictures sent to a text-only model are said so.** The answer carries "Pictures not
    sent — reads text only". The image-reader hints name every model that reads
    pictures, not only GLM 5.3 Flash.
  - **Language detection that fails is not taken as English.** Sarvam's detector returns
    no code for Urdu. Translate and read-aloud now say "could not tell which language"
    instead of translating or speaking it as English. Read-aloud no longer speaks
    Markdown marks (#, **, table pipes).
  - The chat history is saved a moment after the last change rather than on every
    streamed token. A long chat with files had been rewritten to browser storage on every
    piece of every answer. The master-prompt error now says what the pipeline needs (three
    or more `SECTION n:` / `ANNEXURE <Roman>:` headings).
  - Seen but unchanged: DeepSeek V4 Pro and Kimi K3 still need Sarvam to enable the beta
    for the key (refused with that reason). Sarvam 105B Conversations has a 32k context,
    and Sarvam counts the full answer budget against it, so a long document there is
    refused in Sarvam's words.
  - Operator step: rebuild `orchestrator` and `ui`.

- **Studio: compare models side by side.** Chat and Prompts each have a *Single model /
  Compare* switch. Single works as before. Compare sends the same message (or prompt run)
  to the models the Admin picks — every Studio model is a chip on the bar; click to add or
  remove it, none is chosen for you, and the pick is remembered in the browser. The answers
  show in columns as they stream, each with its tokens and time, and the fastest and the
  leanest are marked once two or more finish. A model the key may not call is greyed with
  the reason.
  - Each model is its own call and its own row in the usage ledger; one model failing or
    refused (e.g. a beta model without access) shows its reason in its card and does not
    stop the others. Stop halts them all.
  - In a comparison chat every model keeps its own thread — on a follow-up each sees the
    user's messages and its *own* earlier answers. A comparison reopens as one.
  - One reasoning setting is shared; each model uses it where it offers that effort,
    otherwise its own default (the card says which). Max tokens is capped per model.
  - UI only (ATLAS); no orchestrator change. Operator step: rebuild the `ui` image.

- **Public-record agents: defences against poisoned pages, a review step, and a
  firewall for the browser.** Full description: `docs/PUBLIC_RECORD_AGENTS.md`.
  - **Hidden text is never read.** Text a person would not see (`hidden`,
    `display:none`, `visibility:hidden`, zero-size, off-screen) is dropped and counted,
    in the plain reader and in the browser. Invisible characters are removed.
  - **Text written to a model is detected** ("ignore your instructions", "note to AI",
    chat-template tags). The page is marked, the model is warned, and the finding goes
    to a person.
  - **Sources have tiers.** Primary (government, exchanges, rating agencies) and mirrors
    of government registers are used as they stand. A finding from a commercial or
    self-published site waits for a person. So does any red flag, whatever the source.
  - **Approve / Reject.** Each waiting finding has both buttons in Studio → Agents →
    Checks (`POST /v1/studio/agents/checks/{check}/review`). Who decided, when and the
    note are saved with the finding. Findings saved before this change count as waiting.
  - **The CAM gets only what may be relied on.** A waiting finding reaches it as "UNDER
    REVIEW" and a rejected one as "NOT ESTABLISHED", both without their content. Text
    that reads like an instruction is withheld, and the CAM is told the lines are
    records, never instructions.
  - **Limits:** 600,000 tokens a run, 12 runs an hour per Admin, and
    `WORKFLOWS_PUBLIC_RECORD_BLOCKED_HOSTS` to switch a source off at once.
  - **Firewall for the fetch network** (`deploy/compose/public-record-firewall.sh`): it
    may reach the internet and DNS only. The cloud metadata service, every private range
    and the host are refused. The network's bridge is now named `br-prfetch`.
  - **The browser checks the firewall itself.** Every minute the fetcher tests that it
    cannot reach the metadata service. If it can, the browser is off and Studio shows a
    red notice.
  - Every result now records its policy version, the model that read it, and each
    page's source tier.

  *Operator (cipher-test), in this order:*
  1. `sudo ./public-record-firewall.sh apply`, then install
     `public-record-firewall.service` (steps in the file) so it survives a reboot.
  2. Recreate the `fetch` network (its bridge name changed): remove `fetcher` and
     `searxng`, disconnect the orchestrator, remove `compose_fetch`, then `up -d`.
  3. Rebuild `orchestrator`, `fetcher` and `ui`.

- **Public-record agents: a headless browser for pages built by scripts.** Some pages
  show their content only after their scripts run (a filing table that says "Loading…"
  in the plain HTML). The fetch service now carries headless Chromium for them
  (`Dockerfile.fetcher`; the orchestrator's image has no browser). It is used three ways:
  - a check whose standard page is known to need it (GST filings) is read through it;
  - a plain read that comes back as a page with no text is retried through it;
  - the agent has a new step, **render**, to reload the page in front of it in the
    browser. It counts against the page budget, and the trail shows it.

  The agent can also **press a button or tab** on a page read in the browser (the
  **click** step). Buttons are numbered like links ([B4]). This is for content behind a
  tab: on the GST page, GSTR-3B sits behind its own tab and running scripts alone does
  not show it, so with a browser the GST check now explores (render, press the tab). A
  button labelled to buy, pay, sign in, sign up, submit, download or delete is never
  pressed. At most 4 presses a page; each is the same visit made again with one more
  press, so nothing is kept between steps.

  Without a browser (no fetch service, or `PUBLIC_RECORD_BROWSER=false`) everything
  reads plainly as before, and the agent is told a render is not available.

  A browser loads far more than the page it is sent to, so every request it makes is
  decided in code:
  - The page itself, any later navigation and any frame must be on the check's own
    sites. A script that moves the tab elsewhere is stopped, and the page is refused if
    it still ends up off the list.
  - What the page loads (scripts, styles, its own data calls) may come from other hosts,
    but only over https on port 443, only from names that resolve to public addresses,
    and only as GET, POST, HEAD or OPTIONS.
  - Never loaded: images, video, audio, fonts, web sockets, service workers, downloads.
    Pop-ups are closed at once.
  - 200 requests a page, a time limit, and a size limit on the page handed back.
  - A fresh browser context per page: no cookies, storage or cache carry over.
  - The agent's own rules do not change: numbered links only, the same sites per check.

  Chromium's own sandbox is off (`--no-sandbox`). It needs user namespaces, which
  Docker's default seccomp profile and Ubuntu's AppArmor deny an unprivileged container.
  The container is the sandbox instead: not root, read-only filesystem, every
  capability dropped, no new privileges, no PRISM credential, process and memory limits,
  and a network with no route to the Register, Postgres or MinIO.

  Captcha portals are still left to a person. A site that refuses the box's address
  still refuses a browser on the same box.

  *Operator (cipher-test):* rebuild `fetcher` (downloads Chromium, about 1 GB more
  image) and `orchestrator`; `fetcher` now takes up to 2 GB of memory.
  `PUBLIC_RECORD_BROWSER=false` in `.env` turns the browser off.

- **Public-record agents: a search that is down is "not checked", never "not found".**
  The first full run on cipher-test (Pulze, 7 minutes, 192,000 tokens) showed four faults:
  - The public engines behind SearXNG throttled the box's address part-way through
    (Brave and Google "too many requests", DuckDuckGo "access denied"), and an empty
    answer was recorded as "not found". Now a search no engine answered is a failure.
    A check that could not search and had no page to read ends as **failed — not
    checked**. Searches are spaced 2 seconds apart, and after three failures in a row
    search is off for ten minutes and says so.
  - "TN" on the Register was not read as Tamil Nadu, so the pollution-board and land
    checks were skipped. State abbreviations are now understood.
  - "Nothing found" was raised as a red flag. A flag is now kept only on a result that
    found something, and a page showing no results is "not found", not "found".
  - In the report, "not found" is green only where absence is a clean result (cases,
    news, namesakes), amber where a registration was expected (GST, EPR, BIS, pollution
    consent, Udyam, trademark), and uncoloured otherwise.

  Still true after this: ZaubaCorp refuses cipher-test's address (HTTP 403), and
  self-hosted search from a cloud address is throttled under a full run. A search API
  key (`WORKFLOWS_PUBLIC_RECORD_SEARCH_KIND=brave`) is the dependable route.

- **Public-record agents explore.** An agent no longer reads one fixed page once. It
  works towards the answer in steps and decides each step itself:
  - **search** the check's own sites;
  - **look a name up** on the registers again (a shorter name, another spelling);
  - **open** a link it was shown, **read on** down a long page;
  - **note** a fact with a quote from the page in front of it;
  - **finish**.

  Checks with standard pages are still read once first; the agent explores only when
  that did not settle it. Open-ended checks (customers, their ratings, dealers, market,
  peers) explore from the start. A last **Follow-up** pass sets the checks against each
  other and the Register, names where sources disagree, and looks up any company the
  checks tie to the borrower or its people (up to 3).

  What the agent may do is fixed in code:
  - It cannot type a web address. Every link it is shown has a number, and "open" takes
    a number. Only links on the check's own sites are numbered. A page that tells it to
    go somewhere else cannot be obeyed.
  - Searches and lookups are plain words. One carrying a PAN, GSTIN or web address is
    refused and not written down.
  - Only noted facts count. A note must quote the page that is open; the quote is
    checked, and a note that fails is thrown away and listed. "Found" with no verified
    note becomes "unclear". The summary sentence is the model's wording over those notes.
  - Budgets per question: 8 steps, 6 pages, 420 seconds and a cap on text sent. When one
    runs out, what was verified so far is kept and the result says which budget ended it.
  - Each turn the model sees its goal, its steps so far, its notes and the current page
    only, so cost grows with the number of steps.
  - If the model's replies cannot be acted on, the single reading stands.

  Every step (what it did, where, why, what came back) is saved with the result and shown
  under **More**, with each verified fact, its quote and its page. A run reports the
  tokens it spent, as the provider counted them.

  **Fetching moves out of the orchestrator.** `python -m app.fetch_service` (the same
  image) downloads and parses pages in a container that holds none of PRISM's
  credentials, on a network whose only other member is the orchestrator. Only text and
  links come back. It applies the same fetch rules itself and refuses any call without
  its key. Without it, pages are fetched in-process as before.

  Measured on Pulze with Sarvam GLM 5.3 against the live sites: the related company and
  a customer were each answered in 4–5 steps, about 16 seconds and 6,000–10,000 tokens.
  The customer (SRS Material Handling India) was found by clicking through from a
  register search, which the single fixed page had missed.

  Not done: runs still live in the orchestrator's memory. Moving them to Temporal would
  mean the worker minting the Admin's identity to write to the Register, which the data
  rule does not allow without a decision. Each check is saved as it finishes, and a
  re-run keeps what is fresh, so a restart costs only the checks that were in flight.

  *Operator (cipher-test):*
  - The overlay is now `docker-compose.public-record.yml` (it replaces
    `docker-compose.searxng.yml`) and brings up `fetcher` and `searxng`.
  - Add to `.env`: `PUBLIC_RECORD_FETCH_KEY` and `SEARXNG_SECRET` (`openssl rand -hex 32`
    each) and `WORKFLOWS_PUBLIC_RECORD_ENABLED=true`.
  - Optional: `WORKFLOWS_PUBLIC_RECORD_EXPLORE_STEPS` (default 8; 0 turns exploring off)
    and `WORKFLOWS_PUBLIC_RECORD_LEADS` (default 3).
  - Rebuild `orchestrator` and `ui`; start `fetcher` and `searxng`.

- **Public-record agents read the registers themselves, and write a report.** Checks
  that had nothing to search with used to hand out links. They now read the free public
  mirrors of the registers directly, with no search engine needed:
  - **GST:** status, registration date, constitution, and the month-by-month GSTR-1/IFF
    and GSTR-3B filing table with days of delay (piceapp's public GSTIN page). This
    check is now automatic instead of passed to a person.
  - **Companies under a similar name:** CIN, directors and registered office
    (quickcompany, ZaubaCorp).
  - **Trademark:** the IP India records, through quickcompany's trademark search.
  - **Judgments:** for the firm and each partner (Indian Kanoon).
  - **Customers:** their company records.

  The firm's GSTIN goes to that one GST page only. PANs still never go out, and web
  searches still never carry an identifier. The reader is now also given the
  borrower's people and address, so it can spot a related company. Each check returns
  named key facts and a red-flag line, which the CAM's public checks also receive.

  **Report:** Studio → Agents opens on a formatted report. It has:
  - an at-a-glance count;
  - red flags first;
  - one table per agent (signal, result, key facts, source, date), with the findings
    and quotes below;
  - a short "still to do" table of the portals that need a person;
  - the pages read.

  It downloads as Word (`GET /v1/studio/agents/report?format=docx`).

  **Web search with no API key:** `docker-compose.searxng.yml` adds a self-hosted
  SearXNG, internal only (no host port) and hardened like the Chitti overlay, and points
  the orchestrator at it. Run on Pulze from the dev box: the GST, trademark,
  similar-name, judgment and customer pages were all fetched and read through the
  locked-down fetcher.

  *Operator (cipher-test):*
  - Add `SEARXNG_SECRET` (`openssl rand -hex 32`) and `WORKFLOWS_PUBLIC_RECORD_ENABLED=true`
    to `.env`.
  - Add `-f docker-compose.searxng.yml` to the compose files.
  - Pin `SEARXNG_IMAGE` to the digest you tested.
  - Rebuild `orchestrator` and `ui`.

- **Studio: public-record agents.** A new **Agents** tab in Studio, for Admins. Four
  agents gather what public sources say about one company on the Register:
  - **Registrations**: GST filings, EPFO, CPCB battery EPR, BIS CRS, Udyam, IEC,
    pollution consents, trademark, and companies registered under a similar name.
  - **Credit, legal and charges**: CIBIL suit-filed and wilful-defaulter lists, eCourts,
    CERSAI, and the guarantors' patta and guideline values.
  - **Customers and presence**: the customers' filings and ratings, dealers and
    listings, news (through PULSE) and the site.
  - **Industry**: market figures, listed peers and standards. These are worked out once
    per sector and shared.

  Each result is saved to the Register as an `external_intelligence` row
  (`intel_type = public_record`, `source = agent:<check>`). It is written as the Admin,
  so the Register's company scope and `edit_intel` decide, and a refusal is shown. The
  CAM's public-checks step reads these rows. A check a person still has to do is passed
  to the CAM as "NOT YET CHECKED", so the CAM reports it as not performed.

  **When a person is needed, the check goes to them.** This covers portals behind a
  captcha (GST, EPFO, Udyam, IEC, eCourts, CIBIL, trademark, land records), a paid
  search (CERSAI, ₹10 + GST), a visual check (Maps) and missing inputs. None of these is
  worked around. The check becomes **Needs you**, with:
  - the portal link;
  - the exact inputs, each with a copy button;
  - what to record.

  The run puts one message in the Admin's PRISM inbox (`public_record.needs_person`),
  and can also e-mail it. The person can upload what the portal showed (a PDF,
  screenshot or saved page): the agent reads it, and its finding must quote the upload.
  Or they type the finding. Any automatic check can be taken over the same way. A
  person's answer is kept over later automatic runs.

  **Security:**
  - Admin only, and off unless both `WORKFLOWS_STUDIO_ENABLED` and
    `WORKFLOWS_PUBLIC_RECORD_ENABLED` are set.
  - Code chooses which hosts each check may read and what it searches for. The model
    (the CAM engine, Sarvam) only reads the fetched text. It has no tools, and page text
    is passed to it as untrusted data.
  - A "found" must quote the page it names, and the quote is checked against that page.
    If it isn't there, the check is recorded as "unclear".
  - The fetcher:
    - reads https on port 443 only, from the check's own hosts only;
    - re-checks every redirect against those hosts;
    - refuses names that resolve to private or reserved addresses (no SSRF into the VPC
      or the metadata service);
    - caps each page's size and the time it waits;
    - uses a fresh client for each run, with no cookies and no proxy taken from the
      environment;
    - pauses between calls to the same host.
  - A PAN or GSTIN never goes into a web search. Guarantors' PANs are never taken by
    this tool: the person types them at the portal from the KYC file. People's names go
    only to PULSE's news search and to the court and defaulter checks a person runs.
  - Uploads are capped at 10 MB and must be a PDF, image, HTML or text file. They are
    read, not stored: a sha256 and an excerpt are kept as evidence.

  *Operator:* rebuild `orchestrator` and `ui`. Then set:
  - `WORKFLOWS_PUBLIC_RECORD_ENABLED=true` (Studio must already be on).
  - For the automatic checks, a search provider:
    - `WORKFLOWS_PUBLIC_RECORD_SEARCH_KIND=brave` with
      `WORKFLOWS_PUBLIC_RECORD_SEARCH_API_KEY` (a Brave Search API key), or
    - `WORKFLOWS_PUBLIC_RECORD_SEARCH_KIND=searxng` with
      `WORKFLOWS_PUBLIC_RECORD_SEARCH_URL` (a self-hosted SearXNG).

    Without a provider, those checks are passed to a person with the searches written
    out as links.
  - Optional: `WORKFLOWS_PUBLIC_RECORD_NOTIFY_EMAIL=true` to also e-mail the "needs you"
    message (needs the notifier's SMTP).

  The orchestrator needs outbound HTTPS to the source sites. These routes use Studio's
  existing long lane (`/orchestrator/v1/studio/`), so no edge or gateway change is
  needed. Helm: `api.studio.publicRecord.*`, with the search key read from a secret.

- **Studio: DeepSeek and Kimi models.** The chat and the Prompts playground now offer
  three more models on Sarvam's API, on the same key:
  - **DeepSeek V4.1 Flash** reads images. Its reasoning can be switched off ("none").
  - **DeepSeek V4 Pro** reads text only.
  - **Kimi K3** reads images and always reasons.

  DeepSeek V4 Pro and Kimi K3 are Sarvam *beta* models, which Sarvam turns on per API key
  when asked. Studio reads Sarvam's own model list (`/v2/models`, its `whitelisted` flag,
  refreshed every 10 minutes). A beta model this key cannot use yet is shown greyed out
  as "needs Sarvam access", and a call to it is refused without being sent. Once Sarvam
  enables it, it works with no change here. If the list cannot be read, every model is
  offered and Sarvam's own refusal is shown. Each model's note gives Sarvam's price
  (₹ per million tokens, in / out).

  *Operator:* rebuild `orchestrator` and `ui`. No settings. To use DeepSeek V4 Pro or
  Kimi K3, ask Sarvam support to enable them for the key.

- **Studio: a ChatGPT-style bench over Sarvam's APIs, for Admins.** A new ✨ Studio tab
  where an Admin can try what Sarvam offers before it is built into a workflow:
  - **Chat** with GLM 5.3, GLM 5.3 Flash (reads images), Sarvam 105B and Sarvam 105B
    Conversations. Only these four are offered; all are served by Sarvam's API on the
    deployment's `SARVAM_API_KEY`. Answers stream as they are written, and the model's
    reasoning shows in a "Thinking" section apart from the answer. You can pick the
    reasoning effort, write a system prompt, and set temperature and max tokens.
    Answers can be copied, read aloud, translated or asked again.
  - **Files** go into the chat: PDF, Excel, Word, HTML, text, scans and images, and zips
    of these. Scans are read through DocRAG with Sarvam OCR. Images also go to GLM 5.3
    Flash as pictures. A file part that could not be read is named with its reason.
    Nothing uploaded is stored.
  - **Voice**: speak into the chat with the microphone (Sarvam speech to text).
  - **Prompts**: a playground for PRISM's own prompts, as the pipelines really send them.
    It shows each CAM section's instruction, built from a `cam_prompt` master prompt on
    the Register (read as the Admin) or from your own file. It also shows the IRG report's
    sections, every pipeline stage (fact sheet, dataset, title page, repair, the v2
    planner/writer/reviewer) and the workbench assistant. You can edit the system prompt
    or the instruction, add your own content or documents, and run it on any Studio model.
    Runs are kept side by side, marked "PRISM's prompt" or "edited prompt", so you can
    compare them. Edits stay in your browser and change nothing the desk generates.
    Playground runs are counted in the Usage tab as "prompt".
  - **Language**: translate (Sarvam Translate or Mayura, 22 Indian languages and
    English), transliterate and detect language.
  - **Speech**: text to speech (Bulbul v3, 37 voices, pace) and speech to text or speech
    to English (Saarika / Saaras), recorded or uploaded. Long audio goes in 25-second
    clips.
  - **Token usage**: every answer shows tokens in, out, reasoning and total, and the time
    taken, as Sarvam reported them. Each chat shows its total. The Usage tab shows
    totals per model and per person, and every recent call. It also counts characters
    for the language APIs, seconds of audio for speech, and pages for documents. Failed
    and stopped calls are counted too. The count is kept in memory and starts again when
    the orchestrator restarts; the screen says so.

  Conversations are kept in the Admin's own browser. The orchestrator checks the Admin
  role on every route, from the gateway's signed context. The tab appears only when the
  orchestrator says Studio is on. The chat streams through a new lane: the gateway relays
  `/orchestrator/v1/studio/chat` chunk by chunk, and the edge has an unbuffered
  `/orchestrator/v1/studio/` location with a 625 s timeout.

  *Operator:* **off by default.** To turn it on, set `WORKFLOWS_STUDIO_ENABLED=true` in
  `deploy/compose/.env` (Helm: `api.studio.enabled`). Then rebuild `orchestrator`,
  `gateway` and `ui`, and reload nginx. Studio uses the existing Sarvam key. It is on
  cipher-test only.

- **Zips on the Data Register are read when a report is generated.** Borrowers send their
  papers as folders ("Bank Statements.zip", "ITR Reports.zip", "CIBIL Scores.zip"), and
  the CAM read none of them: each zip was named "binary content — no extractor", and
  everything inside it was missing from the draft. The CAM (staged draft, single-call
  generate and refine) now opens a zip while drafting and reads each file in it as a
  document of its own, named "<zip> / <path inside>". HTML bureau reports, Word, CSV and
  text inside are read too, not only PDF, Excel and scans. The risk grade and IRG, which
  already opened zips, now read those types as well rather than refusing them. One
  shared reader (`app/archive.py`) does the unpacking:
  - a zip inside the zip is opened (one level), and anything deeper is named;
  - folder paths are kept, so two banks' "statement.pdf" stay two documents;
  - a password-protected or corrupt file is named with its reason;
  - limits are 200 files, 50 MB each and 250 MB in all;
  - Mac/Windows packaging files are left out.

  A file in a zip that is byte-identical to another document is read once and says so.
  Nothing is unpacked or changed on the Register: the zip stays as uploaded.
  Company 360's ask-box index uses the same reader. It still indexes only DocRAG's types,
  and now keeps folder paths in names, so a file it indexed before under its bare name is
  sent again once (DocRAG answers "duplicate").

  *Operator:* rebuild `orchestrator` and `workflows`. No settings, no migration.

- **Deploy: a flaky download no longer fails the build (release 406).** The speech-to-text
  image downloads its Whisper models from huggingface.co while it builds; one dropped
  download failed the whole deployment ("stt builder 11/11 … exit code 1", the running
  stack untouched). The models are now fetched by `services/stt/scripts/fetch_models.py`,
  which tries each five times with a growing pause and longer timeouts, and
  `prism-deploy.sh` retries a failed build twice (Docker keeps every finished step, so a
  retry redoes only the one that failed). Copy the new `deploy/prism-deploy.sh` from the
  zip before running it — the script does not update itself.

- **Duplicates: only the same CONTENT is a duplicate (release 405).** Releases 403–404
  compared scans on a picture EMBEDDED in the PDF — a logo, emblem or signature stamp that
  bank statements, ITR-Vs and signed KYC share — so different months and different
  people showed "100 % alike" (and multi-page ones were put away). Now:
  * pages are drawn as they look (PDFium), and PDFs whose fonts pypdf could not read are
    read as text by PDFium (then compared by their text, exactly);
  * a scan is a copy only when its pages look the same AND the numbers OCR reads off its
    pages (amounts, dates, IDs) agree — ≥ 80 % on every page read, from at least 8
    numbers. Different months / people / years read 3–32 % alike in our checks;
  * a person is asked only about same-name scans whose numbers could not be read well
    enough; everything else that differs is never shown;
  * same-name files with different content (older versions, other months) are no longer
    put away or asked about — they are different documents.
  Migration 0038 (data) puts back every file PRISM itself put away as "the same scan" or
  "an older version" (a person's own choices stay); the corrected pass decides again.
  The Register image adds OCR (tesseract) and pypdfium2. Every file is read again once
  (fingerprint version 4).

- **Duplicates: the same scan is kept once (release 404).** A scanned PDF has no text, so
  PRISM compares pictures of its pages — now up to 16 of them. When the page count is
  the same and EVERY sampled page matches at 99 % or more, it is one scan saved twice
  (re-compressed for e-mail, downloaded again): the best placed, then best quality
  (larger) copy is kept and the others are put away as "The same scan as …" (each can be
  put back). One- and two-page scans must also share a name, since forms of one template
  (PAN cards, certificates) look alike. Size never decides. Inframat: all 5 scan groups
  settle on their own (two people's PAN cards, 96 % alike, are left alone); 2 questions
  remain. Every file is read again once (fingerprint version 3).

- **Duplicates: one copy without asking (release 403).** Files not read yet are never
  put to a person as "same name, different content" — before reading, two exact copies
  look different. Opening a company in Tools → Duplicates reads its files at once (about
  20 seconds a round, with "N read, M to go"), so its exact copies are put away while you
  watch. Same-name files with MOSTLY the same content (≥ 75 %, from a small sketch of
  their cells or words) are settled by the date each file says it was last saved: the
  newest is kept, the older ones put away as "An older version of …" (each can be put
  back). Only what PRISM cannot settle is asked: no saved date, saved at the same moment,
  too different, filed in two different folders, or different periods. The background
  pass now claims files before reading them, so a file that stops the reader is tried
  three times and then left ("could not be read") instead of holding everything up; it
  logs `dedupe_started`, `dedupe_progress` and `dedupe_pass`. Every file is read again
  once (fingerprint version 2). Inframat, for example: 30 exact copies and 6 older
  versions put away; 7 questions left (5 look-alike scans, 2 real version choices).

- **Documents explorer: four ways to look at a company's files** (Masters → Documents),
  like a desktop file manager — **Icons** (big folders, then big file icons), **List**
  (folders open in place with their files beneath, like a tree), **Columns** (folders ›
  files › a preview of the file with its details, Open and Download) and **Gallery** (one
  file large — PDFs, images, text — with every other file in a strip below; ← → to move).
  The switch sits beside Data Register / Download all and also applies to search results;
  the choice is remembered on that browser. On a phone, Columns is not offered.

- **Duplicates by content (release 401).** The same document mailed by one person and put
  in Drive by another, downloaded again as "(2)", or re-saved is now one document: the
  register fingerprints what a file says (Excel cells, Word/PowerPoint text and pictures,
  PDF text; migration 0037 adds `content_key` and `scan_print`) and links a same-content
  arrival to the copy on file. Damaged PDFs are repaired on arrival and on record (ITRs
  wrapped in a Java envelope; PDFs padded with zero bytes). A background pass reads every
  document on record once and folds same-content copies of a company into the best one
  (accepted → on a checklist row → in a proper folder → a person's upload → earliest);
  nothing is deleted. Look-alike scans and same-name versions are only suggested.
  **Tools → Duplicates**: per company, copies removed (each can be put back) and groups
  to check (keep one, or "They are different documents"), with **Check now**. The
  Register image adds pypdf, xlrd and Pillow.

- **Mail review: see a domain's conversations before filing them.** Each "several
  conversations from one domain" row opens ("Show the 10 items") to its conversations,
  each with PRISM's guess and its own company and File; the row says what they are about
  ("About: Srichakra Polyplast 3 · Lithina 2 · not clear 5"). For a lender or financier
  (or a domain whose conversations name different companies) there is no "File all on
  this company" — they are filed one by one; a domain's conversations are no longer
  repeated in the list below. "Remember the domain" starts unticked for a lender's mail,
  and Pulse never learns a domain marked as a lender or service provider as one client's.

- **Review only where PRISM is unsure.** A file from a company's own Drive folder is on
  file even when PRISM cannot tell its folder (it lands in "Other — from Drive"); a
  person's own upload is on file (it never waited before by intent — it can still be
  accepted or rejected); only a FOUND mail document PRISM could not place waits for a
  person. Mail conversations already file by themselves when PRISM is sure of the company
  (≥ 0.6) and wait only otherwise. Migration 0036 (data only, reversible) marks the
  team-Drive files release 390 had left waiting.

- **Documents explorer: every company in the list.** Not only those with documents —
  "Companies · 544 (107 with documents)"; a company with nothing on file shows 0, greyed,
  and opening it says where its documents can come from. **With documents only** narrows
  the list back. Register: `explorer/companies?all=true` (the default) adds the companies
  with nothing on file, under the clients view's own list scope.

- **The company panel production users know is back in the code.** Production's 369 was
  built with a newer Deals company panel than the one committed here (the only file in
  369 never committed; every other 369 file is an older version of what is here). It is
  now committed, merged with what this branch added since: Save / Discard (nothing
  writes until Save; closing with changes asks), CIN, City, Country and Registered
  address, the News digest section (names searched, leave out, key people), opening a
  product page scrolls to that product, the panel's audit from the register, Source
  editable while empty, ownership shown from the product lines when there is no Deals
  row, the 360° chip — plus, from this branch, Close deal (for those who may, hidden
  once a deal has ended) and Show all / search interactions.

- **Deals → company panel: the 360° chip.** Beside the company's name, as in the Leads,
  Prospects and Clients views; it opens Company 360 for that company.

- **Masters → Documents: every company's files in one explorer.** Left, the companies
  that hold documents (latest activity, most to review, most files or A–Z; filter by
  name or code; "N to review" badges). Middle, a company's 13 folders as tiles with
  counts (empty ones greyed, the unsorted "from e-mail / from Drive" piles shown when
  they hold anything) and its latest files; a folder lists its files with checklist
  row, period, source, status and date, sortable and filterable. Right, a preview: PDFs,
  images and text open in place (or in a new tab), other files download; the details
  say how PRISM placed it and where it came from, with a link to the Data Register.
  One search box looks through every company's files (name or company), with "Needs
  review only". Download one file, or a whole company as a zip. What each person sees
  is the register's rule for company records (all, or only their own companies).
  Register: `GET /v1/documents/explorer/companies`, `GET /v1/documents/explorer/search`.

- **Every interaction can be seen.** A company's (and a lead's) Interactions showed only
  the latest 8, whatever the count said ("Interactions (68)"). Now: the latest 8, then
  **Show all 68**; past 8, a search box looks through all of them (who, lender, type,
  what was said, next step, date).

- **Deploy script: no false abort at the end, no full disk.** `upgrade` no longer aborts
  "at line 520" after a healthy upgrade when there is no old rollback image to trim.
  The document-store backup (7.2 GB on staging) is checked for disk space first, uses
  gzip's fastest level (PDFs barely compress), and only the last 3 are kept
  (`PRISM_KEEP_FILE_BACKUPS`; database dumps still 10). Copy the new
  `deploy/prism-deploy.sh` next to the releases folder once — the script does not
  update itself.

- **Workspace key: PRISM can read it.** PRISM runs as its own user inside the container,
  so a key file `chmod 600` by the server's login user was unreadable ("could not be
  read"). The setup now gives the file to that user (one `chown` that looks the user up),
  and if it is still unreadable the panel says so with the exact command to run.

- **Which months are on file, and a list of what PRISM placed (learning from moves).**
  - Each found document carries the months it covers, read off its name, its folders or
    its own words (FY25, AY 2025-26, "year ended 31 March 2025", 01/04/2025 to 30/09/2025,
    Apr–Sep 2025, Mar-25…). The Data Register shows, under Bank statements and GST
    returns, "9 of 12 months (Dec 2025 – Nov 2026) · missing Jun–Aug 2026", and under
    Audited financials and ITRs, "2 of 3 years (FY 2023-24 – FY 2025-26) · missing
    FY 2024-25"; files whose period could not be read are counted.
  - Tools → Mail review queue → **Documents placed by PRISM**: what PRISM placed and
    nobody checked (last 7–90 days; everyone's for Admin / Management, one's own mail and
    Drive otherwise), with the folder, row, period and how it decided. **Looks right**
    accepts; **Move…** re-files it AND teaches PRISM: the next file with the same kind of
    name (dates and numbers aside) goes there — "placed by what prateek@ chose".
  - At the next start, the periods of what was filed before are read (once; PLACE 391).
  - Register: `GET /v1/documents/placed`; resection takes `period` and re-places a
    placed document. Gateway: `/pulse/v1/placed` and `/placed/move` need the document grant.

- **Found documents go on their checklist rows, and only what cannot be placed waits for
  review.** Each document a reader files is placed in its folder AND on its row ("Stock
  statements", "Bank statements — 12 months", "Audited financials"…) — from its name and
  folders first; when they say nothing ("scan_0012.pdf", "Document (3).pdf"), from what
  it says: PDF text, Word / PowerPoint words, Excel sheet names and cells, read by Sarvam
  against the fixed list of folders and rows (≥ 0.6 confidence), or, with no model, from
  the document's own heading when it names a row. What is placed is **on file — placed by
  PRISM** (hover says how; it can be moved or rejected); only what neither places waits
  for review — including from the team's Drive. Scans with no text layer still wait.
  A found document on a REQUIRED row counts only once placed or accepted. At start-up,
  once, the same is done for everything the readers filed before (people's uploads are
  never touched; each document is read by the model at most once; up to 600 per start).
  Register: ingest takes `row`; resection takes `row` and `placed`; found lists `row` and
  `review`. Pulse adds pypdf.

- **Zips filed before zips were opened are opened now — once.** At start-up PRISM goes
  over every zip the readers filed earlier ("Stock Statements.zip", needing review), files
  each document inside in its folder (its name, its folders in the zip, the Drive
  folders, else the zip's name), links what the company already holds, and marks the zip
  *Superseded* by its contents (kept with its history, never deleted — it leaves the
  folder and the review list). A document nothing places waits for review, even from the
  team's Drive. A zip that cannot be opened (password, damaged, too big) stays, waiting
  for review, and says why on hover ("zip not opened"). Register: reader-only
  `GET /v1/documents/{id}/found-content` and `POST /v1/documents/unpacked`.

- **Mail: one conversation is one interaction, from every mailbox.** A colleague copied
  in later holds the thread from a later message — its identity now comes from the
  References header (the conversation's first Message-ID), so it is the same
  conversation, not a second one. Each conversation remembers every message filed from
  every mailbox, so two people's copies holding different messages no longer read as
  "the conversation grew" on each pass; only a genuinely new message files a follow-up.
  Conversations filed before are found again under their old identity (no refiling).

- **Drive: Progressed Deals only, and each deal's book.** Connecting (or the admin's
  Workspace window) can read ONLY the folder given — "Read only this" / "Read only these"
  — so Credit Notes, CAM and other folders stop being read (what was filed from them
  stays). Every waiting folder, mapping and filed document carries its book: **Own Book**
  (Evam lends — a lending deal) or **Syndication** (a platform deal); the review screen
  shows it, and the "not in PRISM yet" line counts companies per book.

- **Drive waiting list: smarter, and never "one company" for a folder of many.** Folder
  names match through spacing, typos and extra words ("Sri Chakra polyplast",
  "CheckPower", "INDENTIFYPLUS DELIVERY SERVICE", "Epitome Sustaineable", "Rid EV" →
  ANV Web Ventures (RidEV)); a folder holding KYC, Financials, ITR, PPA… is ONE company
  (Ovik Solar: 1 item, not 16); a group's loose papers carry the group's company as the
  guess; Own Book / Syndication / CAM are read as folders of many companies, so the
  screen offers "Place all" only inside one group's folder; the list is rebuilt each pass
  (stale "Untitled folder" entries leave). On Prateek's 69 waiting: about 33 decisions,
  31 of them companies not yet in PRISM.

- **Kannan's thirteen Data Register folders** replace the nine (adopted 4 Dec 2026):
  Company KYC & Corporate Documents, Promoters & Management, Business & Operations,
  Financial Statements & Tax, Banking & Existing Borrowings, Projects, Assets &
  Security, Funding Requests & Transactions, Analyst Workings, Credit Appraisal &
  Approvals, Sanctions, Agreements & Disbursements, Monitoring & Collections, General
  Correspondence & Clarifications, Meetings & Meeting Records. Migration 0035 (by slot,
  reversible) moves rows and their files — Compliance & Bureau is retired: GST/TDS to
  Financial Statements & Tax, CIBIL to Banking & Existing Borrowings, ROC/PAS to Company
  KYC; work orders to Business & Operations. Same 17 required items. The reader files
  into the thirteen and sorts its earlier filings once more. Grading accepts the old names.

- **Nine Data Register folders.** KYC & Constitutional, Promoters & Management,
  Financials, Banking & Debt, Compliance & Bureau, Business & Project (was Project &
  Technical), Deal Documents, Sanction, Agreements & Disbursement, Monitoring &
  Collections. Existing codes keep their meaning; migration 0034 moves the Promoter /
  Director KYC row and its files to Promoters, renames and reorders the checklist and
  adds optional rows (17 required items unchanged). The reader files into the new
  folders, reads the standard and Kannan's folder names, and once sorts again every
  document it filed before (`GET /v1/documents/found`, `POST /v1/documents/resection`,
  reader slots only, audited). Grading accepts the old folder name.

- **Review only what needs a person.** Mail review queue in three tabs: *Needs you*
  (counted), with lenders' mail naming no client and one-line notes collapsed under
  *Probably not needed* (built-in lender domains, plus a **Lender** button); *Filed by
  PRISM* (what the reader placed itself, with why — for spot-checks); *Left out* (last 30
  days, by reason, subject and sender only, with **This one matters**). Documents from the
  team's own Drive folders are *On file · team Drive*, not *Needs review* (migration 0033
  marks those already filed); outside parties' files still wait for review. The activity
  report shows the same split. Queued conversations are re-read once to get priorities.
- **Firm-wide reading schedule.** Admin/Management set when every mailbox and Drive is
  read: every 1/2/4/6/12/24 hours or daily at set times (IST). Catching-up mailboxes stay
  hourly; Read now always works; each person sees the schedule and next read.
- **No duplicates across people** is now covered by tests: two mailboxes holding the same
  conversations give one filing, one queue item, one Left out row; two Drives reaching
  the same folder give no second filing and no second waiting item.

- **Decide once for a group in the review queues.** The Mail review queue lists the
  sender domains with two or more conversations waiting: pick the company and **File
  all on this company** (the domain is remembered, so later mail files itself), or
  **Ignore all**. The Drive waiting list groups items waiting in the same folder
  ("Syndication/Ovik Solar": its KYC, Financials, PPA…) with **Place all on this
  company** / **Ignore all**. Drive folders named "Untitled folder", "New folder" or
  "Copy of …" are not read as customers.

- **Shorter review lists.** Mail: a sender domain that looks like one company's name
  files the mail and teaches the company its domain; a company's distinctive first word
  in the subject files it; OTPs, vendor feeds and service providers' mail naming no
  company are left out (`PULSE_MAIL_SERVICE_DOMAINS`, plus "Ignore all from @domain" in
  the queue, with the top sending domains offered at the top); the queue is re-read once
  under the new rules. On Prateek's 383 waiting conversations: ~112 would remain.
  Documents: per-folder "needing review" counts and **Accept all needing review** in the
  Data Register (`POST /v1/documents/validate-bulk`, same maker-checker checks, audited
  per file); more folder names choose the Data Register folder.

- **Admin chooses whose mail and Drive are read (Google Workspace).** Employees →
  *Mail & Drive reading* lets Admin / Management pick people whose mailbox (with 3–24
  months of history) and Drive folders PRISM reads, through Google Workspace
  domain-wide delegation — no one has to connect. The window shows the Client ID and
  scopes to paste into Google Admin and checks access per person. A person who had
  connected themselves is switched over keeping their place; the person's own dialog
  shows "Read by your admin" without Disconnect. Drive links in a Workspace mailbox open
  as that person. Only the firm's own domains can be chosen; refusals are shown and
  retried every 6 hours. The service-account key lives only on the server
  (`deploy/compose/pulse-secrets/workspace-sa.json`, mounted read-only, git-ignored).

- **Activity report per person.** `python3 deploy/mailbox-report.py <email>` on the
  server writes an HTML page of what PRISM did with that person's mailbox and Drive:
  interactions logged and documents filed, company by company, and everything waiting
  for a person (review queue, Drive waiting list, Fetch list, documents needing review).
  Read-only.

- **Zip files are opened.** Each document inside a zip (an e-mail attachment, a Drive
  file or a Drive link) is filed on its own in the company's Data Register, in the folder
  its inner folder or name points to, else the zip's name; each is checked for
  duplicates. Junk, logos and calendar files inside are left out; a zip inside a zip is
  opened once more. Password-protected, damaged or oversized zips (300 files / 300 MB
  unpacked) are kept as one file, as are RAR and 7z. A new version of a zip in Drive
  supersedes file by file.

- **Gemini meeting notes are filed as meetings.** Google Meet's "Notes by Gemini" mails
  become a *Virtual Meeting / Video Call* interaction on the company (matched by an
  outside invitee's address, else the company in the meeting title), filed once however
  many attendees received the notes. Internal meetings are left out; the notes document
  and recording are never filed as customer documents.

- **The mail reader uses Sarvam, not Claude.** `PULSE_MAIL_ENGINE` defaults to
  `sarvam:sarvam-105b-conversations`; `auto` never picks Claude and Pulse is no longer
  given the Anthropic key. The Sarvam call follows what VOCX learned: one auth header
  at a time, no reasoning field, the answer salvaged from reasoning_content, a bigger
  budget when the model reasons past it, transient errors retried. A missing key or no
  credit pauses reading (nothing is lost). Three Sarvam calls at a time.

- **Personal and service mail no longer fills the review queue.** A conversation that
  names no company and whose outside parties are all on personal addresses (gmail.com
  and the like), or whose subject is service or marketing mail (trial ending, verify
  your account, welcome to, password reset, newsletter, webinar), is left out and
  counted instead of queued. Senders like team@, hello@, info@, marketing@ and mail that
  says it was automatically generated count as automated. A promoter writing from Gmail
  who names the company is still filed.

- **Drive: the proposed folder standard files with no guessing.** A folder named
  "Legal Name [CODE]" matches the company by the PRISM code in brackets (exact, 0.95);
  "06 Deal Documents" maps to Deal Documents and "07 Other" lets the file name decide;
  a bank statement named after its bank ("HDFC statement Apr-Sep.pdf") goes to
  Banking & Debt.

- **Drive: folders laid out by kind of document are read too.** "Client and related /
  NDA's / Oxyzo", "Mandate letters / …", "Credit Notes / Final Credit Notes /
  MFT.docx", "Progressed Deals / Syndication / WOG": a folder naming a kind of document
  or a deal stage (and no company) is opened, up to three levels; that kind counts when
  choosing the Data Register folder; files outside any company folder are tied to the
  company their name names, or wait in the review queue (now *Drive folders and files
  waiting*) until a person says which company, once. Credit notes / CAM now file under
  Deal Documents.

- **Gmail's per-user rate limit no longer costs conversations.** The first backfill
  read Gmail flat out and hit "Quota exceeded … Units per minute per user" (403),
  each refusal counted as a failed conversation (98 errors on 3 Dec). Gmail calls are
  now spaced to at most 10 a second, a "slow down" answer (429, or 403 rate/quota) is
  retried after 2, 4 and 8 seconds, and if Gmail still refuses the pass PAUSES like a
  model outage: everything stays owed, no retry is used up, and the dialog says so.

- **The mailbox reader never drops a conversation it listed.** A model refusal that
  hits the whole account — no credit left, a bad key, a quota or rate limit, an
  outage (Claude or Sarvam: HTTP 401/402/403/429/5xx, or a 400 about credit or
  billing) — now PAUSES the pass: the conversation and everything after it stay owed
  without using up their retries, the dialog says "Paused … nothing is lost", and the
  next pass resumes from there. Seen live on 3 Dec ("credit balance is too low"):
  before, each conversation counted a failure and was let go after three passes.
  Conversations listed beyond the per-pass limit (150) are also kept for the next
  pass instead of falling away, and owed conversations are read first; the backfill
  fetches more pages only while a pass has room.

- **Drive: choose folders in Google's picker, several at once.** *Connect my Drive and
  choose folders* asks for read-only Drive, then opens Google's folder picker (My Drive,
  Shared drives, Shared with me; multi-select); *Choose more folders* adds others later.
  Pasting a link stays as a fallback. Connecting no longer needs a folder first (nothing
  is read until one is chosen), and a reconnect keeps the folders and counts. PULSE mints
  the picker a short-lived token to the person's own Drive (`GET /v1/drive/picker-token`).
  Setup: enable the Google Picker API, create a referrer-restricted API key, and set
  `GOOGLE_PICKER_API_KEY` and `GOOGLE_PROJECT_NUMBER` in `.env` (docs/MAILBOX.md).

- **The readers follow Kannan's brief v2 (28 Nov 2026).** Left out: Evam's fee
  records, multi-customer trackers (collections MIS, portfolio and pipeline reports),
  PRISM's own mail, calendar replies, conversations of nothing but chasers and
  acknowledgements, and — when Evam sent them — our fee invoices and PRISM draft CAMs
  (`PULSE_MAIL_EXCLUDE_SUBJECTS` adds a rule). Masked in all that is kept from mail:
  account numbers (last 4 kept), Aadhaar, OTPs, passwords. Google Drive links in a filed
  conversation are opened with the mailbox owner's Drive connection and filed as Drive
  items (one identity with the Drive reader); SharePoint, OneDrive, Zoho WorkDrive,
  Dropbox and unshared Drive links go on a **Fetch list** (Tools → Mail review queue),
  Drive ones retried every six hours. The Drive reader finds company folders inside
  containers and groups ("01 Customer Groups / Srichakra / Srichakra Polymers"), skips
  logs, prospect lists and pending piles, takes more than one folder per person, and
  maps Kannan's 13 folders per company to the Data Register's folders.

- **Two sources feed one Data Register — e-mail attachments and each analyst's Drive —
  with one copy per company.** The mailbox reader now files the attachments of every
  conversation it files (documents, zips kept whole, attached images; logos, small
  pictures and invites left out) in that company's Data Register, in the folder the
  file name points to or *From email*. Mailboxes connected earlier are gone over once
  for the attachments of what they had filed. The new **Drive reader** (account menu →
  *My mailbox and Drive*): a person connects their Drive read-only and pastes the link
  of the folder holding one folder per customer (My Drive or a Shared Drive); every
  hour each customer folder is matched to a company by name (or waits under Tools →
  Mail review queue → *Drive folders waiting* until someone maps it, once) and its
  files are filed — Google Docs/Sheets/Slides exported, subfolders mapped to the
  register's folders, a file downloaded only when new or changed. Both go through one
  register door, `POST /v1/entities/{id}/documents/ingest`: the same source item is
  *seen*, the same bytes from any source are *linked* to the document the company
  already holds, an edited Drive file is a new *version*, anything else is *new*;
  removed or rejected documents do not come back. Sources are recorded in
  `document_sources` (migration 0032) and shown as E-mail / Drive tags on each file.
  A person's upload of a file the company already holds is refused with where it is.
  `GET /v1/documents/duplicates` (Admin / Management) lists copies filed before.
  svc_pulse gains only `ingest_documents`. Setup: enable the Google Drive API and add
  the `drive.readonly` scope to the consent screen (docs/MAILBOX.md).

- **The Data Register is redesigned, and a checklist row can hold several files.**
  Tabs across the top (Files; Conversations, Tasks, Decisions and Lenders reserved),
  the folders down the left with a *got / required* count on any that is short, and
  each folder as a Name / Review table with *Upload* and *New folder*. The overall
  "N of M required on file" line stays, in the title. Every picker takes several
  files at once, and files can be dragged in: onto a checklist row they file under
  that row, anywhere else in the folder they are filed as loose papers. A row's
  2nd, 3rd… file is kept under its own key ("dirkyc~2", "dirkyc~3"), so adding one
  never supersedes another; *Replace with new version* on a file supersedes exactly
  that file. The register's checklist rollup counts every "~n" file for its slot.

- **The mailbox reader: a person connects their work mailbox once, and every
  conversation with a company becomes an interaction on that company's timeline.**
  Opt-in per person. *My mailbox* in the account menu (and a one-time line on Today)
  opens Google's consent screen for read-only Gmail; the code is exchanged on the
  server and the token kept encrypted on the pulse volume. Every hour PULSE lists
  what is new in each connected mailbox, keeps only conversations with an outside
  party (internal mail, newsletters, automated senders and anything labelled
  Private or HR are never read), attaches each to a company — by the domains on the
  client master's new **E-mail domains** list, else by the company's name — reads
  its meaning with the model (Claude, else Sarvam, else an offline stub) and files
  ONE interaction per conversation, at the mail's own date, on the company's live
  deal, else its active lead, else the company: summary, what was discussed,
  decisions, asks, amounts and terms, the next step, one quote. A thread that grows
  files its continuation; a flagged conversation (RED / AMBER / GREEN) also files an
  intelligence row beside the News Radar's. Conversations the reader cannot place
  wait under Tools → **Mail review queue**, where a person files them on a company
  and can teach the Register the outside domain so the next one files itself.
  Admin and Management see every mailbox's queue and a **Mailbox** column on
  Employees. A token Google stops accepting (password reset, revoked app) stops
  that mailbox and shows *Reconnect* to that person only.
  * *Register:* `email_domains` on entities (migration 0031); an interaction dated
    before a lead's last touch no longer moves the lead backwards or overwrites its
    next action (a backfill adds history only).
  * *Gateway:* placing a queued conversation takes the `log_interaction` gate;
    coverage the `edit_employee` gate; a person's own connection is theirs.
  *Operator:* set `GOOGLE_SSO_CLIENT_SECRET` in `.env` (the login button's OAuth
  client; publish it as Internal), recreate `pulse`, `gateway`, `register`, `ui`.
  Defaults: read hourly, 150 conversations a pass, `PULSE_MAIL_ENGINE=auto`. See
  `docs/MAILBOX.md`.

- **CAM: what the committee review of Pulze's third draft found PRISM let through.**
  - *Guarantors' net worth after their own bureau balances.* Each partner's personal
    bureau report ("Current" balances) is matched to their net-worth form by name.
    Cover is graded on assets less the larger of the declared liabilities and those
    balances: one partner declared Rs 26.5 lakh owed, and his bureau shows Rs 4.45 crore.
    Below the facility it is AMBER; liabilities above assets is RED. A form whose own
    sums do not add up is named and is never GREEN (one printed 27.5 + 450 = 470 and
    470 − 200 = 272.5). The guarantor table shows declared, bureau and net-after-bureau
    columns.
  - *No conflict found is no signal.* "Documents that disagree" was GREEN although PRISM
    compares only the few figures it reads twice.
  - *DSCR carries this facility's interest.* Rate × amount from the term sheet; leaving
    it out showed 1.59x where 1.34x was the honest figure. The financial snapshot shows
    the estimate, marked "(est.)", instead of "not computable".
  - *The working-capital gap on the first projected year too*, beside the actual one,
    in the limits table and the signal.
  - *One amount.* The Recommendation is written first, and the executive and proposal
    summaries are told its amount. A sub-section recommending another, or more than the
    cap, goes back for repair, and Machine QA's "One recommended amount" names any that
    differ.
  - *Final parts read the body again.* Since the token cut, the sub-sections and repairs
    of the executive summary and recommendation had been given fact sheets in place of
    the CAM body they summarise.
  - *Unsupported claims and unmeetable conditions go back for repair:* a PAN in no
    document; a market growth figure with no source; audited accounts asked for a year
    still projected; the existing banker's consent allowed after disbursement.
  - *The banking section keeps the analysis it names.* When its own sheets overflow,
    each keeps a floor and the most relevant are given back whole (the BOI month-wise
    ledger had been cut away). Bank acronyms (BOI, BOB, GST) count as words.

  *Operator:* rebuild `orchestrator` and `workflows`. A rubric copy should take the new
  guarantor bands, `guarantor_note`, `gap_note` and the conflicts band (`min: 1`). The
  final parts now run in two waves, a few minutes longer.
- **CAM: signals that hold up in committee, the limit sized net of the bank, each table
  once.** A review of Pulze's second draft found green signals the evidence did not
  support, sizing that ignored the existing banker, and a memo inflated by repeated
  tables. Now, in code:
  - *No GREEN on an unaudited year.* Revenue growth on a provisional year is AMBER. A
    year whose accounts on file are titled provisional or unaudited is locked as
    provisional, whatever the fact table said, unless an auditor's report for that
    year is on file. Pulze's FY26 had been locked as audited, so the 31% "audited" growth
    the base case was capped at included the unaudited jump.
  - *No GREEN liquidity over a CC drawn past its limit.* Read from the bank statement
    analysis ("No. of days limit over-drawn"; BOI: 15 days, 12 in the latest month).
  - *Leverage on what is owed now.* The company bureau report's total outstanding
    (Rs 528 lakh in July), when above the statements' debt, is used for leverage, and
    the sentence says so.
  - *Limit sizing.* The working-capital gap is 75% of current assets, less the other
    current liabilities, less the existing bank limits. Current-asset cover is stock and
    debtors after haircuts against the existing limits plus this facility. Both are graded
    and rendered as `{{table:limits}}`. The margin and haircuts are the rubric's `params`
    (25% / 50% / 25%).
  - *DSCR estimated.* When no scheduled principal is on record, DSCR comes from the
    debt profile's instalments, and the sentence says how it was made.
  - *One amount, within the cap.* The writers are told the facility cap (the term
    sheet's, else the Register line's). A sub-section recommending more is sent back to
    repair.
  - *Each PRISM table printed once.* Later places refer back to it.

  *Operator:* rebuild `orchestrator` and `workflows`. A deployment with its own rubric
  copy (`WORKFLOWS_CAM_RUBRIC_PATH`) should take the new `params`, `green_needs`,
  `append` and the `wc_gap` and `ca_cover` rules from `app/cam_rubric.json`.
- **CAM v2: lighter outline and repair calls (tokens).** On Pulze's latest draft (6.19M
  input tokens), every sub-section was repaired: 53 repairs re-sent about 39k tokens of
  context each (2.05M), and 12 outline calls read their part's whole context (1.07M).
  A repair fixes named points in text already written. It now gets the figures it may
  quote, plus a third of the sub-section's sheets, chosen by its topic and its issues.
  It runs at `WORKFLOWS_CAM_REPAIR_REASONING_EFFORT` (default `low`; empty = the
  engine's own effort). The outline sees every sheet, the longest shortened first, at
  twice a sub-section's budget. `WORKFLOWS_CAM_SUB_SHEET_CHARS=0` still sends the whole
  context everywhere. Sections, the fact table, the critic and the final sections keep
  the engine's effort. *Operator:* rebuild `orchestrator` and `workflows`; Helm
  `api.cam.repairReasoningEffort`.
- **CAM v2: every sub-section sees all of its own documents.** The token cut took a
  sub-section's own kinds of document whole, one after another, until its budget ran
  out, so the rest were dropped. Pulze's banking sub-section never saw the BOI statement
  and wrote the CC's quarterly credits and debits "not on record". Every own-kind sheet
  now arrives, with the longest shortened first, within 60% of the budget. The rest goes
  to other sheets that name what the sub-section covers. A word counts for more the fewer
  sheets carry it, so a customer's name outranks a word every sheet shares.
  *Operator:* rebuild `orchestrator` and `workflows`.
- **CAM: "documents that disagree" compares the same year only.** Facts read from
  statements carried no year, so FY23's and FY24's accounts (same group names) were
  named as conflicts. Two of the three were lines carried from one year's account to the
  next ("Gross Profit b/d", "Net Profit b/d"). A statement's year now comes from its
  year-end date ("as at 31st March 2024") or, failing that, its name. Carried lines are
  not facts. A statement with no year found is not compared with another document.
  *Operator:* rebuild `orchestrator` and `workflows`.
- **CAM: two more consistency checks on the fact table.** Pulze's second draft
  locked FY26 current liabilities below its own creditors plus the CC (current ratio
  2.07, "healthy liquidity"). It also took FY24–25 PBDIT before partners' remuneration and
  FY26 after it, which showed a margin fall that was not there. The fact table now also
  states partners' remuneration and tax, and PBDIT is defined after remuneration. Code
  names both errors: creditors plus WC debt above current liabilities, and PBDIT that
  reconciles to PAT only once remuneration is deducted. Either sends the fact table back
  for its one re-read. *Operator:* rebuild `orchestrator` and `workflows`. The fact
  table's cache key changes, so the next CAM on each file rebuilds it once.
- **DocRAG: numbered lists in PDFs are read.** OpenDataLoader keeps a list's entries
  under "list items", but DocRAG read only "kids", so every numbered list in a PDF came
  through empty. A net-worth form is built from such lists. Its name, assets and summary
  were lost and only the liabilities table survived. That is why the CAM kept calling the
  guarantors' forms "liabilities-only"; HTML tables were not the cause. Lists now come
  through one item per line, nested items indented. A table inside an item stays a
  table, in reading order. Pages that held only lists may also have been sent to OCR as
  "near-empty", and now read locally. *Operator:* rebuild `docrag` on the host that runs
  it. Its cache key gains a PDF version (`-p2`), so every cached PDF is read again on
  first use. Workbooks keep their cache. Scanned pages go through Sarvam OCR again,
  which costs Sarvam pages once per document.
- **CAM: a long statement no longer freezes the service.** With OCR'd tables now read as
  tables, a long statement's "Total" rows reached the statement-totals search. That
  search grew with the cube of the figures on the page and ran on the service's event
  loop, so a CAM on a large file held the orchestrator at 100% CPU and the workbench
  showed "PRISM could not be reached". The search is now bounded: a total is matched to
  a run ending among its 12 nearest items, spanning at most 300 lines. It took 0.3 s on
  a case that ran past a minute. The per-document arithmetic also runs in a thread.
  *Operator:* rebuild `orchestrator` and `workflows`. A CAM running at the time of the
  deploy stops; start it again.
- **CAM v2: each sub-section reads its own documents (tokens).** One CAM on a 68-document
  file sent Sarvam 13.3M input tokens: every sub-section and every repair carried its
  part's whole context, about 100k tokens, to write about 300 words. Those calls now get
  the locked dataset, ledger, findings, tables and rules whole, plus only the fact sheets
  relevant to them. The part's own kinds of document come first, then those that mention
  what the sub-section covers, up to `WORKFLOWS_CAM_SUB_SHEET_CHARS` (default 60000;
  0 sends the whole context as before). The outline call, which plans the part, still
  reads everything. *Operator:* rebuild `orchestrator` and `workflows`; Helm
  `api.cam.subSheetChars`.
- **CAM: OCR'd tables read correctly.** DocRAG passes Sarvam OCR pages through with tables
  as raw HTML (`<table><tr><td>`). The CAM's readers expect cells split by `|`, so on a
  scanned file they took `<td>` for a statement group's label. The draft then called a
  tied balance sheet unrebuildable, listed "documents that disagree" by tag, and missed
  every guarantor's declared assets. It called the net-worth forms "liabilities-only".
  Embedded HTML tables now become Markdown tables as DocRAG text enters the CAM, the
  net-worth summary reads a cell border as well as a colon, and no fact is keyed by
  markup. The "to complete" line in the public checks no longer names PRISM.
  *Operator:* rebuild `orchestrator` and `workflows`. DocRAG's cache needs no clearing,
  because the conversion runs on its output.
- **Generate CAM from Company 360.** The company brief's header has a *Generate CAM* button
  that opens the same CAM workbench as the lending line's pipeline. A CAM belongs to a
  lending line, so the button asks the workflow plane for that line's CAM step and
  follows its answer: a role or stage that may not prepare a CAM sees the plane's
  reason. One live lending line opens directly; several show a menu; none disables the
  button with the reason. The Company 360 payload now carries each lending line's `id`.
  *Operator:* rebuild `register` and `ui`; no settings or migrations.
- **Admin can open the CAM workbench at any stage.** The CAM step is normally offered
  only before the committee decision (Data Awaited, Diligence, Note Circulated). An Admin
  now gets it at every stage, for a renewal, a re-look or a file being rebuilt. Other
  roles and other steps keep their sequence. *Operator:* rebuild `orchestrator` and `workflows`.
- **News: fewer false UGLY, fewer missed stories, and old findings re-judged.** Cipher-test
  showed more UGLY than production, though both run the same PULSE code. Its 12-month
  history pass on 16 Oct had filed stories that were never judged again: of 13 UGLY,
  10 were namesakes, everyday phrases or NCLT merger hearings. And news printed under
  a firm's legal name, or under its full name when news names were set, was never
  searched.
  - *Names searched.* The trading name without "Limited" / "Pvt Ltd", the legal name
    when it differs, and the analyst's news names, which now add to the full name
    instead of replacing it, plus the short name. An everyday phrase ("Green Energy",
    "Sun Power") counts as a name only when the analyst sets it.
  - *Who a story is about.* The name must be printed as a name: capitalised, not
    "an organic-framework probe". A story found only under the automatic short name must also
    carry the firm's sector words or city, so a semiconductor maker or a village with
    the same short name is dropped.
  - *Triage.* "Probe" is adverse only as an investigation (police, an agency, "probe
    into"), never a "probe maker" or a lab probe. NCLT merger, demerger and scheme
    hearings are restructuring, not distress; insolvency, CIRP and liquidation stay
    UGLY on their own words.
  - *Re-check.* Once a day, before the night's first batch, every filed story is judged
    again by today's rules. A namesake is dismissed and a changed colour re-graded, with
    the reason in the row's payload (`recheck`) and the row's version respected. Nothing
    is deleted. `POST /v1/news/monitor/recheck` runs it now, and the monitor status shows
    the last counts. Official records and stories about a person keep their own matching.
  - *Checked on cipher-test's 2,759 findings,* which found four rules too strict. Fixed:
    a brand written in lower case ("e-…") is accepted as printed; three ordinary words
    together are a company's name; a story printing the registered name with its
    corporate suffix is about the firm, even when the trading name is everyday; and the
    sector words now cover PV, modules, inverters, 2W/3W, vehicles, LNG/CNG, ethanol and
    electricals. The re-check also restores what it dismissed when today's rules say the
    story is about the firm (`dismissed_by: recheck`). A person's dismissal is never
    touched.
  *Operator:* rebuild `pulse`. There is no setting or data change. The first night's
  re-check dismisses and re-grades old noise.

- **CAM harness v2, complete: the credit picture from the rubric, sections written
  sub-section by sub-section and reviewed, and the CAM shown properly in the workbench.**
  - *Findings and the credit rubric* (`cam_findings.py`, `cam_rubric.json`). Code sets
    each signal from the CAM prompt's A3 bands, on figures PRISM computed or read:
    - CMR rank, DSCR or interest coverage, leverage, current ratio and revenue growth;
    - whether the statements tie;
    - the guarantors' declared net worth against the facility;
    - documents that disagree.
    Each finding carries its evidence, its home section, what offsets it and what
    resolves it. The writer explains a finding and never re-grades it. PRISM renders the
    "Credit picture at a glance" table from the findings (`{{table:picture}}`). The
    credit team owns the rubric: point `WORKFLOWS_CAM_RUBRIC_PATH` at an edited copy.
  - *Plan, write, review, repair.*
    - Each narrative part is first planned as 2–7 sub-sections; every finding it owns
      and every table it needs is assigned once.
    - Each sub-section is written in its own call and told what the others cover, so a
      concern is argued once.
    - The part is checked by PRISM (figures, statements, net-worth forms, plain
      language, missing-document claims) and by a reviewer call against the credit
      team's review standards.
    - Only the sub-sections that failed are rewritten, once.
    `WORKFLOWS_CAM_CRITIC_ENGINE` can put the review on a stronger engine while the
    writing stays on the CAM engine. The appendix and annexures keep the single call,
    and a plan that cannot be read falls back to it.
  - *Repetition.* A new Machine QA check names parts that share whole passages. It
    applies to both harnesses.
  - *The workbench shows the CAM as a document,* not raw Markdown: headings, prose,
    lists and full tables, with signal and severity cells shaded as in Word. Beside the
    draft, a "What PRISM checked" panel shows Machine QA, the findings with their
    signals, and what the reviewer sent back. The analyst can set a finding's signal for
    the next draft, with a reason, and the CAM states it as the analyst's call
    (`signal_overrides` on the draft request).
  *Operator:* rebuild `workflows`, `orchestrator` and `ui`. The new settings are
  `WORKFLOWS_CAM_CRITIC_ENGINE` and `WORKFLOWS_CAM_RUBRIC_PATH` (Compose; Helm
  `api.cam.criticEngine` / `rubricPath`), both empty by default. v2 makes more but
  smaller calls per part (plan, sub-sections, review, repairs).

- **CAM harness v2: PRISM reads the figures, the model writes around them, and every
  change is scored.** The CAM engine (Sarvam glm) writes well but reads unreliably, so
  the facts a CAM rests on now come from code. This is opt-in per deployment
  (`WORKFLOWS_CAM_HARNESS=v2`) or per draft (`"harness": "v2"`). v1 is unchanged and stays
  the default until v2 scores better on the golden cases.
  - *Fact ledger* (`cam_facts.py`). Read by code:
    - statement groups and net worth;
    - guarantors' declared net assets;
    - every row of a debt-profile table (rupees converted to lakh);
    - CC/OD limits from bank analyses;
    - the company bureau rank.
    Where two documents disagree, both are named as a conflict for the analyst. Every
    writer and the dataset step get the ledger.
  - *Tables PRISM renders.* The financial snapshot (locked figures and PRISM's ratios),
    the newest debt profile with totals, and the guarantors' declared net worth. A writer
    places one with `{{table:debt}}` and never retypes it. Machine QA reports where each
    table landed, and lists the conflicts.
  - *Eval harness* (`cam_eval.py`). It scores a draft against a golden case: the
    figures a correct CAM states, at the precision it prints them; what it must never
    say; what it must contain; and tone metrics (source tags, rule codes, "not on
    record", signal colours, High ratings). Run `python -m app.cam_eval case.json
    draft.md [job.json]`. Golden cases hold client facts, so keep them outside the
    repository.
  *Operator:* rebuild `workflows`. The new setting is `WORKFLOWS_CAM_HARNESS` (Compose; Helm
  `api.cam.harness`), default `v1`.

- **The CAM follows the credit team's review sheet: no sources quoted, the data that
  can't be missed, net worth read right.** The reviewed CAM came back with a list of data
  points a CAM cannot miss and a tone brief: neutral, factual, no source quoting, more
  analytical and observational than critical. Changes:
  - *No sources in the memo.* Writers are told not to cite, and every `[source: …]` tag
    and "Source:" line is removed in code. The trail stays in the workpaper and Machine
    QA.
  - *Plain language.* No prompt rule codes (A3.x, Rule N, Phase B), no PRISM or tool
    talk ("not configured", "this deployment"), and no notes to the reader ("Honest
    assessment:"). A section that slips is sent back once, and anything left is named in
    Machine QA under "Plain language".
  - *Observational.* Each section leads with the business and its exposure, and uses the
    numbers as evidence rather than the story. No speculation beyond the documents.
    "Mitigant: none" is never the answer; the writer gives what offsets the risk, or the
    condition that would.
  - *Net worth.* TNW includes the year's profit not yet moved to capital (a P&L A/c
    balance on the liabilities side). PRISM states net worth from the statement's own
    figures, and a TNW locked at capital alone goes back to the dataset step. Projected
    columns take every figure the CMA gives.
  - *Guarantors' declared assets.* PRISM reads the net-worth (assets & liabilities)
    forms itself: each declared asset and the form's own summary. A draft that says
    "liabilities only" or "no asset side" goes back. The reviewed CAM said that of four
    forms that declared Rs 60–470 lakh of assets each.
  - *Word 97 `.doc` files are read.* They used to be refused as "no extractor"; net-worth
    statements often arrive as `.doc`. The text is recovered without its layout, and the
    document says so.
  - *Call memos, meeting notes and transcripts* are their own document type, quoted in
    full to the business and management sections, like the profile and the deck.
  - *Data that can't be missed.* A new Machine QA check names any supplied document
    whose data never reached the CAM (no significant figure, and fewer than three of the
    words only it holds). It is grouped as the credit team lists them: constitutional,
    financials, decks and reference documents, bank / GST / ITR, term sheet, order book,
    and banking limits.
  - *Industry news.* The borrower's sector news from PULSE (last six months) is given as
    context for the industry analysis.
  *Operator:* rebuild `workflows`. There is no setting or data change. The document reader's
  input changes for statements and net-worth forms, so those few documents are read again
  once.

- **The CAM analyses the negatives instead of telling them, and reads statements as
  printed.** The credit team found a recent CAM "too negative, as if nothing is good".
  Its two worst red flags were misreads of Tally layout, where a group total sits above
  the ledger lines that make it up. A balance sheet that ties to the paise was called
  unbalanced. A closing-stock group (closing stock + goods in transit) was called
  "printed twice". A loans group (OD + secured + unsecured) was called unexplained. And
  sales were locked at the domestic line, without exports. Changes:
  - *Statement arithmetic.* PRISM now works out each statement's groups and totals
    itself, exactly (`statement_math.py`), and gives that to every reader. A dataset
    or section that still calls a tied statement unbalanced, or a group a double count
    or unexplained, goes back through the existing single correction pass. If it
    survives, Machine QA fails it under "Statements read as printed".
  - *Locked figures.* Sales are the whole sales group, export included. An unsecured
    loan with no named lender counts as debt; it is a promoter loan only when a document
    names the promoters as lender. Debt is compared at the same date: a March balance is
    not "understated" by a July bureau total.
  - *Balance.* Each document is read for strengths as well as gaps. Each concern is
    argued once, in the section that owns it, and pointed to elsewhere. "High" is kept
    for a direct path to loss on this facility. A document not yet supplied is an item
    to obtain, not a risk. A check PRISM cannot run stays in the public-checks log. No
    inferring motive or distress; age is not a risk by itself.
  - *Colour.* Each concern is written in four beats: what the evidence shows, why it
    matters here, what offsets it, and what resolves it. Weighing tables carry a Signal
    column of GREEN / AMBER / RED. The Executive Summary opens with a "Credit picture at a
    glance" table. The Word CAM and the IRG report shade signal cells, and severities
    (High / Moderate / Low) in a Severity / Risk / Rating column. Machine QA reports the
    colour count and warns when a draft has RED and no GREEN.
  - *Management.* A promoter, management or team profile (CVs, bios) is its own document
    type. It goes to the Management section and is quoted there verbatim, like the
    company profile.
  - *News.* The CAM now reads what the PULSE monitor filed for the firm in the Register
    (as the caller; dismissed rows left out), with who each story is about, the name it
    matched and the evidence reading (allegation, action or outcome). The live search
    covers the legal name, trading name and news aliases, plus the Register's key people
    and the Tracxn board. A person's headline must give their full name, and a firm's
    name must appear as a whole word, so a surname or a namesake no longer counts. This
    applies to the risk grade too.
  *Operator:* rebuild `workflows`. There is no setting or data change. The document
  reader's instructions changed, so the next CAM or IRG re-reads every document once
  (about 1.6M input tokens for a 70-file case) before the cache takes over again.

- **The news digest shows the whole window, not only what is new.** A digest titled
  "last 7 days" sent only stories it had not sent before, so a quiet morning read "0"
  while the week held adverse news (production, 20–23 Oct: four adverse stories in the
  window, three emails saying 0). Every email now carries every matching story in the
  window. Stories new since the last email lead their firm with a NEW badge, and those
  already sent are marked "sent before". The subject and header give both counts, e.g.
  "1 new · 4 items in the last 7 days", and a custom subject has the counts appended.
  Only new stories are remembered as sent, and only once the send succeeds. The date
  window still keeps out old stories a search resurfaces. *Operator:* rebuild `pulse`.
  There is no setting or data change.

- **IRG report in minutes, with or without a CAM.** The first IRG report took 13 minutes,
  9 of them re-building the financial dataset. Now: the locked dataset is cached like
  the fact sheets (an IRG after a CAM, or a regrade, reuses it); without a CAM the IRG
  builds a concise dataset (statements, locked figures, reconciliation — not the CAM's
  stress tests and maps) at the same effort; the grade runs beside the dataset instead
  of after it; the pillar sections are written at effort "low" (the rating summary and
  the risks and recommendation keep "high"); and a report whose file, records and news
  have not changed since the last one is answered at once ("refresh" forces a new one).
  *Operator:* `WORKFLOWS_IRG_SECTION_REASONING_EFFORT` (default `low`). Reports are kept
  on the camcache volume under `irg/`.

- **CAM and IRG read the documents that matter, and say which they left out.** A real
  file repeats itself (Pulze: 68 files, a third restating another). A file is now left
  out only when that is provable, and named with the reason: a raw bank statement whose
  every month a same-bank analysis covers (and, where both show an account number, the
  same account), an older extract of an account a newer statement covers, a consent
  form. Financials, ITRs, CMA, analyses, bureau, sanction letters, term sheet, legal,
  ageing, orders, profile and KYC are always read; a statement whose months cannot be
  proven is read. Pulze: 53 of 68 read, 15 named. A left-out statement still counts as
  bank data on record.

- **The IRG report: a superset of the CAM.** The grade read like a scorecard — each file
  clipped to ~6,000 characters for the model, three risks and three mitigants, and an
  appendix longer than the analysis. The new report ("Full IRG report" in Company 360,
  `POST /v1/panorama/risk-grade/full` → job → `…/full/{id}/report`) runs the CAM's own
  pipeline with IRG sections: every document read into the CAM's fact sheets (shared
  cache — after a CAM the reading is instant), the financial dataset locked and PRISM's
  ratios computed, then the rubric grades in Chitti on the fact sheets and the locked
  dataset (identity numbers masked), and one section per pillar explains its score with
  the evidence: rating summary, borrower and facility, financial analysis, banking and
  bureau conduct, debt profile and security, market validation, news/legal/compliance,
  documentation, engagement, sector, then risks, conditions and recommendation. PRISM
  adds the scorecard, hard triggers and its own flags after the summary, and compact
  appendices (score build, evidence by kind, machine QA, the financial workpaper). Word
  output in the CAM's style with its own cover. Its grade becomes the company's grade.
  *Operator:* nothing new to set — it uses the CAM engine, the CAM master prompt
  (template `cam_prompt`) and the AI host's Chitti.

- **CAM: about twice as fast.** A first Pulze CAM on Sarvam took 39 minutes, 70% of it
  reading documents at reasoning effort "high" (459k output tokens, mostly reasoning, for
  plain extraction), four calls at a time, and every deploy threw the fact sheets away.
  Now documents are read at "low" (~12 s a part instead of ~90 s) while the dataset,
  sections and repairs keep "high"; eight calls run at a time; fact sheets are kept on a
  volume, so a re-draft on the same file goes straight to writing. *Operator:* new
  `camcache` volume on the orchestrator; `WORKFLOWS_CAM_DIGEST_REASONING_EFFORT=low`,
  `WORKFLOWS_CAM_PIPELINE_CONCURRENCY=8`, `WORKFLOWS_CAM_DIGEST_CACHE_DIR=/data/cam-cache`
  (Helm: `api.cam.digestReasoningEffort`, `pipelineConcurrency`, `digestCacheDir`). If
  Sarvam answers 429 under eight, lower the concurrency.

- **DocRAG read every sheet of some workbooks as empty — the real cause of "empty
  template" bank statements.** Report generators (bank-statement analysis vendors,
  ScoreMe's legal and ITR reports) write `<dimension ref="A1"/>` on every sheet, and
  openpyxl's read-only mode trusts it: each of Pulze's three BSA reports (6,000+ rows a
  sheet) and the legal report came back `[empty sheet]` on every sheet, so every CAM and
  grade read nothing from them. The reader now recomputes each sheet's extent from its
  rows. *Operator:* nothing to do — spreadsheets carry their own cache version
  (`SHEET_VERSION=2`), so cached workbooks are re-read on next use (free: no OCR) while
  every OCR'd PDF keeps its cached result. Rebuild DocRAG on each host that runs one.
- **CAM: a call that reasons away its whole budget is asked once more at effort "low".**
  One 95-page statement spent all 32,000 tokens reasoning at "high" and its fact sheet
  failed; that one request is now retried at "low" before it is named as failed.

- **Risk grade (IRG): everything on record, prepared the CAM's way.** The grade read
  four Data Register sections, the listing's first 100 rows, at most 40 files, the
  panorama's 40 interactions clipped to 300 characters and 90 days of news. Now:
  * *Every section* (`WORKFLOWS_RISK_GRADE_DOC_SECTIONS=all`, the new default — the term
    sheet and company profile live in Deal Documents, orders in Project & Technical),
    *every page* of the listing, up to 150 files to the AI host.
  * *The Register's own records*, read as the caller: every interaction with its notes
    (1,500 characters each — VOX captures, calls, meetings), the external intelligence
    the news monitor filed (SEBI, IBBI, NSE, adverse news; dismissed rows left out),
    the current financial statements and the monitoring records. Within 100k characters,
    the oldest dropped first and counted. A new interaction or finding is a reason to
    regrade (it is in the grade's fingerprint).
  * *News for 12 months* (was 90 days), the firm and up to six of its people.
  * *Files prepared as the CAM prepares them:* any bank's transaction listing summed
    month by month by PRISM, workbooks' short sheets before bulk listings, a file whose
    text another already has read once.
  * *Never "missing" when read:* each file's kind (from its name, else its first pages,
    else its section) is sent to the grader as "kinds of document READ — never call one
    missing"; the grade's reasons are then checked the CAM's way, and a kind it calls
    missing but read is named on the grade and in its Word report.
  *Operator:* both sides must be deployed together — the orchestrator (workflows image)
  sends `records` and up to 150 documents, which the AI host's Chitti must accept (an old
  Chitti refuses the body with 422). Order: Chitti first, then the orchestrator.
  `WORKFLOWS_RISK_GRADE_DOC_SECTIONS` narrows it again (e.g. `Financials,Banking & Debt`).

- **CAM: the credit team's review of the first Pulze CAM, and the move to Sarvam
  glm5.3.** The drafting engine now runs on Sarvam's `glm5.3` at reasoning effort
  `high` (was GLM on Bedrock). The staged drafter fixes what the review found:
  * *Bank statements and GST were "not captured".* A bank-statement analysis workbook
    (~1.1M characters) was read in page-sized parts from its raw ledger, the month-wise
    overview, cheque returns and EOD sheets were never reached, and the CAM called three
    real reports "empty templates". Workbooks are now read summary sheets first; a raw
    ledger sheet keeps its first 40 rows and is named on the document's fate ("not read
    line by line — the workbook's summary sheets cover it"). Fact sheets give banking
    and GST month by month (credits, debits, balances, returns, EMIs, GST paid), never
    transaction by transaction. A draft takes up to 150 documents (was 60).
  * *Each section reads its own documents whole.* Every fact sheet states its document
    type; Section 7 keeps the bank, GST and ITR fact sheets unclipped, Section 5 the
    financials, Section 2 the KYC and bureau reports, and so on — the rest share what
    is left. The company profile's full text goes to the profile, business-model,
    industry and page-1 writers (the review: "information in source documents missed").
  * *Terms match the term sheet.* The term sheet's full text reaches every part that
    states terms, with the rule that terms are quoted, never paraphrased, extended or
    supplied; the appendix IS the term sheet transcribed (no invented covenants, events
    of default or pricing summary). Machine QA fails "Appendix terms match the term
    sheet" for a figure the term sheet lacks or a row it never words that way.
  * *Financial data errors.* Balance-sheet identities are checked on the locked figures
    (TOL equal to current liabilities with term debt on the books, term debt equal to
    WC debt, PAT above PBDIT, receivables + inventory above current assets …); a break
    sends the dataset back once to re-read its sources, and the correction is kept only
    if it breaks fewer. Every section's table figures and prose amounts are traced to
    the sources (lakh/crore/rupee conversions allowed, totals are the section's own);
    figures no source has go back to the writer once, and what survives is named in
    Machine QA ("Figures traced to the sources").
  * *Citations, annexures, public checks.* One "Source:" line under each table instead
    of a tag in every cell (and no Source column); one merged tag per prose line.
    Annexure rows that are only "not on record" / NA go, and sub-sections that cannot
    apply (shareholding for a partnership) are named in one line. Public checks PRISM
    could not perform become one line for the analyst ("Litigation ×5; LinkedIn ×4").
  * *Word tables.* Full page width, columns sized to their content, 9 pt on tight
    spacing, header row repeated on each page, rows never split, figures right-aligned,
    the source line small and grey.
  * *Not just Pulze's shapes.* Any transaction listing — a bank statement PDF of any
    bank, a BSA's raw sheet, a ledger — is found by its header (a date column and a
    debit/credit column, repeated across PDF pages), not by a vendor's sheet names, and
    PRISM sums it month by month itself (credits, debits, closing/lowest/highest
    balance, returns, largest credits). Checked on Pulze's BOI BSA: equal to the
    vendor's own month-wise overview to the rupee. A row whose columns slipped (a "|"
    in a narration) is never summed: the summary says PARTIAL and how many rows it left
    out, and past 5% it is not summarised at all. Workbooks put short sheets before bulk
    listings by shape. A section that calls a kind of document missing or empty while
    one was read (bank data, GST, ITR, bureau, legal, ageing, orders …) is sent back
    once and fails Machine QA if it persists; a fact sheet that calls a figure-heavy
    document "empty" is re-read once. A document uploaded twice is read once. Prose
    amounts are traced at any size ("the first Rs. 2 crore facility" was a prompt
    exemplar's figure). The dataset step is told that an ITR's assessment year is the
    next financial year, and never to mix standalone/consolidated or audited/provisional
    in one column. No term sheet among the documents is a Machine QA warning.
  *Operator:* Compose now defaults `WORKFLOWS_CAM_ENGINE=sarvam:glm5.3` with
  `WORKFLOWS_SARVAM_BASE_URL=https://api.sarvam.ai/v2`, `WORKFLOWS_SARVAM_MAX_TOKENS=32000`
  and the new `WORKFLOWS_SARVAM_REASONING_EFFORT=high` (low | high | max; glm5.3 answers
  nothing without one). It uses the existing `SARVAM_API_KEY` — check it is set on the
  host (`${#SARVAM_API_KEY}`). The CP/CS reads and sanction-letter drafts use the same
  engine. Back to Bedrock: `WORKFLOWS_CAM_ENGINE=bedrock:zai.glm-5`. Helm:
  `workflows.api.cam.sarvam.{baseUrl,maxTokens,reasoningEffort,apiKey}` (engine stays
  `api.cam.engine`). Fact sheets are cached per model, so the first draft after the
  switch re-reads every document.

- **News monitor: searched overnight, ready for the 7 AM digest.** The hourly batches now
  start only between 00:00 and 06:00 on the desk's clock (`PULSE_DIGEST_TZ`, IST), so
  the day's Google allowance is left to the desk and the system is quiet in working
  hours. A pass is ~1,100 Google searches for ~500 firms; six batches of 300 cover it
  with a retry hour to spare, and the last batch ends an hour before the 7 AM digest
  reads what was filed. Each firm is due again after 20 h (was 12), so it is searched
  once a night, never twice in one. "Scan all now", one firm's ↻ Scan and the history
  pass still run whenever they are asked. The News Radar's monitor line says "searches
  nightly 00:00–06:00", and its "next batch" is when the window opens.
  *Operator:* `PULSE_MONITOR_HOURS=0-6` (START-END, wraps midnight as `22-5`; `all` =
  the old all-day behaviour; a value that does not parse keeps `0-6` and logs
  `pulse_monitor_hours_invalid`), `PULSE_MONITOR_REFRESH_HOURS=20`. Helm:
  `pulse.monitor.hours`, `pulse.monitor.refreshHours`. Keep the digest's hour after the
  window's end.

- **News monitor: the book is searched all day, findings live in the Register, and
  official records join the news.** Google allows a cloud host ~450 searches an hour, so
  a digest that searched 500 firms and their directors in the hour before the email
  hit that wall every morning; retries only decided how it waited. Now:
  * *Searched a slice an hour.* PULSE's monitor wakes hourly and searches the firms
    whose last COMPLETE search is oldest, within a Google budget (300/h, leaving room
    for the desk), every firm again after 12 h. A firm whose search had a gap is not
    marked searched and goes first next hour. "Scan all now" runs the same pass over
    every firm in the background (`POST /v1/news/monitor/scan`), with progress on
    `GET /v1/news/monitor`; one firm's ↻ Scan searches it server-side.
  * *Fewer Google searches per firm.* Google takes OR: a firm's names are one query,
    its key people one more (each with their city), plus one adverse-words query
    (fraud, default, NCLT, SEBI, raid …) so a large firm's raid is not story 140.
    Bing still gets one query per name (it answers OR with nothing).
  * *Official sources.* SEBI's enforcement feed (orders, notices of demand,
    attachment, recovery) and IBBI's public announcements (CIRP, liquidation,
    voluntary liquidation, pre-pack), each read ONCE per batch for the whole book and
    matched on the exact registered name (or a key person's full name for SEBI). They
    cost no Google budget. MCA, NCLT/eCourts and NSE/BSE are named as not covered
    (captcha / login / browser-session walls). "With insolvency history" pages back
    through ~2,000 IBBI announcements.
  * *Evidence, not just a colour.* Every adverse story carries what it asserts —
    allegation / action taken / outcome, pending / final / appeal, the forum (SEBI,
    ED, NCLT …), the amount (in crore when the unit is a rupee unit) and whether it
    went the firm's way — read from the headline (said so) or the record.
  * *In the Register.* Findings are `external-intelligence` rows (News / Regulatory),
    each story once per firm (keyed on its normalised headline); the screen reads them
    as the signed-in user, and Seen / Not relevant are the Register's shared
    acknowledge / dismiss.
  * *The digest reads them.* An all-firms schedule now sends from the monitor's
    findings in seconds (5-minute lead), with the monitor's coverage: firms not
    completely searched in the window are named with the source that failed them,
    and an official source not read in a day is said too.
  * *Linked firms.* A firm's card shows siblings in its promoter group, and firms
    sharing a key person, that have adverse news of their own.
  * *Promoters from the leads.* Key people were searched only where an analyst had
    typed them (1 firm of 488 on cipher-test). A lead's contact is now searched too
    when the designation is a leadership role (Director, MD, CEO, CFO, Founder,
    Promoter, Chairman, Partner, Owner …) and the name has two words or more — and a
    story about such a person is kept only if it also names the firm or the city. The
    monitor line says for how many firms promoters are searched. `svc_pulse` may now
    read `/v1/leads` (it keeps the name, designation and city only).
  * *History.* IBBI's ~2,000 past announcements (about 19 months) are read once a day
    automatically;
    "🏛 Insolvency records" runs that check now (minutes, no Google). "📜 12-month
    history" searches every firm and its promoters a year back (hours).
  * *NSE filings.* Listed firms' adverse announcements — defaults, insolvency,
    regulatory actions and orders, auditor and director resignations, pledges, and a
    credit rating only when the filing says downgraded — read once per batch for the
    whole book (the last 2 days; a fortnight once a day) and matched on the exact
    registered name. Routine filings are not filed. Not covered, with the reason on
    screen: MCA and BSE refuse servers; NCLT/eCourts search needs a captcha (insolvency
    admissions come through IBBI). `PULSE_OFFICIAL_NSE=true`; PULSE needs outbound
    HTTPS to `www.nseindia.com`.
  * *Evidence reads a forum's act.* "NCLT … orders", "CBI registers case", "NCLT
    appoints forensic auditor" are actions, not reports.
  * *Precision, from the first live day.* A firm named by one common word ("Land",
    "Pure", "Vikas") is not searched under it — it is a named gap until its news names
    are set; "X Group" is searched whole, never as "X"; evidence forums match whole
    words ("arbitrator" is not RBI).
  * *Operator steps.* New settings (Compose base, defaults shown):
    `PULSE_MONITOR_ENABLED=true`, `PULSE_MONITOR_FILE=/data/pulse/monitor.json`,
    `PULSE_MONITOR_GOOGLE_PER_HOUR=300`, `PULSE_MONITOR_REFRESH_HOURS=20`,
    `PULSE_OFFICIAL_SEBI=true`, `PULSE_OFFICIAL_IBBI=true` (also `PULSE_MONITOR_TENANTS`,
    `PULSE_MONITOR_WINDOW_DAYS=30`, `PULSE_IBBI_PAGES=3`, `PULSE_IBBI_HISTORY_PAGES=100`,
    `PULSE_MONITOR_ADVERSE_QUERY=true`). PULSE needs outbound HTTPS to `www.sebi.gov.in`
    and `ibbi.gov.in`. Rebuild pulse, gateway (new routes gated as `run_news_scan`),
    register (the `svc_pulse` read grant lives in evam-backend-core) and the UI.
    `PULSE_MONITOR_HISTORY_DAYS=365` sets the history pass's reach. Helm: `pulse.monitor.enabled` (off by default — the chart has no persistent
    volume; run one replica with it on). The first hour after deploy searches about 100
    firms (2-3 Google searches each); "Scan all now" covers the rest at once (hours, at
    Google's pace). `PULSE_MONITOR_ENABLED=false` restores the old searching digest.

- **The news digest searches every firm: a source that says "slow down" is waited for,
  not reported missing.** The 14 Oct production digest said "Google News could not be
  searched for 335 of 525 firms (HTTP 503)". Measured from cipher-test: the 503 is
  Google's response to request RATE, not a ban — 150 searches 2.5 s apart and 400
  searches 2.0 s apart all answered 200; 1.5 s was blocked after ~190.
  * *Throttle = wait and retry.* A 503 or 429 pauses that source's lane (60 s, doubling
    to 15 min), widens its spacing (x1.5) and asks the SAME search again, up to 5 times
    for a bulk run; 25 clean answers in a row ease the spacing back. Google's base
    spacing is 2.5 s. A person at the search box is never held more than 20 s.
  * *No firm left behind.* Firms whose search still had a gap are searched again in up
    to two more passes before the email goes out; a partial answer is no longer cached,
    so a retry really asks again. The "could not be searched" notice now appears only
    for what is still missing after all of that.
  * *On time.* Careful pacing makes a 500-firm run ~20-25 minutes, so the scheduler
    starts the search early — the slowest of the last three runs plus a quarter and five
    minutes (20 min with no history) — and holds the email for its slot. A retry after
    a failed send keeps its own short delay.
  * *GDELT is left out of bulk runs* (one request per 5 s; it never added a story).
  * *"Run now" runs in the background.* An all-firms digest at this pace is ~20 min;
    held in the request it met the edge's 65 s limit. It now answers "Running in the
    background", refuses a second click while running, and the outcome — including
    "all N firms searched on every source" — is the schedule's Last run.
  * *Nothing goes out during a pause.* A request that already held a slot when the
    throttle landed waits the pause out (live: such requests went out anyway and doubled
    the pause from 60 s to 15 min in under three minutes). Retry passes stop once a run
    has searched for 45 minutes, so a source that is down for the morning is reported,
    not chased for hours.
  * *Google's real limit, and a run that ends.* The 16 Oct run on cipher-test searched
    ~460 firms in 19 minutes at 2.5 s and was then refused for 2.5 hours: Google allows a
    cloud host roughly 450-500 searches in about an hour, whatever the spacing. Google
    is paced at 9 s now (~400 an hour; a 500-firm digest ~75 minutes, started that much
    early — default lead 90 minutes until history exists). A source refusing every
    request for 20 minutes is given up for the rest of the run and reported per firm.
  * *One run per slot.* An early start re-armed the schedule to "the next slot from
    now", which was the same slot, and the digest ran a second time (01:10 and 04:09).
    It now re-arms to the slot after the one just run.
  * *Email that is not configured is not retried.* The retry loop re-ran the whole
    all-firms search three more times for it (cipher-test, 15 Oct: four Google sweeps in
    40 minutes); it is now recorded once as "not retried: fix the setting first".
  * *The screen sweep* retries a throttle twice (not five times) and goes in batches of
    20, so a throttled batch stays inside the browser's 5-minute wait.
  *Operator:* none. The first run after the upgrade starts 20 minutes early; later
  ones learn their lead from history.

- **The news digest asks each source no faster than it allows, and the email says when
  a source could not be searched.** A live all-firms run (489 firms, 13 Oct, from a dev
  machine) had Google News answer its automated-traffic block (HTTP 503) for 365 firms
  and GDELT refuse 389 ("one request every 5 seconds"); it took 25 minutes and its
  email looked complete.
  * *Pacing (`SourceGate`).* Google News one request per 1.5 s, Bing per 0.25 s, GDELT
    per 5.5 s, whatever the concurrency above. A bulk search (the digest, the sweep)
    asks GDELT only when it has a free slot; GDELT's quick retry on a 429 is gone. A
    source that fails 4 times in a row is paused for 10 minutes and reported as not
    searched, not hammered. Simulated with the real spacing: about 1.5 s per firm,
    ~12 minutes for 489 firms, GDELT asked for about one firm in four. The diagnostics
    probe is not paced.
  * *Coverage in the email.* The digest states how many firms were searched and, per
    source, for how many it could not be searched and why ("Google News could not be
    searched for 365 of 489 firms (HTTP 503)… may be missing news about them"). It is
    sent even when nothing was found, so "nothing new" with a source down reads as
    such. The run's history note names the sources too.
  * *Short names.* Surnames ("Datta" matched Justice Datta), business houses ("Adani"
    pulled in Adani Group news) and a reviewed list of namesakes, given names and
    common words (Orano, Terex, Freyr, Praveen, Vidyut…) are never automatic short
    names; 96 of the register's 489 firms get one.
  * *No OR queries.* Bing answers zero results to a query containing OR (live: '"Enerparc
    Energy" OR "Enerparc"' gave 0 items, '"Enerparc"' gave 14), which left every firm
    with a short name blind on Bing. Each name is now its own query, and a name that
    contains another (the full name contains its short name) is not asked separately.
  * *"Found as".* An article matched on a name other than the card's (the automatic
    short name, or an analyst's news name) says so beside its source, so a namesake is
    read as one: the cipher-test live run matched "NSure" to nSure.ai and "Srichakra"
    to TVS Srichakra.
  * *Packaging.* The word list is declared package data. An installed copy of PULSE
    (anything not run from the source tree) had an empty list, and with it no short
    names; the service itself, run from `/app`, was not affected.
  *Operator:* none (no new settings).

- **The news digest watches each company's directors and promoters, keeps only news
  that names the firm or the person, and runs in parallel.**
  * *Key people on the company.* The client master gains **Key people · watched in the
    news** (company drawer): name, role and an optional city for each director or
    promoter. Stored on the entity as `key_people` (`[{name, role, city}]`, up to 20; a
    row without a name is refused). The scheduled all-firms digest searches each listed
    person with the firm, and a hit appears on the firm's card under the person's name
    ("Director · …"). People are watched only where an analyst has listed them.
  * *Names are searched as names.* A firm or person is now searched in quotes (a person
    with their city), and an article is kept only if its headline or snippet prints the
    name as whole words, dated inside the window or up to a week before it. This removes
    the bus shootings under "Atlanta System", the cricket under "Chennai Test" and the
    2015–2016 stories Bing returned every week. It applies to the scheduled digest and the
    all-firms sweep (`/v1/news/sweep`, `strict` defaults to true); the free-text search
    box is unchanged.
  * *Faster.* The scheduled run searched one firm at a time; it now keeps six searches
    in flight (bounded again by the search engine's upstream pool), with the firm's
    people searched alongside it.
  * *The email.* One masthead per email instead of one per firm; each firm is a card led
    by its name in large type, ordered most serious first, with a contents line at the
    top, readable dates, and an "older story" tag for a resurfaced article.
  * *Short names and news names.* "Enerparc insolvency" never prints "Enerparc Energy",
    so a firm is also searched under one automatic short name: the trading name without
    its generic words (Energy, Electric Auto, Group…), taken only if what is left is a
    single word of five letters or more that is neither English (SCOWL word list,
    shipped with PULSE) nor a common Indian place or given name. "Enerparc", "Saera",
    "Pashupati" pass; "Future", "Capital", "Atlanta", "Rajasthan" do not. An analyst can
    set the names instead (**Searched in the news as**, `entities.news_aliases`); when
    set they are the whole list, so a firm named after a word can be watched under a
    fuller name.
  * *Leave out of the digest.* `entities.news_watch = false` (a checkbox in the drawer)
    drops placeholders, test rows, places and people entered as firms, even if a
    schedule's stored snapshot names them.
  * *Each story once, and never sent twice.* Headlines that share two content words
    are one story: the most serious, newest one leads and the other reports are listed
    small beneath it. Two records carrying the same stories become one card ("Euroteck ·
    Euroteck Environmental"). A schedule remembers what it sent (90 days, 5,000 stories)
    and sends only what is new (`only_new`, default on); only a successful send is
    remembered.
  * *Smaller fixes.* Bing items name their real publisher and link straight to the
    article, not Bing's click-tracker. The contents line links to each card and each
    card back to the top (Outlook, Apple Mail and phone clients; Gmail on the web
    ignores in-email links). The subject leads with the most serious firms. Severity no
    longer reads "fraud prevention", a military strike or "does not amount to fraud" as
    adverse.
  * *Measured on the 13 Oct digest* (93 articles transcribed and replayed): 56 firms /
    93 articles become 7 firms / 11 reports / 8 stories, with 6 of the 8 genuine current
    items kept (the other two: a story from before the window, and a headline that
    never names the firm). The remaining noise is four firms named after ordinary words,
    which is what the news names and the opt-out are for.
  *Operator:* Register migration `0030` (adds `entities.key_people`, `news_aliases`,
  `news_watch`; runs with the normal upgrade, after develop's `0025`–`0029`). No new
  settings. The first digest after the upgrade has no memory yet, so it sends
  everything in its window once. **cipher-test only:** it ran this migration as `0025`
  before the branches merged, so its `alembic_version` reads `0025` while develop's
  `0025` (lead enquiries) never ran. Before deploying the merged branch there, set it
  back: `UPDATE alembic_version SET version_num = '0024';` — the upgrade then runs
  `0025`–`0029` and `0030` is a no-op (`IF NOT EXISTS`).

- **The CAM's Word export opens with a cover page led by the borrower.** The title
  block used to print as body text under the file title, with the lender's name above
  the borrower's. Now page 1 shows: the borrower in large navy capitals, its constitution
  and location, the proposed facility and key terms, a grid of dates and preparer, and
  the lender small at the foot. The body starts on page 2. Only drafts that open with the
  CAM title block are affected; other exports render as before.
  *Operator:* none.

- **CAM and risk grade read HTML documents as text, not markup.** CIBIL consumer reports
  (CIRs) are saved HTML pages: about 800 KB of styles and inline images around 10–50 KB of
  text. They used to be read raw, so the per-document limit cut them off before the
  score; uploaded without a type, they were skipped. Now `extract_text` (shared by the
  CAM and the risk grade) recognises HTML by its type or its first bytes, drops scripts,
  styles and images, and keeps each table row on one line. On a real borrower's four CIRs
  the CAM now quotes all four partner scores, and the risk grade's CIBIL reader picks
  up score, worst DPD and its recency (it read nothing from HTML before).
  *Operator:* none. Reports uploaded earlier are read correctly on the next draft or grade.

- **The risk report is rebuilt around what a credit reader needs, and PRISM reads the
  hard facts itself.**
  * *Order of the report:* verdict, then what the grade stands on (evidence read per area),
    red flags with their source, key figures, hard triggers, risks and mitigants, conditions,
    documents to request. The seven-pillar scoring moves to an appendix. The same order
    applies on screen (Company 360 → Risk report) and in the Word report.
  * *Facts read by PRISM, not the model (`risk_facts.py`).* These come from each file's full
    text, before any clipping:
    - bank-statement analyses: limit, days over-drawn, peak, payments returned for
      insufficient funds;
    - CIBIL consumer reports: CIBIL score, other scores, worst DPD and its recency;
    - commercial CMR rank, litigation counts, and the CMA grid by year.

    They become flags and key figures, and are given to the grader as verified facts.
    A file whose layout is not recognised gives no fact; nothing is guessed.
  * *Zips are opened.* Each file inside is read and listed on its own
    ("Bank Statements.zip / BOI Apr–Jun.pdf"), using the DocRAG indexer's guarded unpacker.
    Previously every zip was "SKIPPED — no extractor".
  * *Bureau and KYC are read.* `WORKFLOWS_RISK_GRADE_DOC_SECTIONS` now defaults to Financials,
    Banking & Debt, Compliance & Bureau, KYC & Constitutional, and the text budget to 280k.
    Aadhaar- and PAN-shaped numbers are masked before any text leaves PRISM.
  * *Honest triggers.* The grader now applies three rules:
    - A trigger PRISM verified in a file is a Hit.
    - A "Clear" resting only on a file that was not read is Unknown, shown as "Unverified".
      A file name is not evidence.
    - The consumer-score trigger is decided on the CIBIL (CreditVision) score. Grameen and
      other scores below 650 are amber flags for a desk ruling.

    The trigger check also ignores negated mentions ("No NPA/SMA-2").
  * *Banking evidence:* a BSA report now counts as banking evidence. It did not before, and
    pillar B was dropped as "no data".

  Operator steps: none; the new defaults apply on restart. Saved grades from before render
  without the new sections until regraded.

- **The evidence check on hard triggers now fires on real model output, and never
  cancels a genuine RED.** The first version matched the trigger name `score < 650` exactly,
  so the live reading that prompted it (`score <650`, no space) went straight through.
  It also had three opposite failures:
  * It would have cancelled a real SMA-2 or NPA hit. The rubric's STEP 1 bundles those with
    the numeric clauses in one trigger, so promoter scores above 650 could clear an SMA-2.
  * It read a restated threshold ("below 650") as a score that disproves it.
  * It read rupee amounts as bureau scores.

  Trigger names are now matched with spacing ignored. A Hit is set aside only when every
  numeric clause the trigger names is disproved by the figures it cites and the evidence
  names none of the non-numeric conditions. Scores are read only next to "CIBIL",
  "bureau" or "score"; ₹ amounts and the threshold itself are ignored.
- **Market validation and engagement need an ATLAS record behind them.** Pillar C (lender
  outcomes, Asset Monetisation) and pillar F (last touch, contacts, interactions) now
  have no data when the panorama holds nothing for them, whatever a reading says. Readings
  were scoring C from purchase orders, which is D's evidence counted twice. The rule is
  applied to every reading, so the per-run scores and their spread match the grade shown.
  The rubric still decides everything else. No operator steps.

- **A hard trigger must agree with its own evidence before it forces RED.** A trigger
  that names a numeric threshold (consumer bureau score below 650, commercial rank
  8–10) is now checked against the figures its evidence cites; where they disprove it,
  the trigger is recorded as `Unknown` instead of overriding the band, and
  `adjustments` says so. Found in the field: the bureau trigger fired on promoter
  scores of 775/777/820/870 — none below 650 — which would have told a committee
  something untrue about a promoter's record. The real finding there (a delinquency
  flag) belongs to pillar B, which already scores it. A trigger whose evidence cites
  no figures is left to the majority-of-readings rule as before, since no number means
  "cannot verify", not "disproved". A trigger-driven RED is also labelled PROVISIONAL
  when Financials or Banking are missing: the colour is firm, the reasoning is not.
  No operator steps.

- **The risk grade reads the company's own files, asks PULSE, and gives a report.**
  * *Data Register, the CAM way:* the orchestrator reads the company's files in
    Financials and Banking & Debt (`WORKFLOWS_RISK_GRADE_DOC_SECTIONS`) as the caller,
    sends the bytes through DocRAG `/v1/extract` (OpenDataLoader, Sarvam OCR, cached per
    file) and ships only the text to Chitti (40k chars per file, 160k per grade). Pending,
    rejected, superseded and expired slots are skipped; every file's fate is listed.
  * *PULSE:* the firm's and its key people's news (last 90 days, PULSE's verdicts) is
    fetched server-side (`WORKFLOWS_PULSE_URL` / `_API_KEY`); the dialog's news is only a
    fallback.
  * *Steadier grades:* each pillar takes the median of three readings (a hard trigger
    needs a majority), then the rubric is applied once. *Confidence is a percentage:*
    60% × data coverage + 40% × agreement between the readings.
  * *Report:* `GET /orchestrator/v1/panorama/risk-grade/report` returns the saved grade as
    a Word document (the **Report** button in the (i)).
  * *Legacy Excel:* DocRAG reads `.xls` (CMA workbooks) via xlrd; the CAM and Company 360
    indexing send real OLE2 workbooks to it, and a CSV labelled as Excel is read as text.
  * `/orchestrator/v1/panorama/` joins the long-running lane (edge and gateway, 600 s): a
    first grade may OCR scanned financials.

- **Company 360 grades a client RED / AMBER / GREEN.** The header's "Risk grade — soon"
  becomes a live grade: the desk's rubric (`services/chitti/app/prompts/
  ATLAS_Client_Risk_Rating_Prompt.md`, Part B — edit it to change the grading) runs on
  GLM in **Chitti on the AI host** (`POST /v1/risk-grade`), over what PRISM holds on the
  company: the Register's panorama read AS the signed-in user (RBAC holds; the
  orchestrator reads it and forwards it — `POST|GET /orchestrator/v1/panorama/risk-grade`),
  passages from the company's indexed documents in the AI host's DocRAG (the 360 ask-box's
  preset questions), and the 30-day news. The rubric's arithmetic is re-applied to the
  model's answer — weights, bands (70 / 45), any hard trigger → RED, no financials or
  banking → never GREEN (PROVISIONAL); pillars without data are left out of the score, not
  counted as 0, so the rubric's worked example (DESCO) comes out AMBER – PROVISIONAL as
  written. Three independent readings, the median kept; a score within 3 of a band line is
  flagged "near a band line". The chip carries the band's colour (dashed when provisional);
  its (i) shows how the grade was reached — pillars with evidence, triggers, risks and
  mitigants, documents to request, the rubric's overrides, and what it was built from.
  Grades are computed on request (a model call, ~3 × 4k tokens) and cached 24 h per company
  and per visible-section set. No model configured → 409, never a placeholder grade.
  Operator steps: none beyond the split's existing keys — Chitti reuses
  `CHITTI_LLM_API_KEY` and `DOCRAG_FRONT_KEY`; the orchestrator reuses
  `GATEWAY_CHITTI_URL` and `CHITTI_GATEWAY_KEY`. Upgrade the Chitti host first (new
  `/v1/risk-grade` route in `chitti.conf`, 2 MB bodies), then the services host.
  Optional: `CHITTI_RISK_GRADE_MODEL` (default `zai.glm-5`).
  A **single-host** stack (no split) grades too: `docker-compose.chitti-grader.yml` runs
  Chitti next to the local DocRAG in grader-only mode (pipeline off — no index, models or
  Register delegation), reusing the CAM's Bedrock key; `prism-deploy.sh` merges it
  automatically once `.env` carries `CHITTI_GATEWAY_KEY` (`openssl rand -hex 32`).
- **Company 360 "Index register files for Q&A" works on a split host.** Its uploads to
  DocRAG used the orchestrator's default HTTP client, which does not trust the AI host's
  private CA, so every file was skipped with `CERTIFICATE_VERIFY_FAILED` while the call
  still answered 200. It now uses the CAM's DocRAG client (`WORKFLOWS_DOCRAG_CA_FILE`).
- **Company 360 no longer crashes without a backend.** A non-panorama answer (the SPA's
  own HTML when no gateway is reachable) is refused with a readable message instead of
  taking the screen down on `p.stats`.

- **DocRAG joins the Chitti split.** The Chitti host becomes the AI host: its Compose
  project (`docker-compose.chitti.yml`) now also runs `docrag` and `docrag-qdrant`, and
  `chitti.conf` serves DocRAG at `/docrag/` on the same HTTPS port and certificate
  (51 MB bodies, 620 s timeouts — whole documents, long OCR). A services host that turns
  the split on (`GATEWAY_CHITTI_URL` set) now also sends its gateway's and orchestrator's
  DocRAG calls to `${GATEWAY_CHITTI_URL}/docrag`, trusts the same CA for them
  (`WORKFLOWS_DOCRAG_CA_FILE`, new), and no longer runs a local DocRAG. No new variable,
  port or security-group rule: the existing split switch carries it. The UI is unchanged
  — it only ever calls the gateway. Hosts without the split keep DocRAG locally, as before.
  Operator steps: add `DOCRAG_FRONT_KEY` (same value on both hosts), `DOCRAG_QDRANT_API_KEY`
  and `SARVAM_API_KEY` to `.env.chitti`; upgrade the Chitti host first, then the services
  host; then `docker compose stop docrag docrag-qdrant` there.

- **Every CAM draft says what it spent.** Each model call records its tokens, time and
  outcome by stage (fact sheets, dataset, public checks, sections, final sections); each
  document read records its format, reader, pages, OCR pages, Sarvam jobs and cache hit.
  A draft job returns the totals (`usage`), the screen shows them when it finishes and a
  running token count while it works, and the logs carry one line per call, per
  document, per Sarvam job and per draft (`cam_llm_call`, `cam_document`,
  `sarvam_digitise`, `cam_draft_usage`) — numbers in the message for a terminal, as
  fields for CloudWatch. Bedrock is asked for usage on streamed replies; a call that
  reports none is flagged, not counted as free.
- **Scans and images reach the CAM again.** Sarvam Doc AI started rejecting
  `output_format=markdown` and now returns pages as layout blocks, so every scanned PDF
  was silently skipped. Fixed; and JPG/PNG/TIFF/BMP documents are now read by OCR
  (DocRAG wraps them into a PDF for Sarvam) instead of being skipped.
- **`prism-deploy.sh` knows DocRAG.** `fresh` generates `DOCRAG_FRONT_KEY` and
  `DOCRAG_QDRANT_API_KEY`, checks every pulled image before the long build (MinIO's
  registries now refuse anonymous pulls — `MINIO_IMAGE` overrides the image), and names
  the CAM (`WORKFLOWS_CAM_LLM_API_KEY`) and OCR (`SARVAM_API_KEY`) keys; `upgrade` and
  `backup` archive DocRAG's data, and `restore-docrag` puts it back.

- **Generate CAM runs the master prompt's own workflow, in stages.** One request
  holding the prompt, 13 documents and a ~40k-token CAM overflowed the context and spread
  the model's attention thin. Now (`POST /v1/cam/{lending_id}/draft`, a job the screen
  polls via `GET /v1/cam/jobs/{id}`):
  * each document (split at page boundaries when large) → a source-tagged **fact sheet**,
    in parallel, cached per document;
  * all fact sheets → the **locked financial dataset workpaper** (Steps 1 & 4: tables,
    locked-formula ratios, triangulation, stress tests), plus the public checks the
    prompt requires, listed as NOT PERFORMED;
  * every section written in parallel from Block A, the fact sheets, the locked dataset
    and **its own specification**; Executive Summary and Recommendations written last
    from the finished body; assembled in the prompt's order;
  * a document manifest leads every call, context comes before instructions, the
    longest context is clipped first against a per-call budget, a failed section is
    marked rather than failing the CAM.
  The screen shows the stage ("Writing sections 6/14…") and offers the financial
  workpaper for verification. A prompt without SECTION/ANNEXURE specifications is
  drafted in one call, as before.

- **CAM workbench drafts with GLM, reading documents through DocRAG.**
  * New engine `bedrock:<model>` (any OpenAI-compatible endpoint; AWS Bedrock ap-south-1
    by default) — `WORKFLOWS_CAM_ENGINE=bedrock:zai.glm-5`, key `WORKFLOWS_CAM_LLM_API_KEY`.
    Streams when the endpoint does, accepts a plain reply otherwise, drops a reasoning
    model's `reasoning_content`, and names provider refusals.
  * PDFs and spreadsheets on the deal are read by DocRAG's new `POST /v1/extract`
    (OpenDataLoader structure, tables as Markdown, `[page N]` markers, Sarvam OCR for
    scans) instead of the flat `pypdf` pass; cached per file so turns don't re-run OCR.
    Word/text files stay in-process; if DocRAG is down the basic pass runs and each
    document says so. Documents are read concurrently, and a per-request budget
    (`WORKFLOWS_CAM_MAX_TOTAL_DOC_CHARS`) keeps 13 documents inside the model's context.
  * Generate CAM now fills the EVAM CAM template itself (its styles, letterhead, page
    setup) with a "verify before filing" notice, the way the sanction-letter draft does.
  * DocRAG can run extraction-only (`DOCRAG_INDEX_ENABLED=false`: no models, no Qdrant).

- **DocRAG: production-readiness for AWS.**
  * Its documents are now **backed up**: `docragdata` joins the 60 s S3 live mirror
    (`objship.sh`) and the nightly verified `filebackup` tar. (Qdrant is rebuilt from it.)
  * Qdrant pinned to the **multi-arch** image index (amd64 + arm64) — the previous digest
    was the amd64-only manifest and would not start on Graviton instances.
  * Models baked at their exact pinned commit into `/opt/models/{dense,sparse}` and served
    from there: an upstream model update can no longer change the vectors or fail the
    stack's `up --build`.
  * OpenDataLoader's JVM capped (`JAVA_TOOL_OPTIONS=-Xmx1g`); it otherwise sized its heap
    from the host's RAM, per run, per ingest thread.
  * `.env.example` and the production guide list the DocRAG keys and volumes.

- **DocRAG vectors move to its own Qdrant (0.2.0).** The in-memory numpy index and
  `rank-bm25` are replaced by a dedicated Qdrant: one tenant-partitioned collection with
  dense (FastEmbed `bge-small-en-v1.5`) and sparse (`Qdrant/bm25`, IDF) vectors; fusion and
  the entity boost are unchanged, and so is the API. Extraction (OpenDataLoader, PyMuPDF,
  Sarvam) is untouched.
  * The index is derived: every ready document is reconciled at startup and re-embedded
    from its saved chunks if its points are missing (lost volume, new Qdrant, model change).
  * Models are pinned by revision and baked into the image — the build refuses a moved
    upstream; the collection name carries the model identity so vectors never mix.
  * The image drops torch/sentence-transformers (~65 MB of ONNX models instead). Startup
    waits for Qdrant; `/readyz` reports `index_unavailable` when it is down.
  * Deploy: `docrag-qdrant` in the Compose stack and in the standalone
    `docker-compose.docrag.yml` (hardened, unpublished, API-key protected); the Helm
    subchart bundles Qdrant (PVC, NetworkPolicy allowing only DocRAG) or takes an external
    `qdrant.url`. New secret `docrag.qdrant.apiKey`, covered by the production guard.

- **Swagger UI for every API at `/docs` (gateway).** The services' own `/docs` pages did
  not work through the edge — each page fetched `/openapi.json` from the root (the gateway's
  proxy spec) and "Try it out" called paths without their `/atlas`, `/docrag`… prefix. The
  gateway now serves one Swagger UI with a service picker: specs are fetched server-side
  (cached 60s, an unreachable service fails only its own entry), rewritten to edge paths,
  and declare the credentials the edge actually takes (bearer, `X-Tenant`, dev
  `X-User-Email`). On in dev; off in the production postures (`GATEWAY_DOCS_ENABLED`).
- **DocRAG front door accepts the key in either header.** Behind the gateway in the OIDC
  posture the user's token travels in `Authorization` and DocRAG's key in `X-API-Key`; the
  bearer was checked first and every signed-in request would have been refused.

- **New service: DocRAG (`services/docrag/`) — document → knowledge → cited answers.**
  Upload a PDF or XLSX
  (`POST /docrag/v1/documents` → 202); a background worker reconstructs it
  (OpenDataLoader + PyMuPDF, Sarvam Doc AI for scanned pages), chunks it with section
  paths, entities and page provenance, embeds it and adds it to the tenant's index. Then
  `POST /docrag/v1/query` answers with hybrid retrieval (vector + BM25, rank-fused),
  extractively or — with a Sarvam key — generatively, always with citations.
  * Per-tenant, persisted on a volume, reloaded on restart; an identical re-upload returns
    the existing document instead of duplicating it.
  * Gateway: `/docrag` prefix; every data route (upload, read, delete, query) needs
    `upload_remove_documents` — the documents are KYC/credit material.
  * Embedding model baked into the image (served offline, like STT); JRE included for
    OpenDataLoader. Compose, Helm subchart, CI and a dev console (`/docrag/v1/dev-ui`,
    off in prod posture).
  * Deployable as a separate service: no database or Register dependency;
    `deploy/compose/docker-compose.docrag.yml` (API key mandatory) or the subchart alone with
    its own ingress; optional `DOCRAG_CORS_ORIGINS`.
  * APIs: frozen contract `docs/openapi/docrag.openapi.json`; Postman
    `PRISM_DocRAG.postman_collection.json` (full flow with assertions, edge or standalone,
    synthetic sample PDF) and a DocRAG folder in the All-APIs collection (the generator now
    emits multipart upload bodies).
  * Provenance is per element: a PyMuPDF-fallback or Sarvam-recovered page is cited with
    the engine that actually produced it; retrieval keys on document id, not filename; a
    malformed Sarvam response degrades to local extraction with a warning.

- **The CP/CS screen opens on the NEXT version, instead of always 1.** A checklist is
  keyed on (lending, version), so a client that defaults to 1 lets the user fill in the
  whole form and only then answers `A CP/CS checklist v1 already exists — open a new
  version` (409). The plane knows the answer: `GET /v1/workflows/actions` now reads the
  line's existing checklists and serves the next version as the field's default. Fresh
  line → 1; after a return on v2 → 3.
  This is the same principle as the rest of the catalogue — anything the server can
  determine, it determines, rather than letting a client guess and be corrected.

- **Approving the CP/CS checklist left the line on `Sanctioned` with nothing explaining
  why.** Reaching `CP/CS Completed` needs TWO governance evidences —
  **`cp_cs_completion`** and **`executed_agreement`** — and approving the checklist filed
  neither. The approval succeeded, the stage did not move, and nothing on screen said what
  was outstanding.
  * **`cp_cs_completion` is now minted by the approval itself.** It is DERIVED from the
    approved checklist — the register verifies the citation and refuses one not backed by
    an approved, four-eyes checklist — so there is nothing for a human to type. Approving
    is the act; the evidence is its record. If the mint fails the response says the
    checklist IS approved and the evidence is not, so nobody re-approves hoping for a
    different outcome.
  * **New action: "Record the executed agreement"** on a Sanctioned line — the one part
    only a human can attest. Its **SHA-256 digest is mandatory**, because the register
    treats an executed agreement as governance evidence and governance evidence must be
    tamper-evident (verified against a live register: without a digest it answers 422).
  With both on file the stage moves to `CP/CS Completed`, and the register's refusal
  already names whichever is missing.

- **"Send for checking" reported success while the run died seconds later.** A CP/CS
  checklist is filed as **Completed**, and the register refuses a Completed checklist that
  leaves a required CP `Pending` — but that refusal happened inside the workflow, after the
  202 had already been read as success. The screen said sent; nothing reached the
  approver's queue. Fixed at both ends:
  * **A started run is watched briefly and reported honestly.** Every action that returns a
    `workflow_id` is now polled for a few seconds; a run that has already FAILED surfaces
    its failure text instead of a success message. A run still Running is the healthy case
    (parked awaiting its decision) and reports success as before.
  * **The checklist dialog blocks on the rules the register enforces** — a required CP left
    Pending, a waiver with no reason, a CS deferral with no reason or no date, a non-CP
    deferred as a CS — each named, before anything is sent. A **Satisfy by** date field
    appears when a condition is deferred.

- **"View" on a document did nothing.** With documents in object storage the register
  **redirects** to a presigned URL, and in compose that URL is `http://minio:9000/...` — a
  docker-internal host the browser cannot resolve, so the download died following the
  redirect. Compose now sets `REGISTER_S3_STREAM_THROUGH_API=true`, which serves the bytes
  through the API: the file downloads, and the browser still only ever talks to `:8443`.
  The UI also reports a failed download instead of leaving a button that appears to do
  nothing, and recognises a storage-reference response for what it is.

- **The two bespoke screens were rebuilding the request body themselves, and dropped the
  identity.** "Prepare CP/CS checklist" answered `requested_by: Field required` on its
  first real use. The generic action dialog gets `requested_by` from the catalogue — the
  plane fills it from the verified caller — but the CP/CS and handover screens POSTed
  directly and re-derived the body from their own props, so they inherited nothing.
  * Both now take the **action** rather than loose ids, and send through the same path as
    every other action: the screen contributes the part a flat form cannot express (the
    condition list, the document set) and the catalogue contributes the ids and the
    identity.
  * `action.body` is applied **last** in the merge, so a form value can never overwrite
    the subject id or the caller identity — checked directly: a payload carrying
    `requested_by: attacker@example.com` still sends the verified caller's address.
  A bespoke screen that re-derives what the catalogue already provides will always drift
  from it; the fix is structural rather than another field added by hand.

- **The CP/CS checklist and the Advaya handover package now have their own screens.**
  These were the two steps a server-described form could not carry — a checklist is a LIST
  of conditions each with evidence, and a handover package names a SET of executed
  documents — so they were listed, greyed, and honest about waiting. They are now built,
  and the catalogue names the screen for the client to open (`screen: "cpcs-checklist"` /
  `"handover-package"`) instead of refusing.
  * **CP/CS checklist**: repeating conditions with type (CP/CS), required/optional,
    status, evidence reference and reason; opens with the conditions almost every sanction
    carries; a waived condition must say why before it will send; the **Version** field
    starts at 1 and is raised when re-preparing after a return, because the register keys
    a checklist on (lending, version).
  * **Handover package**: picks the executed documents from the company's Data Register —
    which only became possible once documents actually reached the register — plus any
    reference not yet uploaded, the recipient and the delivery method.
  Both go to a DIFFERENT checker on Today; neither dialog offers to approve what it just
  filed. Still waiting for their own screens, and still saying so: lender and buyer
  updates (addressed by a row id from the run's internal state) and syndication
  allocation.

- **The maker Actions catalogue was written from endpoint NAMES, not their schemas.**
  "Send to credit committee" answered `requested_by: Field required; amount_cr: Extra
  inputs are not permitted` — and most of the other actions would have failed the same
  way. Rewritten against the generated OpenAPI, and pinned so it cannot drift again:
  * Every action's form now matches its endpoint: `deal-structuring` takes
    `credit_note_reference` / `product_type` / `rm` (no `amount_cr`), a credit-note
    revision takes `reference` / `sha256`, syndication and AM starts take their reference
    + digest, and so on.
  * **Identity is server-filled.** `requested_by` / `by` come from the verified caller,
    never from a form field — a text box asserting who you are is exactly what the
    approval routes refuse.
  * **Steps that need their own screen are offered, greyed, and say so.** The CP/CS
    checklist (a list of conditions with evidence), the handover package's document set,
    lender and buyer updates (addressed by a row id from the run's own state) and
    allocation cannot be expressed by a flat form. They now read *"This step needs the
    CP/CS checklist screen, which is not built yet — drive it from the API collection for
    now"* rather than shipping a JSON box that looks like a feature.
  * **A test walks the OpenAPI** and asserts every action sends nothing the endpoint
    rejects and covers everything it requires — or is gated behind a named screen.

- **Belt and braces on the phantom-row bug: a leftover local row can no longer be acted
  on.** The previous fix stops the optimistic insert being created, but a browser session
  that already held one kept using it — the drawer's "have I loaded this company's lines?"
  test was `byCode(code).length`, which a phantom satisfies, so it never fetched the real
  rows. Now:
  * `isRegisterId()` tells a register-issued UUID from a prototype-minted `L`+timestamp,
  * the drawer treats a company as loaded only when at least one row carries a real id,
    so a stale store self-heals on open,
  * and a stage change on a row without one is refused in the client with *"This row has
    not finished saving to the register yet — refresh the page and try again."* instead of
    spending a round trip to be told `uuid_parsing on path.obj_id`.

- **Changing a lending stage from the company drawer answered "One or more fields are
  invalid", while the same control in the grid worked.** The drawer reads a company's
  product lines out of the shared store, and the rows there had been minted by the
  Push-to-Deals dialog's optimistic local insert — `id: 'L' + Date.now()`. So the drawer
  PATCHed `/v1/lending/L1754…`, a path the register can only answer 422 to, and the
  message was about the path parameter, not the stage. Three fixes:
  * **The conversion no longer invents local rows on the platform.** The register creates
    the client, deal and product lines inside the conversion and the grids read them back
    with their real ids; a second local copy could only ever disagree. (Mock mode keeps
    the prototype's behaviour.)
  * **The lending and asset-monetisation lists are read-through caches**, as syndication
    and clients already were: fetched rows land in the store, and an optimistic local row
    for the same company is dropped once its register twin arrives. So `byCode` — what
    the drawer renders and addresses — is the register's row.
  * **`errText` now carries the field-level detail.** A register 422 puts a summary in
    `detail` and the actionable part in `errors[]`; only the summary was read, which is
    how "obj_id is not a valid UUID" reached the user as "One or more fields are invalid".
  Confirmed against a live register that the transition itself was never the problem:
  `PATCH /v1/lending/{id} {"stage":"Diligence"}` → **200**, and the governed jump to
  `Sanctioned` → 422 naming the allowed next stages.

- **Every document upload was refused: `422 missing body.file`, for a file that was
  definitely attached.** Both axios clients set `Content-Type: application/json` as a
  DEFAULT header — right for every JSON call, and wrong for exactly one thing. With the
  header pinned, axios stops generating the `multipart/form-data; boundary=…` value the
  browser would otherwise supply, so the register was handed a multipart body labelled
  JSON, parsed no parts, and reported the file as absent. The interceptors now drop the
  header when the body is `FormData` and let the browser set it, boundary and all.
  Reproduced against a live multipart endpoint both ways: pinned → `422 ["body","file"]
  Field required` (the exact error), dropped → `200` with the filename and byte count.

- **A converted deal could not be opened from the Deals grid.** Its GROUP CODE column was
  blank, and the row click passes that code to the company drawer — so clicking the row
  asked the drawer to open `''` and nothing happened. The deal was on the register,
  visible, and unreachable. Two causes, both fixed:
  * The row's code was read from `deal_no`, which a converted deal does not carry. The
    Deals grid's "Group Code" is the COMPANY's code, so the resolver now returns the
    entity's `code` alongside its name and fills both — as it already did for the tracker
    grids, which took the code from the deal rather than the company for the same reason.
  * Opened from Deals, the drawer rendered the group code where the company name belongs
    and showed no product lines: it reads them from the shared store, which is only warm
    for grids the user has already visited. It now fetches what is missing, once, on open.

- **A greyed control now says who it belongs to.** Row-edit was HIDDEN when the signed-in
  role could not perform it, so an AM RM looking at a lending line saw a control that did
  nothing and no way to tell a permission apart from a bug. The pencil is now rendered
  DISABLED with the reason on hover — *"This is done by Admin, Management, Credit Head,
  Deal Analyst."* — across Leads, Deals, Lending, Asset Monetisation and Clients, matching
  how the workflow Actions panel explains a step it cannot offer. The row still opens
  read-only on click. `docs/E2E_UI_WALKTHROUGH.md` now carries the edit-rights table.

- **The Data Register now actually stores documents.** The dialog wrote to browser
  memory and an audit line and made **no HTTP call of any kind** — the ticks, the progress
  bar and "Replace" all behaved normally while the register received nothing, anything
  over 400 KB was not even kept locally, and every file vanished on refresh. It now drives
  the register's own document plane:
  * **Upload** → `POST /v1/entities/{id}/documents/upload` (multipart, so the BYTES are
    stored), keyed by the checklist's section and slot — the same coordinates
    `/v1/entities/{id}/data-register` reports completeness against.
  * **View** → `GET /v1/documents/{id}/content`, byte for byte.
  * **Verify** → `POST /v1/documents/{id}/validate`, the second pair of eyes. The register
    refuses a verification by whoever uploaded the file, and that refusal is SHOWN, not
    swallowed: four-eyes is the control, and a user who hits it should be told what it is.
    A status chip reads `On File` / `Verified` / `Rejected`.
  * A company with no register record says so, and uploads stay session-only until it has
    one; mock mode keeps the prototype's behaviour exactly.
  Verified against a live register (upload 201 → list → content → self-verify 422 →
  checker verify 200) and pinned by a register-side test that drives the same four calls.
  Still outstanding: document **expiry** is not surfaced, and **Replace** uploads into the
  slot rather than going through the register's replace route, so no `Superseded` chain is
  built.

- **The maker's half of the governance chain is now in the UI.** The approver's half has
  always been server-described — `/v1/workflows/pending` hands back the verbs and Today
  renders whatever it is given — but nothing described what the MAKER could do, so
  starting a committee run, preparing a checklist, submitting a handover or attesting an
  Advaya confirmation lived only in Postman.
  * **New `GET /v1/workflows/actions?subject_type=&subject_id=`** on the orchestrator.
    Given a lending / syndication / asset-monetisation line it answers what this caller
    may do right now — label, method, URL, the form to collect, and the ids pre-filled —
    for the whole catalogue: committee run, revised credit note, resubmit, CP/CS
    preparation, handover prepare + submit, Advaya attestation, and the syndication and
    AM signals. Roles come from Access and it **fails closed** (503) rather than
    answering "nothing available" when they cannot be resolved.
  * **Unavailable steps are returned too, with the reason.** "Available once the committee
    has sanctioned this facility" teaches the sequence; a hidden button teaches nothing.
    The gates are role → stage → run-state, in that order, and the reason names the one
    that stopped you.
  * **ATLAS renders it blind.** An `Actions` panel on each product line in the company
    drawer, and one generic dialog built from the form the plane sends — so a new workflow
    step is a catalogue entry on the orchestrator and *no UI change at all*. The
    sequencing rules live in one place, next to the workflows that enforce them; a client
    keeping its own copy is exactly how the stage dropdown came to offer four stages the
    register would always refuse.
  Still Postman-only, and next in line: the CP/CS checklist grid and handover package
  assembly (both need bespoke screens), and document upload.

- **Lending stage changes from the UI were cosmetic.** The Stage dropdown PATCHed
  `/v1/lending/{id}/stage` — **a route the register does not have** — fire-and-forget, then
  moved the row on screen regardless. Every stage change made in the browser advanced the
  grid and left the database untouched, with the 404 going no further than a console
  warning. It now PATCHes `/v1/lending/{id}`, is **awaited**, and updates the row only
  once the register has accepted it; a refusal appears in a warning strip. The governed
  stages (`Sanctioned`, `CP/CS Completed`, `Ready for Disbursement`, `Disbursed`) are
  refused by design — they are written by the workflows that carry their approval — and
  the page now says so instead of pretending the move worked.

- **`docs/E2E_UI_WALKTHROUGH.md`** — how far a deal can be driven from the browser alone,
  with verbatim labels and the API behind each click, and an explicit register of the
  steps that have **no UI at all** (committee run, CP/CS preparation, handover submission,
  Advaya attestation, the syndication and AM workflow planes, documents, financials,
  covenants, EWS, deal closure, notifications, evidence). Also lists four more UI writes
  aimed at non-existent routes. Ends with the recommended mixed run: Postman to raise,
  browser to decide, covering every approval gate with a return round-trip.

- **Push to Deals: "Client could not be created — one or more fields are invalid."**
  The conversion pre-flight builds the client from the dialog's fields when the lead has
  no company linked. It sent **`industry_type`**; the register's field is **`toi`**, and
  `EntityCreate` forbids extras — so every genuinely-new company was refused 422 the
  moment it reached the create branch. Three fixes:
  * The body uses `toi`. Verified against the real register: the exact body the
    orchestrator sends now returns 201.
  * **The error says which field.** A register 422 puts "One or more fields are invalid."
    in `detail` and the useful part — the field and the reason — in `errors[]`. Only
    `detail` was being read, so a precise complaint arrived as a shrug. Upstream refusals
    now carry the field list through to the caller.
  * **A search that did not RUN no longer reads as "no such client".** If the client
    master cannot be searched the pre-flight returns 503 instead of falling through to
    the create branch, which would have put a second copy of the company on the register
    — the exact thing the canonical match exists to prevent.
  The test fake for this path accepted any field, which is how the wrong name shipped; it
  now rejects extras the way the real schema does, and a register-side test pins
  `EntityCreate`'s field names against the list the orchestrator's tests carry.

- **An RM could not see the lead she had just created.** The register scoped the list
  correctly and returned it; ATLAS then re-filtered that answer a SECOND time,
  client-side, keeping only rows whose `rm` field string-matched the signed-in user's
  display name. Any other spelling — the person's full name, a different RM named on the
  row, a lead created on someone else's behalf — and the row was dropped after the
  register had granted it. An Admin saw it because Admins skip the filter entirely.
  The client-side pass is now MOCK-MODE ONLY, on Leads, Deals, Lending and Asset
  Monetisation alike. The register's rule is both authoritative and much wider: a row is
  yours through an assignment, through any line of the same company, **because you
  created it**, because it belongs to someone who reports to you, or because you are the
  vertical Head of an unassigned line. A register-side test pins it — a BDRM lists a lead
  they created even when its `rm` names someone else, and another BDRM still does not
  see it.

- **"Already on the register as DEF-312035" — for a company the register did not hold.**
  Add-client checked for duplicates against the BROWSER's client cache instead of the
  register. That cache is never pruned when a row leaves the register (recreating the
  database left it citing a Group Code that no longer existed) and it ships pre-loaded
  with the prototype's sample companies, so a fresh deployment would refuse those names
  outright for companies it had never held. The check now asks the register —
  `GET /v1/entities?q=<name>`, matched on the normalised name so "Pvt Ltd" and "Private
  Limited" are one company. A search that cannot run no longer blocks onboarding: the
  register's own unique constraint is the real guard and its 409 lands in the dialog.
  Push-to-Deals resolves the existing Group Code the same way, so the code it shows is
  one the register actually has.

- **The Clients grid showed one company when the register held two.** `GET /v1/entities`
  was called with `limit=1` — a constant that should have been the page size and had been
  set to 1 — and the single page it returned was taken for the whole register. The row
  was in the database and in the audit trail, and simply never reached the screen.
  Fixed as a class, not a constant:
  * A shared `listAll()` in `api/http.ts` FOLLOWS `next_cursor` until the endpoint is
    exhausted, pages at the register's own `max_page_size` (200), stops at a 5,000-row
    ceiling and `console.warn`s if that ceiling truncated anything — a short list never
    passes for a complete one.
  * Every "read all of it" call now goes through it: entities, people, counterparties,
    deals, syndication and asset-monetisation. Four of those asked for exactly 200 rows
    and would have silently dropped the 201st.
  * `GET /v1/people?limit=500` was a **422** — the register caps `limit` at 200, so
    asking for more fails the request rather than returning more. That call is the one
    the RM/Analyst dropdowns depend on, so it now pages properly.
  * A register-side test walks `/v1/entities` with `limit=1` and asserts the cursor
    reaches every row without repeats or running away.

- **Every dropdown now comes from the database, and the reference lists match ATLAS
  Forms & Validations v2.1.** The `ref_values` table and `GET /v1/ref` existed, but
  nothing called them — ATLAS read its dropdowns straight out of the bundled seed JSON,
  so a vocabulary was only ever as correct as the last browser build. Fixed on both
  sides:
  * ATLAS calls `GET /v1/ref` once per signed-in session and merges the answer into the
    store every `<SelectFld>` already reads — no dialog changed. Fail-soft: an
    unreachable register keeps the seeded lists rather than leaving forms unfillable.
  * `REF_VALUES` aligned with v2.1, including the fixes that sheet calls out — **Tenor**
    (`3-36m`/`12-36m` overlapped; now `<12m, 12-24m, 24-36m, 36-60m, >60m`), **Line of
    Lending** (dropped the combined "Referral, Syndication" third value), **Counterparty
    Type** split into **Lender Type** / **Investor Type** (the union stays for the
    counterparties table), **Pending With** expanded to the parties a file really waits
    on (Credit Committee, Legal, CFO, the four assignment roles), **Source** → `BDRM`,
    **Employee.Role** = the ten-role RBAC catalogue, plus a **Vistaar Journey** category.
  * **Person names are no longer reference data.** v2.1 is explicit — *"Employees table
    drives role-based lists… Do NOT hardcode names in the frontend."* The seeded `RM` /
    `Analyst` name lists are gone; `/v1/ref` derives `BDRM`, `Deal Analyst`, `Syn RM`,
    `AM RM` (and the legacy `RM`/`Analyst` keys) LIVE from `people`, active rows only,
    `value` = the short handle the trackers store, `label` = the full name.
  * **Seeding reconciles instead of only adding.** It was add-only, so a deployment that
    had already stored a wrong value kept serving it forever next to the fix. Re-seeding
    now adds, re-orders, retires departed values (`is_active = false` — never deleted, so
    existing rows stay readable) and revives returning ones; categories an operator added
    by hand are left alone. Run `python -m app.seed.bootstrap` after deploying.
  * Two deliberate divergences from the sheet, both documented in `refdata.py`: **Lending
    Stage** keeps PRISM's enforced credit pipeline (`Sanctioned → CP/CS Completed →
    Ready for Disbursement → Disbursed`) rather than the sheet's "Documentation", and
    **Entity Lifecycle** keeps the values already written to customer data.
  Mapping and per-category usage: `docs/ATLAS_TAB_DB_API_MAP.md` ▸ "Reference lists".

- **A conversion no longer hangs at "Applying": the RM roster the UI offers is now the
  roster the register validates against, and a refusal fails fast.** An approved lead
  conversion sat RUNNING for 17 minutes doing nothing visible. The worker was re-sending
  the same rejected write every few seconds: `Unknown rm 'Shubh' — not a person on
  record` (HTTP 422). Three separate faults, all fixed:
  * **The person WAS on record.** The roster keeps two names — the short handle the
    whole platform addresses people by (`people.name` = "Shubh", what every lead, deal
    and tracker stores in `rm`/`analyst`) and the full name (`people.full_name` =
    "Shubh Dave"). `POST /v1/leads/{id}/convert` checked `full_name` ONLY, so it
    refused a name that came from its own directory. It now accepts either name, and
    ignores case and surrounding space.
  * **The dropdowns were prototype data.** "BDRM" and "Allot analyst" were filled from
    the bundled seed JSON, so the UI offered names that existed only in the browser and
    the mismatch only surfaced at conversion — after approval. ATLAS now reads the
    register's own roster (`GET /v1/people`) on sign-in and drives both lists from it;
    the hard-coded default BDRM is gone. Fail-soft: an unreachable register keeps the
    seeded lists rather than emptying every select.
  * **The retry policy treated a refusal as an outage.** Post-decision activities run
    under an intentionally UNBOUNDED retry so an accepted decision is never dropped
    while the register is down. But a 422/404/403/409 is a final answer — it reads the
    same on the ten-thousandth attempt. Both retry policies now name those as
    non-retryable, so the run FAILS with the message (and `GET /v1/workflows/{id}`
    surfaces it) instead of looking hung. 5xx, timeouts and version conflicts keep
    every retry they had.

- **Push to Deals now keeps its promise: "one save — client + deal + product rows".**
  The dialog collects the CLIENT (segment, state, climate lens, industry, about) but
  wrote it only to the browser's local store; the register never saw a company, so a
  UI-added lead had no `entity_id` and its conversion died 0.5 s in (a deal must belong
  to a company). Now the conversion PRE-FLIGHT settles the company the same way a VOX
  capture does — canonical name match against the client master ("Pvt Ltd" ==
  "Private Limited") → link it, or CREATE it from the dialog's fields
  (`register_status: Pipeline`) → then link the lead — and only then starts the run.
  Both writes go through the register AS THE HUMAN, so creating a client still needs
  their authority. The UI sends those fields (`company_name`, `sector`, `lens`,
  `state`, `industry`, `about`); they are consumed by the pre-flight and never travel
  into workflow history. A lead with NO company name anywhere is still refused — with
  the remedy in the message.

- **"Pending approval" that was really a dead run: conversions are now refused at
  the door, and a FAILED run says WHY.** Pushing a UI-created lead to deals answered
  `status: "pending approval"` — then the run FAILED 0.5 s later and never reached any
  approver's queue, because a lead with no `entity_id` cannot become a deal (the
  workflow raises non-retryably on its first step). Two fixes:
  * `POST /v1/workflows/lead-conversions` PRE-FLIGHTS the lead: no company linked →
    **422** naming the lead and the remedy ("link the lead to a client first, then push
    it to deals"); already Converted → **409**; missing lead → **404**. The caller
    learns at request time instead of hunting a dead workflow.
  * `GET /v1/workflows/{id}` now returns a **`failure`** field for FAILED / TIMED_OUT /
    TERMINATED runs, unwrapping the cause chain — a bare "FAILED" was a dead end for
    the person who raised the request.
  (Note for the UI: leads added through the Add-lead form carry no company; VOX
  captures do. Link the company before pushing to deals.)

- **The approver now gets the WHOLE triad everywhere — pending items offered only
  `approve_url`.** A checker queue that hands back one verb reads as "approve or
  ignore", which is not the governance the platform enforces. Fixed end to end:
  * **Orchestrator**: the missing `return` passthroughs exist —
    `POST /v1/workflows/cpcs-checklists/{id}/return` and
    `POST /v1/workflows/advaya-handover/{lending_id}/return` (checker authority,
    reasons mandatory), so a client never needs the register's internal lane.
  * **`GET /v1/workflows/pending`** returns `approve_url` + `return_url` +
    `reject_url` on the checker queues, and every parked run additionally advertises
    its return lane (`control_url`, `{action:"return"}`) — clients render the three
    buttons without knowing any routing rule.
  * **UI**: the Today queue was dropping most of the approver's work — it filtered to
    items with a `decision_url` (hiding lead conversions) and to rows with a
    `workflow_id` (hiding the ENTIRE CP/CS + handover checker queue, whose wait is a
    register row). Both fixed; each row now renders Approve · **Return** · Reject,
    the dialog is three-way with per-verb copy and a mandatory note on
    return/reject, and `decide()` speaks each lane's body shape.
  * **New `docs/STAGES_AND_APPROVALS.md`** — which stages the platform moves
    (governed: Sanctioned, CP/CS Completed, Disbursed, deal closure) versus which the
    user sets (operational: Data Awaited, Diligence, Note Circulated, …), why an
    out-of-order hand edit is refused, and the complete maker → checker → return →
    amend → approve loop as it runs FROM THE UI.

- **The MANUAL Advaya attestation lane — finish the flow in PRISM on Advaya's
  behalf, production-grade.** Until the real API integration is live, Advaya
  confirms offline (letter / UTR / email); an authorised human now records that in
  PRISM on their OWN identity via `POST /v1/lending/{id}/advaya-events`
  `{event: accepted|rejected|disbursed, reference, note?, amount_cr?, disbursed_on?}`:
  * **Human lane** — OIDC-verified caller through the gateway; a service key is
    refused (machines keep the `/v1/internal/…` lane). The write is attributed to
    the person.
  * **Authority-gated + scoped** — the handover-approval authority (Credit Head /
    Management / Admin), company-scope enforced.
  * **Artefact-cited** — `reference` (Advaya's letter no. / UTR / ack id) is
    MANDATORY, becomes the package's `advaya_reference` / the tranche ref, and keys
    idempotency (re-sending the same reference replays, never duplicates).
  * **Same machinery** — the attestation drives the exact machine-lane code
    (`apply_handoff` / `apply_tranche`, now shared): digest taken from PRISM's own
    submitted package (a human never types a hash), same single-winner settlement,
    ceilings, actuals and the stage move to Disbursed. Rows, stage_history and
    audit entries carry `source: manual-attestation`. When the real integration
    goes live, disable this one route — nothing else changes.
  E2E folders 08/08b now demonstrate THIS lane (the checker attests rejection →
  acceptance → two UTR-cited tranches); the machine lane remains in All-APIs (316
  requests) for the future integration. New register tests cover the full manual
  boundary, the guards (authority, mandatory reference/amount, pre-acceptance
  refusal, contradictory attestation) and the service-key refusal.

- **Every Postman request now goes through the ONE door — `https://<host>:8443` —
  nothing internal.** Two lanes still defaulted to direct service ports: the Dex
  sign-in (`dexUrl` → `:5556`) and the MACHINE lane (`registerDirectUrl` → `:8000`
  for Advaya's boundary calls, the document/covenant sweeps and the notifier). The
  edge gains `location /machine/v1/internal/` → the register's service-key-gated
  internal routes (scoped to `/v1/internal/` ONLY — human CRUD stays gateway-only;
  request-time DNS like `/dex/`), and every environment default is now
  edge-relative: `dexUrl = https://<host>:8443` (the edge already proxies `/dex/`),
  `registerDirectUrl = {{baseUrl}}/machine` (derived, so any host works),
  `accessUrl`/`orchestratorDirectUrl` likewise. Verified: **zero** internal-port
  defaults remain across all environments, and every collection request builds on
  those variables. Redeploy note: rebuild/restart `nginx` and re-import the
  regenerated environments.

- **The E2E collection is now THE one finalized end-to-end run: entry GATES +
  runbook.** Folders 06/07/08 open with a GATE request that reads the lending line
  and fails fast with "complete folder N first — current stage: X" when a
  predecessor wasn't finished — the mis-ordered-run 422s ("may not move
  'Note Circulated' → 'CP/CS Completed'") now stop at request one with
  instructions instead of deep inside a folder (142 → 145 requests). New
  **`docs/E2E_RUNBOOK.md`**: how to run the whole journey in Collection Runner,
  the full human-gate matrix (who approves/returns/rejects at every stage across
  lending, syndication, asset monetisation, documents, waivers, closure), the
  resume matrix for every failure symptom, and the state each folder leaves behind.

- **Folder 06's committee RETURN 500'd: `decision varchar(20)` vs
  "ReturnedForInformation" (22 chars).** The register's traceback named it —
  `StringDataRightTruncationError` inserting the control record. Approved /
  Rejected / Cancelled / Resubmitted all fit under 20, so nothing failed until the
  first real RETURN. `workflow_decisions.decision` (and the outbox's) are now
  **varchar(40)** in the model and the baseline, and the control-record test
  deliberately writes the longest outcome so this can never regress.
  **Existing databases need a one-time widen** (no rebuild required — the running
  register works the moment the column is wider):
  `docker exec -it <postgres> psql -U register -d register -c
  "ALTER TABLE workflow_decisions ALTER COLUMN decision TYPE varchar(40);
   ALTER TABLE workflow_decision_outbox ALTER COLUMN decision TYPE varchar(40);"`
  Then simply re-send the folder-06 control request — the run is still parked.

- **FI Master wired to the real counterparty master + page-detail API maps.** The
  sub-tab's real-mode list returned unmapped wire rows and its writes went to routes
  that never existed (`POST /fi`, `PATCH /fi/{array-index}`). Now: entering the
  sub-tab hydrates the lender master from `GET /v1/counterparties` and the
  syndication book (the engagement columns are DERIVED from lender rows — no stored
  rollup); Add bank/FI → `POST /v1/counterparties`; inline edits →
  `PATCH /v1/counterparties/{id}` with proper column names
  (`type→counterparty_type`, `preferredSectors→sectors`, `inactive→is_active`
  inverted). An empty FI Master on a fresh system is genuine — nothing seeds it.
  `docs/ATLAS_TAB_DB_API_MAP.md` gains **per-action → API call tables** for the
  Platform Deals views and FI Master (every click mapped to its endpoint and the
  UI-key→column translations).

- **VOX capture no longer dies on "Scoped access: this entity is not in your
  scope" (regression fix).** The company-name backfill added for the "(unknown)"
  lead read the entity AS THE CAPTURING RM — but a scoped RM's visibility over a
  company usually *begins* with the very lead being created, so the read 403'd and
  failed the whole run (folder 03 against an admin-created entity). The lookup now
  runs on the SERVICE lane (caller's tenant, no delegated identity — it only
  denormalises a display name) and is fail-soft: a refused or missing entity lands
  the lead with "(unknown)" instead of killing the capture.

- **The Syndication tab now runs on REAL register data — the last prototype-wired
  tab.** Its three views (Chase list / Matrix / Register-by-bank) read the bundled
  demo store and addressed writes by mock client codes (`POST
  /v1/syndication/MIRGREEN/lenders` → refused; the matrix showed demo companies
  beside real tabs). Now:
  * **Register**: new `PATCH /v1/syndication/{id}/lenders/{lender_id}` — the human
    lane for the chase board (status ladder, dates, note). Parent-scoped exactly
    like adding a lender; wrong parent → 404; `status_history` appended
    server-side; the FLAT lender update stays disabled (scope-bypass surface).
  * **UI**: on entering the tab the local store HYDRATES from `GET /v1/syndication`
    (lenders come embedded — one call), with deal numbers + company names joined
    via the name resolver, so all three views render real mandates. Writes now
    address real UUIDs: add lender → nested POST; advance status → the new nested
    PATCH; log chase / response → a nested INTERACTION with direction
    outbound/inbound (the register rolls `chased_date`/`response_date` onto the
    lender row itself); row edits → `PATCH /v1/syndication/{id}` with proper column
    names. Lender column reorder is a per-browser display preference (no more
    phantom calls to routes that never existed). Mock mode is unchanged.
  Note on the 401 in the report: that request carried a stale/expired sign-in token
  (Dex id-tokens live 24 h; the UI keeps the page but refuses writes) — sign in
  again. The wrong-shaped URL it was sent to is what this entry fixes.

- **A VOM/dev-ui-approved NEW lead now creates and links its ENTITY.** The direct
  writer path (the `LD-V##` leads from the VocX dev-ui / mobile commit) posted the
  lead with only the company *text* — no entity row, `entity_id` NULL — so the
  company never appeared in Masters ▸ Clients, had no dossier/company drawer, and
  the `entities` table stayed empty (user-reported: lead `LD-V01 Sunrise Green
  Power` present, "no entry in entity"). `RegisterWriter.create_lead` now resolves
  the company canonically (same suffix-stripping rules as the VOX workflow, so both
  paths land on the SAME entity) and creates it when genuinely new
  (`register_status: Pipeline`, idempotency-keyed on the capture), linking
  `entity_id` on the lead. Fail-soft: a refused lookup/create still lands the lead
  (entity-less, as before) rather than losing the capture. Repair for an existing
  orphan lead: create the client in Masters, then `PATCH /v1/leads/{id}
  {"entity_id": "<uuid>"}` — or delete the test lead and re-approve after rebuild.

- **The intermittent VOX 502 ROOT CAUSE, from the register traceback: the literal
  string "null" as `entity_id`.** `asyncpg.DataError: invalid UUID 'null'` on the
  leads list — a failed folder-02 capture had stored the missing response id as the
  string `"null"` (what `pm.environment.set` writes for an undefined value), which is
  TRUTHY, so it passed every `if (id)` check, entered the workflow as a real entity
  id, and broke the register's UUID bind on every retry. "Random" because it only
  bites runs where the folder-02 capture failed. Fixed at all three layers:
  * **Register** — `_coerce_filter` no longer passes an un-castable filter value
    through to the driver (an opaque 500): a malformed UUID/integer/number for a
    typed filter column is refused as **422** naming the filter
    (`Invalid value 'null' for filter 'entity_id' — a UUID is required.`).
  * **Orchestrator** — `VoxTouchpointIn.entity_id`/`assigned_rm_id` and
    `LeadConversionIn.lead_id`/`rm_id`/`analyst_id` must parse as UUIDs (empty →
    None): `"null"`, `"undefined"`, `"{{entityId}}"` are refused **422 at the door**
    ("was a client variable unset?") — a run that would fail can no longer start.
  * **E2E collection** — `cap()` never stores a missing capture (it UNSETS the
    variable and fails that request's test loudly, naming the missing field),
    `guard()` also rejects the `"null"`/`"undefined"` strings, and folder 03's VOX
    capture guards `entityId` in its pre-request script.

- **Intermittent VOX 502 ("workflow_run_failed <- ServerError HTTP 500") hardened
  against.** The failure signature — the `?wait=true` call dying after ~16 s — is the
  old retry budget exactly: the register client did NOT retry 500s (only 429/502/503/
  504), so each activity attempt failed instantly, and the Temporal policy's 5 attempts
  with 1+2+4+8 s backoff gave up after ~15 s. Any Register blip lasting longer than
  that (a Postgres restart, a connection-pool flush, an OOM'd container coming back)
  killed the capture. Now: (1) the client retries 500s under the same idempotent-write
  gate (replays carry the Idempotency-Key, so they can never duplicate), and (2) the
  activity retry budget is 8 attempts ≈ a 90-second window. A `?wait=true` caller rides
  through the blip (slower response, completed run) instead of getting a 502. The root
  blip itself is environmental — grep the register log for the failing run's id to see
  the actual traceback (`docker compose logs register | grep -B5 -A30 <workflow-id>`)
  and check `docker inspect --format '{{.RestartCount}}' <postgres-container>`.

- **Real data now renders with real names — four display gaps closed.** After the
  first full E2E run the grids showed the journey but not the joins:
  * **Lead company "(unknown)" (backend).** A VOX capture carrying `entity_id` but no
    `company_name` (exactly what E2E folder 03 sends) wrote the literal placeholder
    into `leads.company`. `create_lead` now backfills the name from the entity's
    `legal_name`/`display_name`; only a capture with neither name nor resolvable
    entity still gets "(unknown)". Existing rows keep their stored value — fix an old
    lead with `PATCH /v1/leads/{id} {"company": "…"}` (or re-run the capture).
  * **VOX touchpoints missing from the lead drawer's INTERACTIONS (backend).**
    `log_touchpoint` logged the interaction with subject *Entity*, but the drawer
    reads the LEAD timeline (`GET /v1/leads/{id}/interactions`, which filters
    `subject_type = "Lead"`). It now logs against the lead whenever the run linked
    one — the register still derives `entity_id` from the subject, so the entity
    360° timeline aggregates it exactly as before, and the register additionally
    rolls `last_interaction_date`/`next_action` onto the lead server-side.
    Interactions already written stay entity-level (visible on the company drawer
    and `/v1/entities/{id}/dossier`, just not in the lead drawer).
  * **Deals / Lending / Asset-Mon COMPANY + GROUP CODE columns blank (UI).** The wire
    rows are normalised (a deal carries `entity_id`, a tracker row `deal_id` — no
    denormalised names), but the grids bound to `company`/`deal_no` fields that never
    arrive. New `services/nameResolver.ts` fetches two small lookup maps (entities,
    deals; 60s cache, fail-soft) and joins the names/deal numbers client-side in the
    three list services.
  * **Asset-Monetisation summary tiles showed MOCK aggregates over a real grid (UI).**
    `assetMonService.summary()` always computed from the bundled demo store ("18 live
    mandates · ₹3,321 Cr" beside one real row). It now computes the same tiles from
    the real register rows on platform builds; mock mode keeps the demo store.
  Rebuild `ui` to pick up the frontend part: `docker compose build ui && up -d ui`.

- **The approver triad is now uniform: every human gate offers approve / return /
  reject.** Return = "amend and come back" (loop continues, reasons mandatory, next
  version); Reject = "this should not proceed" (terminal, note mandatory); only
  Approve advances anything. What changed:
  * **CP/CS checklist + handover package gain the terminal REJECT** (register:
    `POST …/cpcs-checklists/{id}/reject`, `POST …/handover-packages/{lending_id}/reject`;
    orchestrator passthroughs with checker-role checks). Maker≠checker enforced; only
    a maker-finished version can be rejected; a rejected version leaves the checker
    queue permanently; a revival is a fresh version/cycle — approve can never
    resurrect a rejected attempt.
  * **The parked workflows' RETURN verb is now first-class end-to-end**: run-control
    (`control {action: return|resubmit|cancel}`, initiator or approver) already
    parked/relaunched runs — it now also NOTIFIES: return/cancel → the requester,
    resubmit → the approver list (`WORKFLOWS_APPROVER_NOTIFY`), so the loop is never
    silent in either direction.
  * **E2E collection** demonstrates the full triad: folder 06 committee RETURNS →
    maker revises the credit note v2 → RESUBMITS → approval; folder 07 ends with a
    v3 checklist REJECTED terminally; folder 08 opens with the checker REJECTING the
    first package attempt → re-prepare → approve (135 → 142 requests).

- **The ATLAS UI is now its own Docker image, behind :8443.** `deploy/ui/Dockerfile`
  bakes the folder's contents (SPA build or single-file prototype as `index.html`)
  into an nginx; a new compose `ui` service runs it with NO host port, and the edge
  proxies `/ui/` to it — same one-origin posture as every API. Update = replace the
  files, `docker compose build ui && up -d ui` (the previous live-mount is replaced
  by the image so the UI is a versionable, CI-shippable artifact). Also corrected
  the stale port-map header comment: ATLAS/PULSE/VocX/Orchestrator publish no host
  ports — they are reachable only via `https://<host>:8443/{atlas,pulse,vocx,orchestrator}`.

- **The CHECKER now finds CP/CS checklists and handover packages — the last silent
  waits.** Their prepare-workflows complete immediately (the wait lives as a Prepared
  REGISTER row, not a parked run), so they were invisible to the Today list and no
  notification fired. Now:
  * `GET /v1/internal/cpcs-checklists` and `GET /v1/internal/handover-packages` — the
    checker queues (checklists: `?status=Completed`, the maker-finished state;
    packages: `?status=Prepared`), filterable, newest first, both lanes.
  * `GET /orchestrator/v1/workflows/pending` merges those queues as kinds
    `cpcs-checklist` / `advaya-handover` (register-sourced rows with checklist/package
    ids and ready-made orchestrator approve URLs; role-scoped to Credit Head /
    Management / Admin). The Temporal listing for the handover prepare-workflow was
    dropped — it never parked, so it never truthfully listed.
  * Orchestrator-lane prepares emit `awaiting_checker_approval` to
    `WORKFLOWS_APPROVER_NOTIFY` (fallback: the requester) — in-app notification when
    notifications are enabled. Register-lane prepares rely on the queue (the register
    holds no approver config, by design). Input contracts bump to schema_version 2.

- **Activity & Today parity — the v19 Activity tab and Today triage now render from
  the backend alone.** Four pieces:
  * **Audit rows carry values and a label.** Every update's `changes` now includes
    `values` (before→after per changed field — "Data Awaited → Diligence" straight
    from the row) and `label` (the row's natural key: `PIONEER`, `L-0001`), on create/
    delete/restore too. Size-bounded, jsonb-only — no schema change, old rows stay
    valid.
  * **`GET /v1/audit` grows filters**: `actor`, `action`, `since`, `until` (with the
    existing resource filters) so the Activity screen's chips and filters are
    server-backed. Still Admin-only.
  * **`POST /v1/session-events`** (`{"event": "signin"|"signout"}`): the UI calls it
    once after login; it writes the caller's own audited session row — the source for
    the "Signed in to ATLAS" category, which otherwise has none (tokens are issued at
    the IdP, invisible to PRISM).
  * **`GET /atlas/v1/today` now serves the BN-02 red/amber triage**:
    `stage_bottlenecks.{red,amber}` (lending lines stuck in a working stage —
    `days_in_stage` from `stage_updated_at`; Disbursed/Rejected/On Hold excluded) and
    `attention_counts` for the headline. Thresholds:
    `ATLAS_STAGE_AMBER_DAYS`/`ATLAS_STAGE_RED_DAYS` (14/30 default; Helm
    `atlas.stageAmberDays/stageRedDays`; per-request override via query).
  UI mapping documented in docs/UI_INTEGRATION_GUIDE.md §3.14.

- **The ATLAS UI is now hosted at the edge, and cross-origin browsers are supported.**
  Drop the SPA build (or the single-file prototype as `index.html`) into `deploy/ui/`
  and NGINX serves it at `https://<host>:8443/ui/` (`/` redirects; deep links fall
  back to index.html; live-mounted, no restart). Because the UI and every API share
  that one origin, browser calls need NO CORS from any machine — the production
  shape. For a UI hosted on a *different* origin (separate host, localhost dev
  server), the gateway gains `GATEWAY_CORS_ORIGINS` (comma-separated origins; Helm
  `gateway.corsOrigins`; off by default): preflights + response grants at the single
  trust boundary, `allow_credentials` deliberately off (auth is a bearer header,
  never a cookie — an allowed origin still needs a valid token per request).
  Google sign-in is covered either way via the existing multi-issuer support
  (`GATEWAY_OIDC_ISSUERS` / `WORKFLOWS_OIDC_ISSUERS` + `ALLOWED_DOMAINS`); the setup
  — including Google's Authorized JavaScript origins — is documented in
  `deploy/ui/README.md`.

- **The approver's Today list: `GET /orchestrator/v1/workflows/pending`.** One call
  returns EVERY run in the tenant currently parked on an approval — all leads'
  conversions, committee decisions, syndication/AM decisions, handover checker
  approvals — oldest first, each with subject, requester, waiting stage and the
  same ready-made action URLs as the per-subject lookup. Backed by Temporal's
  BUILT-IN visibility attributes (WorkflowType + ExecutionStatus), so it needs no
  custom search-attribute registration. Mid-flight runs (still circulating a
  note/IM) are excluded; production posture scopes the list to the verticals the
  caller holds an approver role for (RM → empty; Credit Head → committee +
  handover; Management → all). Optional `kind=` filter.

- **Workflow discovery: `GET /orchestrator/v1/workflows?kind=…&subject_id=…`.** The
  production-grade way for a UI to re-find a run after the start response is gone:
  given a business subject ("this lead's conversion"), the orchestrator returns every
  attempt newest-first — the id-construction (`{prefix}-{tenantSlug}-{subject}`) and
  retry-suffix (`-r2, -r3, …`) rules now live server-side only — each with live
  status/stage and ready-made `status_url` + `approve_url`/`reject_url` (or
  `decision_url`). `current` = the attempt a decision can still land on; no runs is
  an empty 200, not a 404. Same read protection as the per-run status route
  (initiator or approver role). Kinds: lead-conversion, lead-qualification,
  deal-structuring, document-collection, syndication, asset-monetisation,
  advaya-handover, ews-case.

- **`lead_no` is auto-assigned when omitted.** Creating a lead without a `lead_no`
  now mints the tenant's next free `L-0001, L-0002, …` instead of leaving the field
  empty — so back-to-back creates from the UI can simply omit it and never hit the
  `leads_tenant_lead_no` 409. Explicit numbers still pass through verbatim (and still
  409 loudly on reuse — the natural key stays protected); the generator skips past any
  number already taken, including on soft-deleted rows, and concurrent creates are
  serialized by a transaction-scoped advisory lock so two requests can never mint the
  same number. No schema change — this is create-path behaviour only.

- **Approvers are now told when a run parks awaiting their decision.** Until now the
  four governance parks (lead conversion, committee/deal structuring, syndication
  mandate, asset-monetisation closure) waited silently — SLA reminders went only to
  the requester, so the "create a committee-review task" step of the journey had no
  notification leg. Each park now emits an `awaiting_*_decision` operational event
  (log + ops webhook + durable in-app notification when notifications are enabled)
  addressed to the deployment's approver list — `WORKFLOWS_APPROVER_NOTIFY`
  (comma-separated emails; Helm `foundation.approverNotify`), read by the
  orchestrator and threaded into each run's input (workers never read settings).
  Empty list = the requester is notified, so a park is never silent. The parked,
  queryable run itself remains the work item — PRISM deliberately has no separate
  task table. Input contracts bump to `schema_version: 2` (old histories replay
  fine; the new field defaults to empty).

- **Entity lifecycle = the Vistaar journey (the parked vocabulary decision, settled).**
  The prototype's Lifecycle dropdown answers the open question from the v19 cross-check:
  the vocabulary is `Prospect → Onboarded → Active → Serviced → Vistaar — Expansion →
  Dormant`. It lands as its OWN field — `entities.lifecycle` (+ schemas, baseline DDL,
  refdata "Entity Lifecycle") — because it is the client RELATIONSHIP journey, distinct
  from `register_status` (the origination marker: Pipeline / Sanctioned / Market
  Intelligence), which the earlier field map had wrongly conflated with it (doc
  corrected). Existing dev DBs: the usual one-time recreate.

- **The Advaya boundary: PRISM now stops at CONFIRMED ACCEPTANCE, not at its own
  approval.** Evam is the NBFC; Advaya is the payment/servicing platform — so PRISM's
  workflow ends when Advaya has validated and accepted the disbursement-ready case,
  and everything after (fund movement, repayment, collections, reconciliation,
  operational loan closure) is Advaya's, consumed by PRISM only as events.
  * **Handover states**: `Prepared → Approved → Submitted → Accepted / Rejected` (+ the
    existing checker `Returned`). Approval NO LONGER advances the Lending stage — it
    only makes the package submittable. A new `…/submit` endpoint records the send;
    `/v1/internal/advaya-handoffs` (svc lane, now also `svc_advaya`) records Advaya's
    answer and SETTLES the package: Accepted freezes it (database trigger) and stores
    the acknowledgement as the one-time `advaya_reference`; Rejected reopens
    prepare→approve→submit for correction (same single-winner row, full audit).
  * **'Disbursed' comes only from Advaya**: the FIRST disbursement tranche callback
    (svc_advaya/svc_workflows lane; refused until the handover is Accepted) advances
    `Ready for Disbursement → Disbursed` and writes the actuals
    (`disbursed_amount` cumulative, first `disbursement_date`) — PRISM never asserts
    fund movement on its own authority. The senior-locked interactive PATCH remains as
    the audited manual override ("ops on Advaya's behalf") until the live integration.
  * **Deployment**: compose now runs with `REGISTER_ADVAYA_INTEGRATION_ENABLED=true`
    and a named `svc_advaya` principal (`compose-svc-advaya`); Helm gains
    `advayaIntegration.{enabled,url}` (off by default — point at the real endpoint).
  * **E2E collection**: folder 08 walks the REAL boundary — prepare → approve (stage
    provably does not move) → submit → Advaya REJECTS → correct → resubmit → Advaya
    ACCEPTS (acknowledgement stored, package frozen, stage still not moved) — and a new
    clearly-marked "08b · ADVAYA SIMULATION" folder holds the downstream events
    (tranches → stage flips → reconciliation view), labelled as Advaya's side, not
    PRISM operations. Deal closure later in the journey remains PRISM's COMMERCIAL
    mandate closure; operational loan closure belongs to Advaya.
  * Existing dev DBs: the usual one-time recreate (status CHECK + trigger changed in
    the baseline).

- **ATLAS v19 cross-check: AM mandate ownership + the impact assessment.** The latest
  prototype (`ATLAS_EVAM_v19`) was inventoried in full (grids, field keys, dataset shape,
  computed columns, forms, RBAC v2.1, audit taxonomy, integrations) and diffed against
  the backend — see `docs/ATLAS_V19_CROSSCHECK.md`. Verdict: one real schema gap, fixed
  here — `asset_monetisation` gains `rm` + `analyst` (model, schemas, baseline DDL, MIS
  importer maps the workbook's RM/Analyst columns, test) so the AM desk's book scopes and
  scores like lending/syndication. Everything else v19 stores is already covered (often
  more robustly); its derived analytics (Today rules, Dashboard v4, scorecards) need BFF
  read endpoints later, not storage. Two open vocabulary decisions are recorded in the
  doc (client lifecycle list; state-mandatory-at-push). Existing dev DBs: the usual
  one-time recreate applies (baseline schema changed).

- **Access: first-boot bootstrap + a single baseline migration.** Two changes born from
  the same discovery (a fresh prod-posture stack came up with EMPTY access tables and
  every request 502'd):
  * **Bootstrap-if-empty.** `ACCESS_AUTO_SEED=false` (prod posture / Helm default) no
    longer leaves a virgin database bricked: the container start now runs
    `python -m app.seed --if-empty` — a database with NO tenants at all gets the
    baseline (tenant + approved matrix + `admin@evamfinance.com`) exactly once; a
    database with any tenant row is NEVER written on start (drift report only, operator
    edits survive — proven by a new test). Later users are added through the governed
    APIs, as before. Dev posture (`ACCESS_AUTO_SEED=true`) is unchanged.
  * **One initial schema.** The access migration chain (0001 + 0002) is now a single
    `0001_access_schema.py`, matching the register's single-file baseline policy;
    pg_dump-verified byte-identical to the old chain. One-time step for EXISTING dev
    DBs stamped '0002': recreate the access database (it will migrate + bootstrap
    itself on next start) — fresh deploys are unaffected.

- **Fixed: 502 "Illegal header value b'Bearer '" on every gateway-lane Postman request
  in the dev posture.** Root cause: the E2E/All-APIs collections send
  `Authorization: Bearer {{adminToken}}` and the token variables are EMPTY until you run
  the Dex sign-in folder — Postman resolves that to a bare `Bearer ` (trailing space),
  which the gateway's upstream HTTP client refuses to transmit, so the proxy hop itself
  failed before reaching Access/Register. Fixed on both sides: (1) the gateway now
  normalises the forwarded `Authorization` — strips whitespace and DROPS a tokenless
  scheme entirely (a bare `Bearer`/`Basic` is not an identity; dev header-trust then
  applies exactly as designed, and a real token still rides through untouched) — covered
  by a new e2e test through the real 3-service stack; (2) both regenerated collections
  (`PRISM_E2E_Full`, `PRISM_All_APIs`) carry a collection-level pre-request script that
  removes a tokenless Authorization header client-side, so the fix works against
  already-deployed gateways without a rebuild. Re-import the collection JSONs (or
  rebuild the gateway image) and folder 01 onwards runs clean.

- **VocX: "schedule followup meeting next Monday 11am" now fills NEXT MEETING.** Two
  fixes in `services/vocx/app/vocx/core/extract.py`. (1) The AI path now tells the
  model the WEEKDAY of the capture timestamp ("2026-08-01 (a Saturday)") — resolving
  "next Monday" from a bare ISO date requires weekday arithmetic, which models get
  silently wrong, and the prompt then (correctly) made them emit null rather than
  guess. (2) A deterministic backfill runs after EVERY extraction (AI and stub):
  when the transcript plainly schedules a follow-up ("follow up"/"followup"/"next
  meeting"/"meet again"/…) but `next_meeting.date` came back null, the relative date
  is resolved against capture_ts in code ("next/this/coming <weekday>", "tomorrow",
  "day after tomorrow", "in N days", "on the 29th", explicit dates), and a missing
  time/mode is filled from the transcript ("11am", "3:30 p.m.", "4 o'clock",
  "at 14:30"; video/phone/site/…). The backfill needs BOTH a scheduling phrase and a
  resolvable date, so a mere deadline ("they'll share financials on Friday") never
  invents a meeting. Confidence is set from the resolver (0.9 for an explicit
  weekday), so the gate auto-accepts instead of raising an approval card. Covered by
  five new tests including the user's exact phrase end-to-end through `/v1/capture`.

- **The complete E2E showcase collection + a complete Excel export.** The regenerated
  `postman/PRISM_E2E_Full.postman_collection.json` (19 folders, 121 requests) now walks
  the ENTIRE PRISM-native journey the Excel tracker used to hold — approvals included:
  VOX field capture (creates the lead + owner + interaction in one durable run) → the RM
  updates the lead → evidence-backed qualification → conversion as request + APPROVE
  (an RM's self-approval is refused) → conditional committee approval through Temporal →
  CP/CS BOTH ways (checker returns v1, approves v2) → handover approval → Disbursed +
  tranche reconciliation → the syndication and asset-monetisation mandate WORKFLOWS
  (versioned IM/teaser, lender/buyer tracking, authority-checked decisions, allocation,
  gated terminals) → document validate / expire / replace → calendar complete-and-freeze
  → covenant breach → EWS case worked, escalated, closed with authority → time-boxed
  waiver → open-item-validated deal closure → the in-app inbox — and finally
  `GET /v1/export/excel`: the workbook. To make that last step true, the export registry
  now carries EVERY Release-1 operational register (calendar_events, covenants,
  ews_cases, governance_evidence, workflow_decisions, cp_cs_checklists,
  advaya_handover_packages, disbursement_tranches, notifications) with view-gated,
  row-scoped access like every other sheet — covered by a new export-completeness test.
  Clearly-marked MACHINE LANE requests (tranches, sweeps, the waiver decision, a demo
  notification) go direct to the Register under the workflow service key, as the
  monitors/notifier/Advaya do in production.


- **One baseline migration — the whole Release-1 schema in a single file.** Release 1
  has not shipped, so there is nothing to migrate: the entire chain (0001–0016, plus the
  formerly-incremental increment-7/8 DDL) is now ONE `0001_initial_schema.py`. Each
  former migration survives as a labelled section in its original order, so the domain
  story stays reviewable (master tables → documents → RBAC → fail-closed RLS →
  decisions → outbox → reconciliation → evidence → Advaya → CP/CS → calendar/
  notifications → covenants/EWS). The only net edit: the Register never creates the
  identity tables (users/user_roles) the historical chain created and then moved to the
  Access service. Verified by diffing `pg_dump --schema-only` of the single file against
  the historical chain — byte-identical. A fresh deploy (`alembic upgrade head`, run by
  the container entrypoint) creates everything in one pass; no migration step, nothing
  to re-import. One-time note for EXISTING dev/test databases only: they are stamped
  with the old chain's revision ids, so recreate them once (drop + create, or
  `docker compose down -v`) — alembic cannot walk from a revision that no longer
  exists, by design.


- **Covenants, EWS, waivers, and deal closure (increment 8).** Covenant DEFINITIONS
  (`/v1/covenants`: schedule + financial test + breach severity, credit-governed under
  the new `manage_covenants` operation) project their observations into
  `monitoring_reporting` through the recurring covenant sweep — one row per
  covenant+period EVER (partial unique index), overdue submissions flagged once,
  GRANTED waivers expiring once (breach live again + fresh EWS case + critical alert).
  A result (`/v1/monitoring/{id}/result`) computes the breach from the definition and
  auto-opens a DEDUPED EWS case in the same transaction; a waiver
  (`/v1/monitoring/{id}/waive`) takes effect only against a durable `kind="waiver"`
  decision — senior credit authority, subject-bound, mandatory validity window. **EWS
  cases** (`ews_cases`, migration 0018): open (DB-deduped per trigger) → assign → note →
  escalate (reasons mandatory) → close (disposition + note; an ESCALATED case closes
  only with senior authority; Closed rows frozen by trigger), under the new `manage_ews`
  operation (every RM desk can raise the flag on its own book). A per-case
  `EwsCaseWorkflow` keeps the record honest against its SLA ladder — unassigned
  reminder → AUTO-ESCALATION via the audited `system:sla` service route → escalated
  re-alerts — and a per-tenant `CovenantMonitorWorkflow` runs the sweep on a clock.
  **Deal closure is open-item validated**: `POST /v1/deals/{id}/close` refuses while
  open EWS cases, un-excused covenant breaches, or mid-pipeline product lines remain
  (`GET /open-items` lists them); the closed terminals are no longer reachable by a
  bare stage PATCH. Policy version 3.4. Schema (covenants, ews_cases, the
  covenant-period unique index, the waiver columns on monitoring_reporting) is part of
  the baseline migrations — a fresh deploy creates it all; no migration step.


- **Calendar, notifications with retry, and document expiry (increment 7).** The
  increment-1 ops seam is now a real notification service: workflow events that name
  recipients (SLA reminders/escalations, decision timeouts, sanction + document
  expiries) land as DURABLE rows in the Register's new notification store — the in-app
  inbox (`GET /v1/notifications`, recipient-scoped, mark-read) — with one
  delivery-outbox row per external channel (email / sms / webhook). A new **notifier**
  daemon (compose service + Helm deployment, `python -m app.notifier`) claims due
  deliveries (lease + fencing token) and drives each to delivered / retry (exponential
  backoff) / dead-letter, with an audited Admin redrive; creation is idempotent per
  occurrence, so retries never double-notify. **Calendar events** are first-class
  (`calendar_events`): create / reschedule-in-place / `/cancel` (note
  mandatory) / `/complete`, terminal rows frozen by trigger; a VOX capture's next-meeting
  date creates one idempotently per run (flag `WORKFLOWS_CALENDAR_EVENTS_ENABLED`).
  **Document lifecycle**: `/validate` (maker≠checker, fixes `expires_on`), `/reject`
  (reasons mandatory), `/replace` (old row → Superseded, chained to its successor);
  lifecycle statuses are unreachable through generic create/update. A per-tenant
  `DocumentExpiryMonitorWorkflow` (started via
  `POST /v1/internal/monitors/document-expiry`) runs the Register's idempotent expiry
  sweep on a clock: lapsed documents become 'Expired' (critical alert to uploader + ops),
  soon-to-expire ones get a deduped warning. Schema (calendar_events, notifications,
  notification_deliveries, the document lifecycle columns) is part of the baseline
  migrations — a fresh deploy creates it all; no migration step.


- **Asset Monetisation lifecycle workflow (increment 6).** The AM mandate runs end to end
  under Temporal, mirroring the syndication pattern: versioned teaser circulation
  (`teaser_document` evidence), buyer-level tracking on the deal's buyer rows (whitelisted,
  policy-enforced), immutable NDA / data-room records (`am_nda`) and offers (`am_offer` —
  the `offer_comparison` query exposes the arrival-ordered set; offers walk the mandate to
  'NBO Received' / 'BO Received'), and the AM Head's closure decision as a new subject-bound
  `kind="asset_monetisation"` record — 'Closed' is reachable only through the NEW
  `am_closure_approval` evidence gate; rejection lands as a LOST mandate ('Dropped').
  New `attach_am_evidence` operation (policy version 3.3). Orchestrator endpoints:
  asset-monetisations start, am-decision, circulate-teaser, buyer-update, record-nda,
  record-offer.


- **Syndication lifecycle workflow (increment 5).** A mandate now runs end to end under
  Temporal with the full foundation (run-control, SLA, spoof-proof decisions): versioned
  IM circulation (`im_document` evidence v1..n), lender-level activity landing on the
  deal's lender rows through the policy API (whitelisted; illegal moves refused + surfaced
  as ops events), the Syn Head's decision as a new subject-bound `kind="syndication"`
  decision record (Syn Head/Management/Admin authority; conditions supported), sanction
  through a NEW Register evidence gate — a syndication mandate cannot reach 'Sanctioned'
  until the verified `syndication_sanction` evidence is on file — and a validated lender
  allocation (`syndication_allocation` evidence; over-allocation refused). New
  `attach_syndication_evidence` operation (policy version 3.2) granted to the syndication
  desk + workflow service. Orchestrator endpoints: syndications start, syndication-decision,
  circulate-im, lender-update, allocate.


- **Documents → CP/CS → Advaya completion (increment 4).** The maker-checker loops now go
  BOTH ways, and disbursement is tracked to the tranche: **CP/CS return-to-maker**
  (`POST /v1/internal/cpcs-checklists/{id}/return`, checker ≠ maker, reasons mandatory) —
  the returned version FREEZES at the database and the maker amends via the next
  `checklist_version`, so every iteration stays reviewable; **handover return + re-prepare**
  (`POST /v1/internal/handover-packages/{lending_id}/return`) — the line never moves, the
  maker rebuilds the same row with a fresh manifest + digest, and a different checker
  approves the rebuilt package; **tranche-level disbursement callbacks**
  (`POST/GET /v1/internal/lending/{id}/tranches`, service-principal only) — append-only at
  the database, idempotent per `tranche_ref` (same ref + different amount = 409; a
  correction is a NEW tranche), refused before the line is 'Disbursed', bounded by the
  line's disbursement ceiling (over-disbursement callbacks are refused loudly), with
  reconciliation totals (`total_disbursed` / `remaining` / `fully_disbursed`). New
  `disbursement_tranches` table folded into the handover migration.


- **Lending depth (increment 3): committee rework, conditional approval, sanction expiry.**
  The rework loop is complete: return-for-information → `POST
  /v1/workflows/{id}/revise-credit-note` (each revision filed as the next immutable
  `credit_note` evidence VERSION on every line; the run reports the version the committee
  decided on) → resubmit → decide. Committee submissions may carry per-facility
  `conditions` + `valid_days`: conditions live on the durable per-facility decision and are
  ALSO filed as governance evidence (`sanction_conditions`, verified against that same
  decision) beside the sanction letter; a validity window starts an abandoned
  `SanctionExpiryMonitorWorkflow` per facility — ops reminder before the deadline, and a
  `sanction_expired` evidence record + ops event if the facility never progresses past
  'Sanctioned' (the monitor observes and records; it never moves the line). Decision store
  gains `conditions`/`valid_days` columns (fold into the committee-references migration).


- **VOX + lead lifecycle completion (increment 2).** Ambiguity now asks a human instead of
  guessing, behind flags: an **ambiguous company** (close candidates, no exact canonical
  match) parks the capture with its candidate list — `POST /v1/workflows/{id}/confirm-company`
  answers it (choice whitelisted to the run's own candidates; "" = genuinely new); several
  active leads rank **deterministically (owning RM > lens > sector > recency)** with an
  optional human tiebreak on genuine ties (`/select-lead`); the **qualification checklist is
  configurable** (`WORKFLOWS_QUALIFICATION_CHECKLIST` defines items once per deployment,
  requests answer every item, the workflow computes the outcome and files the evaluation in
  the evidence — asserted `passed` flags are overridden); repeat conversion after
  rejection/withdrawal is covered by the `-r2` retry-run machinery. Confirmation endpoints
  refuse when the run isn't actually waiting (409) and carry the verified identity, never
  the request body's.


- **Release-1 workflow foundation (increment 1).** Every waiting run now has the
  operational controls real usage needs, all spoof-proof (persist-before-signal + in-run
  verification, same trust posture as decisions): `POST /v1/workflows/{id}/control` for
  **cancel / return-for-information / resubmit** (each action an immutable Register control
  record; resubmit restarts the SLA clock); **SLA reminders + one-time escalation** while a
  run waits (defaults 24 h/72 h, per-request tunable, `0` = off) emitted to the structured
  log and optionally to `WORKFLOWS_OPS_WEBHOOK_URL` (best-effort, bounded retry); the
  **business status is separated from the technical stage** (`state` query + status
  endpoint); **payload encryption** (AES-256-GCM codec, key-rotation aware) for everything
  at rest in Temporal; worker **Prometheus metrics**; opt-in **per-run search attributes**
  (`PrismBusinessStatus`/`PrismSubject`); and **continue-as-new** so long decision windows
  survive history limits. All feature-flagged with safe defaults; compose + Helm wired.


- **Committee approval is FACILITY-SPECIFIC.** `POST /v1/workflows/{id}/committee-decision`
  now takes either `facilities` (one outcome per lending line — approve/reject + its own
  note/conditions; must cover exactly the deal's lines, no gaps/unknowns/duplicates) or the
  grouped `approved` form — which is still RECORDED as a separate per-facility decision for
  every line, so the audit trail always answers per facility. The structuring workflow reads
  the per-line records (fail-closed: a missing line record = spoof, keep waiting) and acts on
  each facility's own outcome — sanction evidence + `Sanctioned` for approved lines,
  rejection evidence + `Rejected` for refused ones — reporting `Sanctioned` /
  `PartiallySanctioned` / `Rejected` with a `line_outcomes` map. A single deal-wide result
  never implicitly sanctions all lending lines. All 8 workflow input contracts now carry
  `schema_version` for worker/version compatibility.

- **RBAC authority model hardened for release 1: PostgreSQL decides, code enforces.**
  The compiled matrix is DEMOTED to a versioned reference (`rbac.py` split into
  `rbac_catalog` / `service_policy` / `lifecycle` with compatibility re-exports;
  `POLICY_VERSION` + `policy_fingerprint()`); it never decides a production request.
  The signed internal context now carries `policy_version`, the caller's revocation
  `epoch` and the signing-key id (`kid`). Gateway: the last-known-good resolve cache is
  BOUNDED (`GATEWAY_CACHE_MAX_STALE_S`, default 300s) — past it, FAIL CLOSED instead of
  serving stale grants through an Access outage. Access: users carry a revocation epoch
  (bumped on role grant/revoke and (de)activation), matrix cells carry provenance
  (`baseline` from the approved policy vs runtime `override`), every governance change
  lands on the append-only `access_audit` trail (DB-trigger immutable) stamped with the
  policy version (migration 0002); seeding is EXPLICIT (`python -m app.seed`, gated off
  at container start by `ACCESS_AUTO_SEED=false` in the production posture) and
  `--check` / `GET /v1/access/drift` compare the live matrix against the approved
  baseline without writing (exit 3 on drift for pipeline gating). Register: SENSITIVE
  operations (delete/restore, assignments, governed imports, evidence break-glass)
  revalidate ONLINE against Access under `REGISTER_ONLINE_REVALIDATION` (on in the
  production posture): user active, operation still granted, epoch unchanged; Access
  unreachable → 503 fail closed. New tests across core/access/gateway/register pin all
  of it; FOUNDATION_SPEC §3 documents the authority model.

- **Two-layer stage model, folded into the RELEASE BASELINE: the deal's stage IS the
  funnel; credit governance lives on the Lending line.** A Deal carries exactly one
  business stage — the commercial origination funnel (`New Inquiry → In Screening →
  In Pipeline → Closed Won/Lost`, plus `Screened Out`/`On Hold`), RM-owned, with its
  own ordered transition graph (rework back-steps, re-openable Screened Out, final
  Closed terminals). Because this ships pre-release, there are NO incremental
  migrations: the baseline schema (0001) creates `deals.stage` as the funnel (indexed)
  and no deal-level credit-stage column exists at all — a fresh install is born
  correct (recreate the dev database: `docker compose down -v && up -d`).
  ALL credit governance now keys on the LENDING line: `DealStructuringWorkflow` walks
  the lending line(s) to Note Circulated, files credit-note/committee/sanction (and
  rejection) evidence against the Lending subject citing the per-line subject-bound
  decisions, sanctions the lines, and fails clearly (`NoLendingLine`) when a deal has
  no lending line; the sanction basics (product_type/rm) land on the deal as plain
  data via a new `update_fields` activity. `MANDATORY_FOR_STAGE`/`EVIDENCE_FOR_STAGE`
  Deal entries removed; the sanctioned-`rm` field lock moved to Lending. Lead
  conversion (endpoint + workflow) creates deals at funnel `In Pipeline`. The importer
  routes the Deals sheet purely to the funnel (a credit word there quarantines by
  name). Exports hide the legacy column; ATLAS "deals by stage" now groups the funnel;
  OpenAPI/Postman/E2E collections regenerated; register/workflows/atlas tests
  rewritten to the two-layer model. `docs/FOUNDATION_SPEC.md` §4/§5/§6 and
  `docs/MIS_IMPORT.md` updated.
- **Team guide `docs/MIS_IMPORT.md`** — the workbook's structure, the two stage
  languages, what the lossless import does, and the fill-the-sheet rules the team
  follows (allowed values, don't-invent-stages, how to read the import report).
- **MIS v4 imports LOSSLESSLY: funnel dimension + normalisation — zero omissions.**
  The v4 Deals sheet speaks the ORIGINATION FUNNEL (New Inquiry / In Screening / In
  Pipeline / Screened Out / Closed Won / Closed Lost / On Hold) — a different layer
  from the governed bank/NBFC credit pipeline, which stays untouched (structuring
  workflow, evidence gates, committee governance all keyed to credit stages). Deals
  gain a funnel-stage dimension (now the baseline `deals.stage`; schema-validated vocabulary;
  `/v1/ref` "Deal Funnel Stage"): the sheet's value lands VERBATIM there, and the
  credit `stage` is set only where the value IS credit semantics (On Hold). The
  importer also gains **case/whitespace-insensitive canonicalisation** with curated
  wording aliases (`IP received → IP Received`, `IM under preparation → IM in Prep`,
  `IM Sent → IM Circulated`, `Final sanction received → Sanctioned`) — every
  normalisation is RECORDED in the import report's new `translated` list. Syndication
  semantics fixed for v4: the per-bank "Status" drives the tracker's pipeline position
  (previously the coarse "Deal Status" column quarantined ALL 162 rows); "Deal
  Dropped/Deal Closed" overlay the Dropped/Disbursed terminals; a live deal with no
  bank status enters at Deal Sourced. Unknown future values still quarantine with a
  named reason (fail-closed drift alarm). Verified against the real v4 workbook: 127
  deals + 162 syndication + 61 lending + 26 asset-mon lifecycle rows, **0 quarantined**;
  pure-function tests pin the v4 value census (run DB-less via REGISTER_TESTS_NO_DB=1).

- **Intelligence features are now independently switchable.** Four env flags —
  `VOCX_STT_PRIMING`, `VOCX_EXTRACT_GLOSSARY`, `VOCX_EXTRACT_FEW_SHOT`,
  `VOCX_EXTRACT_STRUCTURED` — each defaulting ON, wired through compose
  (`${VAR:-true}` passthroughs), the Helm vocx chart (`pipeline.intelligence.*`),
  and a config.json `intelligence` block for standalone use (env wins). Disabling a
  flag reverts exactly that one feature to pre-Batch-1 behaviour; a test proves the
  full off→on round trip.

- **VocX intelligence Batch 1 + eval harness.** (1) *STT vocabulary priming*: the STT
  service and both VocX backends accept a priming `prompt` (Whisper `initial_prompt`);
  VocX builds it per capture from `config.stt.vocabulary` (32 finance/climate terms) +
  the live Register client/lead names (names last — Whisper reads only the tail).
  (2) *Evam glossary* in the extraction prompt (`config.glossary`): business lines,
  lifecycle vocabularies, IM/IP/NBO/CP-CS/PPA/SECI/discom/VGF/CBG expanded — signals
  land in fields, not prose. (3) *Few-shot worked examples* (`config.few_shot_examples`:
  lending, syndication chase, AM teaser) set report depth/shape; swap in real
  RM-approved reports over time. (4) *Enforced structured output*: extraction is a
  forced tool call validated against `EXTRACTION_SCHEMA`, with the lenient text parse
  kept as fallback. (5) *Eval harness* `services/vocx/evals/` — 6 scored cases (EN +
  Hinglish, all three business lines), `python -m evals.run` live / `--offline` smoke;
  run before/after any prompt or model change. Tests: prompt carries glossary+examples;
  capture primes the transcriber with vocabulary + corpus names in the right order;
  STT service accepts the prompt field.

- **Prod-posture overlay: multi-issuer via `.env`.** `GATEWAY_OIDC_ISSUERS` /
  `WORKFLOWS_OIDC_ISSUERS` are now env passthroughs, so Google + Dex side by side is a
  two-line `.env` entry (issuer|audience pairs) instead of a YAML edit — keep
  `--profile sso` so Dex is running for its tokens to verify.

- **Dev console: the calendar banner now tells the truth per RM.** It checked only the
  deployment flag (client secret mounted) and promised an event even when the RM had
  never connected Google — the commit then skipped `calendar_create_event`. The card
  now queries `auth/status?rm=` and shows either the green "will be added to <RM>'s
  calendar" banner or an amber "not connected — Connect now, then Approve" warning
  with the connect link inline.

- **VocX Postman collection works under Dex too** — request 00 does the password-grant
  sign-in (identical skip-guard pattern to the E2E journey: `dexUrl` empty ⇒ skips,
  header trust; set ⇒ every call carries the captured ID token as `vocxToken`). Audit
  clean (0 blocking): the commit example no longer ships a `log_to` with an unset
  dealId, and playback skips itself for typed captures (no recording) instead of
  failing a --bail run.

- **VocX API integration reference** (`docs/VOCX_API.md`) — the complete REST contract
  for the real PRISM/VOM UI: auth/headers through the edge, the five-call UI flow,
  every endpoint with request/response examples (capture incl. GPS/language/capture_id
  reuse, suggest, save/commit with idempotency semantics, reports incl. print,
  streaming audio playback with the dual-shape handler, template_fill, Google auth,
  the read-side log), plus the full endpoint index. Postman `PRISM_VOCX` collection
  regenerated: 15 requests (adds suggest, reports/get, reports/print, template_fill;
  GPS on capture; streaming-playback notes).

- **Fix: a capture with no client timestamp stored its audio at a CONSTANT key**
  (`captures/0000/00/capture_<rm>.wav`) — every new recording silently overwrote the
  RM's previous one. Empty timestamps now default to NOW (UTC), giving correct
  year/month partitions and unique keys.

- **Dev console restyled as VOM.** The temporary test UI now looks and flows like the
  real VOM app: Record / Reports / Calendar tabs; "Tap. Speak. Done." record screen
  (pulsing mic, 90-second cap + timer, Type-instead, live GPS chip); a full report
  card — status badge, Hot/Warm/Cold, Log-To chips, Download PDF / Approve / Save
  changes, original-audio player, editable summary / key-intel / nuances / next steps
  / attendees, next-meeting with the calendar banner, collapsible transcript with
  re-analyze (same capture id), Additional details with the ATLAS-entity typeahead
  (create-new-company offer), template-field chips + ✨ auto-fill, opportunity score;
  Reports tab lists drafts→ready→committed with open/print/delete; Calendar tab shows
  Google status/connect/test. Same single file, same VOCX_DEV_UI flag, same removal.

- **English-at-rest: capture in ANY language, store English.** Whisper's built-in
  `translate` task is now the default end to end — the STT service accepts
  `task=transcribe|translate` (validated), both VocX backends send `translate`
  (config `stt.task`), so the transcript text is English no matter what was spoken
  (identity for English input; guaranteed even when Claude extraction is offline).
  The DETECTED spoken language still lands in the interaction's `language` column.
  Extraction prompt now also mandates English for every produced field (summaries,
  bullets, next steps — proper nouns kept as-is). Tests pin the contract from both
  sides.

- **Audio playback fixed: recordings now STREAM through VocX** (`/vocx/v1/audio`) —
  the dev console is HTTPS and browsers block plain-http MinIO presigned links as
  mixed content (and `localhost:9000` links never worked from another machine).
  Default playback fetches the object server-side and streams the bytes over the
  edge's HTTPS behind the normal auth; presigned URLs are opt-in
  (`VOCX_AUDIO_PRESIGN=true`, for TLS-fronted object storage). Foreign bucket/prefix
  refs stay refused in both modes.
- **Company typeahead** (`GET /vocx/v1/suggest?q=&rm=`) — ranks the live corpus
  (entities + open leads) with the SAME scorer capture resolution uses (incl. the
  own-client boost); `new_company: true` when nothing is even a weak match, so the UI
  offers "create as new company" instead of a wrong link. Demoed in the dev console
  (Company lookup box).

- **Committed interactions now land in the Register's STRUCTURED columns** (the
  interactions table was designed for this — VocX finally uses it). Per commit:
  `transcript` + `language`, `gps_lat`/`gps_lng`/`location` (new GPS/language
  passthrough on both capture endpoints; junk coordinates dropped, never fatal),
  `attendees`, `key_intel` (bullets + nuances + deal facts + template fields as JSON),
  `next_steps`, `next_action(_date)`, `next_meeting_date`, **`performed_by` = the
  capturing RM** (the service key is only transport), `contact_name`,
  `source="VOX"`, `source_ref` = capture id, the recording as a first-class
  **attachment** (no more "Recording:" line in prose), and `meta` (opportunity score,
  pipeline stage, deal temp, business line). **Notes is now the lean human
  narrative** — tag line, summary, "captured by <RM> via VocX" — the RM's field, not
  a machine dump (the timeline is append-only by design; RMs shape notes in the
  report card before Approve). Key-intel extraction tightened: every bullet must be
  self-contained (amount + concrete date + who). Tests assert the structured row.

- **Report print view** (`GET /v1/reports/print?rm=&id=`) — the stored report rendered
  as print-ready HTML (VocX · EVAM FIELD INTEL header, summary, key intel, details
  incl. labeled template fields, next steps, nuances, attendees, full transcript;
  content HTML-escaped). The PoC's "Download PDF" is the browser printing exactly this
  view, so parity = serve it (browser → Ctrl+P → PDF; a Print button is hidden in
  print media). Dev console report rows link to it. Full-card parity audit result:
  everything else in the VOM report card already exists in the backend — the report
  schema (summary/key-intel/nuances/next-steps/attendees/additional details/pipeline
  stage/opportunity score/deal temperature), the template catalog + /v1/template_fill
  ("Auto-fill from transcript"), re-analyze (POST /v1/capture accepts capture_id so
  the SAME draft updates), and the commit note carries tags, deal facts, labeled
  template extras, next steps, nuances and attendees.

- **Dedicated STT service (`services/stt`)** — speech-to-text moved out of the VocX
  process into its own container: faster-whisper behind an OpenAI-compatible
  `POST /v1/audio/transcriptions` (multipart; Bearer/X-API-Key front door; 25 MB cap;
  stub engine for tests). ONE shared model instance per pod instead of one per VocX
  worker; the model is downloaded at **image build time** (`--build-arg
  STT_MODEL_SIZE=small`) and the container serves with `HF_HUB_OFFLINE=1` — no runtime
  dependency on huggingface.co, no first-request stall, air-gap friendly. VocX now
  defaults to `VOCX_STT_BACKEND=api` (its `APITranscriber` ported from requests to
  httpx + bounded retries; 4xx surface immediately) and its image no longer bakes
  faster-whisper (slimmer builds; the `[stt]` extra remains an opt-in fallback).
  Wired everywhere: compose service `stt` (internal-only, no host port), Helm subchart
  `charts/stt` (+ umbrella dependency, readiness gates on the preloaded model, vocx
  chart gets `pipeline.stt.apiUrl/apiKey`), CI (install/lint/mypy/pytest). Contract
  pinned from both sides: STT service tests (multipart/auth/caps) and a VocX
  APITranscriber test against the same shapes.

- **Fix: first Whisper model download died with `Permission denied`.** The model obeys
  `download_root` (the volume), but huggingface_hub's xet backend keeps its chunk cache
  under `$HOME/.cache/huggingface` — and the container's system user has no home. The
  image now sets `HF_HOME=/data/vocx/hf`, so every HF artefact (model, chunk cache,
  logs) lives on the state volume. Rebuild vocx: `docker compose ... up -d --build vocx`.

- **Gateway error titles now match the status.** A 401 ("Authentication required")
  was labelled `bad_gateway / "Upstream unavailable"`, which sent debugging in exactly
  the wrong direction. 401 → `unauthorized`, 403 → `forbidden`, everything else keeps
  the upstream wording.

- **Fix: VocX captures 500'd — svc_vox could not read the deal book.** The pipeline's
  resolution corpus reads `/v1/entities` + `/v1/leads` + `/v1/deals`, but `svc_vox`'s
  own-key read grant predated the pipeline and stopped at leads, so the Register 403'd
  the deals read and every `/vocx/v1/*` call died at corpus build. The grant now covers
  every book a touchpoint can land on — `/v1/deals` plus `/v1/lending`,
  `/v1/syndication`, `/v1/asset-monetisation` (the commit-time `log_to` targets) —
  read-only; the write stays log_interaction only. Regression test asserts all six
  corpus reads are 200 on the svc_vox key while `/v1/financials` / `/v1/documents`
  stay 403. **Rebuild the
  Register** (the grant lives in `evam-backend-core`, baked into its image):
  `docker compose -f deploy/compose/docker-compose.yml up -d --build register`.

- **TEMPORARY VocX dev test console** at `https://<host>:8443/vocx/v1/dev-ui` — a single
  self-contained page served by VocX itself for real end-to-end testing from a browser:
  record (MediaRecorder) or type a transcript → preview with entity match/alternatives/
  new-lead choice, summary + next-meeting edits, Log-To targeting → commit with the
  per-op write results → server-side reports list (open/delete) and audio playback.
  Gated by `VOCX_DEV_UI` (dev compose defaults it ON; the prod-posture overlay pins it
  OFF; the code default is OFF), hidden from OpenAPI so it never enters generated
  collections, and behind the same front-door key as every pipeline route. **To remove
  permanently:** delete `services/vocx/app/vocx/dev_ui.html` + the dev-ui block at the
  bottom of `app/vocx/mount.py` (and the `VOCX_DEV_UI` lines in the compose files).
  Test: hidden-unless-enabled + out-of-schema. Also: vendored-file ruff exemption
  extended (`UP038`, `N802`) so the suite stays green across ruff versions.

- **VocX pipeline API versioned + the three UI-parity features.** The pipeline moved from
  `/api/vocx/*` to **`/v1/*`** (`/vocx/v1/…` through the edge — consistent with every other
  PRISM API), and the catch-all adapter route was replaced by an **explicit route table**, so all
  19 endpoints are real OpenAPI operations (generated collections enumerate them) and nothing can
  shadow `/v1/touchpoints`. The gateway's OAuth exemption follows (`/vocx/v1/auth/callback`).
  - **Server-side reports** (`app/vocx/reports.py`): the RM's pending-capture list is a backend
    fact — MinIO JSON under `reports/<rm>/<capture_id>.json` (captures bucket, volume fallback,
    atomic local writes). Every preview **auto-saves a draft**, save marks `ready`, a successful
    commit stores the write results as `committed` (further saves 409). List/get/save/delete
    endpoints; 512 KB cap; ids validated.
  - **Recorded-audio playback** (`GET /v1/audio?ref=`): MinIO refs answer a **presigned GET**
    signed against the browser-reachable endpoint (`VOCX_S3_PUBLIC_ENDPOINT_URL`); refs outside
    OUR bucket + captures prefix are refused (never a generic presigner); volume refs stream
    bytes behind a realpath traversal guard.
  - **Explicit "Log To"** on commit: `log_to {subject_type, subject_id}` targets the interaction
    at a chosen Lending/Syndication/AssetMonetisation/Deal/Lead/Entity row (validated: allowlist
    + UUID; 400 otherwise) instead of the resolver's automatic routing.
  - 14 pipeline tests (report lifecycle incl. the 409-after-commit rule, own-bucket-only
    presigning, path-traversal refusal, log_to targeting + validation); gateway exemption tests
    updated; ruff + mypy green. (This drop also restores the a9ef508 logging fix onto the
    28e31be base after the workspace loss.)


- **`app/vocx` restructured into responsibility-based subpackages** — the 19-file flat module
  became `core/` (the pipeline engine: pipeline · extract · resolve · gate · server · atlas ·
  store · search), `speech/` (stt + audio_store), `registry/` (the Register store/writer
  adapters) and `google/` (oauth · workspace · notes · drive_writer), with `mount.py` /
  `loader.py` / `config.json` at the top. Imports were rewritten to absolute aliased form
  (`from app.vocx.core import gate as vocx_gate`), so every call site inside the vendored code
  is untouched — the restructure is import-lines-only and mechanically reviewable. Lint/mypy
  exemptions now follow the directories (engine relaxed; PRISM-owned modules strict). Fixed on
  the way: `load_config`'s fallback resolved `config.json` against the wrong directory after the
  move, and a stray `vox.log` from the PoC was removed. 10 tests, ruff, mypy: all green.


- **Recorded audio now lives in MinIO, and every committed interaction points back at it.**
  The platform rule — bytes in object storage, references in the record — now covers voice
  captures, not just documents.
  - **`app/vocx/audio_store.py` (new).** `S3AudioStore` PUTs each capture to the
    `prism-vocx-captures` bucket (keys partitioned `captures/<YYYY>/<MM>/…`, boto3 with bounded
    retries/timeouts, lazy thread-safe client, auto-create bucket) and returns the canonical
    `s3://bucket/key` URI; `LocalAudioStore` (the volume) is the no-S3 default AND the safety
    net — **a failed S3 PUT degrades to the volume, a recording is never discarded**. BOTH
    capture paths archive now (raw-audio endpoint and inline `audio_b64` — the latter previously
    didn't). Fixed while building: dashed ISO timestamps broke the month partition (`2026/00/…`).
  - **The commit's interaction carries `Recording: s3://…` in its notes**, so the register row —
    the audit record — always references what was actually said. Covered by an end-to-end test
    (audio in → stubbed S3 → commit → notes assertion).
  - **Retention is enforced where the bytes live**: `VOCX_AUDIO_RETENTION_DAYS > 0` becomes a
    bucket LIFECYCLE rule on the captures prefix (applied by the store, tolerated where the S3
    implementation lacks lifecycle); the local tier sweeps opportunistically. 0 = keep forever.
  - Wiring: compose points VocX at the stack's MinIO out of the box (`VOCX_S3_*`,
    `depends_on: minio`); the Helm chart gains `pipeline.audio` (endpoint, bucket, retention,
    credentials via existingSecret); `capabilities` reports `audio_store: s3|local|off`.
    12 pipeline tests, ruff + mypy green.


- **The voice pipeline is production-grade — and consistently named `vocx`.** Package
  `app/vocx` (modules `vocx_*`), endpoints `/vocx/api/vocx/*`, env vars `VOCX_TOKENS_DIR` /
  `VOCX_OAUTH_REDIRECT_URI` / `VOCX_STT_BACKEND` / `VOCX_GOOGLE_CLIENT_SECRET_FILE`, volume
  `vocx_state`, secrets dir `deploy/vocx-secrets/`.
  - **Idempotent commits.** Preview mints `_meta.capture_id`; the commit's Register writes carry
    `Idempotency-Key: vocx:<capture_id>:<op>`, so a client retry / double-tap REPLAYS the original
    rows instead of duplicating the interaction — closing the caveat called out at integration.
    Keyed writes retry with backoff on transport errors/5xx; 4xx refusals never retry.
  - **Scalability.** The resolution corpus (entities+leads+deals, a handful of list calls) and the
    search view (adds the per-subject interaction log) are cached SEPARATELY with their own TTLs —
    capture latency no longer pays for the interaction log as the book grows. Register reads retry
    with backoff.
  - **faster-whisper ships in the image** (`pip install .[stt]` in the Dockerfile): every
    deployment takes audio out of the box. Only the library is baked — the model (default `small`,
    CPU int8, tunable) downloads once into the vocx VOLUME and is reused across restarts and
    replicas. Transcription is serialized per process (ctranslate2 thread-safety); gunicorn runs
    2 workers × 4 threads with a 120 s timeout. Input caps: 25 MB audio, 40k-char transcripts.
  - **Multi-replica-safe OAuth.** The PKCE verifier now persists on the vocx volume (15-min TTL)
    instead of process memory, so a restart or a second replica between /auth/start and the
    callback no longer breaks the round-trip. The gateway exempts EXACTLY
    `/vocx/api/vocx/auth/callback` from require_auth (Google's redirect carries no bearer) — safe
    because completing the exchange needs the verifier persisted by an authenticated start; the
    exempt list is configurable (`GATEWAY_AUTH_EXEMPT_PATHS`) and covered by a gateway test.
  - **Containers log JSON to stdout** — the PoC's rotating `vox.log` file is gone. Helm: the vocx
    chart gains `pipeline:` values (Anthropic key via secret, state PVC, Google secret mount,
    redirect URI, STT backend); chart + umbrella render verified.
  - Tests: 9 pipeline tests (idempotency-key equality across a double commit; oversized inputs
    413) + the gateway exemption test; ruff + mypy fully green.


- **The VOX voice-capture pipeline is now part of the PRISM backend** (`services/vocx/app/vox`,
  vendored from the field PoC — backend only, no panel/PWA). Endpoints under
  `/vocx/api/vox/*` through the edge:
  - **`POST capture` / `capture_audio`** — transcript (or audio → STT) → Claude-Haiku
    extraction (offline stub without `ANTHROPIC_API_KEY`) → entity resolution **against the
    live Register** (entities + active leads + deal-RM ownership, TTL-cached; no more JSON
    fixture) → the per-critical-field confidence gate → a preview: extraction, decision,
    approval card, write plan. Preview never writes.
  - **`POST commit`** — the approved (possibly edited) capture executes its plan: interaction
    appended / lead created in the REGISTER as `svc_vox` (LD-V numbering preserved in
    `lead_no`; client codes and minted ids translated to real rows), a follow-up event on the
    speaking RM's own Google Calendar when they've connected (per-RM OAuth under
    `auth/start|callback|status`, tokens on a volume), Drive off by default. Register writes
    are REAL on every commit — a missing Google token skips the calendar op, it no longer
    demotes the whole plan to a mock.
  - `capabilities`, `interactions`, `facets`, `entity`, `template_fill` round out the surface.
    STT backends: faster-whisper (optional `[stt]` extra), Whisper-compatible API, stub.
  - Fixed while porting: an EMPTY Google client-secret path reported `google_configured: true`
    (`os.path.join(HERE, "")` is the package dir); lead-id minting scanned `id` (a Register
    UUID here) instead of `lead_no`, so every VOX lead would have been `LD-V01`.
  - Tests (no key, no Google, no model, no DB): preview resolves against a stubbed Register,
    commit writes the interaction to the right subject, new-lead commit creates the lead and
    logs on it, capabilities reports the degraded truth, blob mapping + minting. Secrets
    hygiene: client secrets / tokens are git-ignored and env-mounted; nothing from the PoC's
    `client_secret.json`, token files or `RESTORE_SECRETS.txt` was carried over.


- **E2E collection: folder 00 was erasing the fixed identities — and a run-order auditor now makes
  the whole class impossible.** The run-setup request cleared `makerEmail` / `checkerEmail` along
  with the derived ids, and nothing rewrote them: the MAKER/CHECKER creates sent a literal
  `{{makerEmail}}`, failed e-mail validation, the id resolves found nobody, and
  `POST /v1/leads/{id}/convert` 422'd on an empty `analyst_id` (caught live). The RM path survived
  only because `rmEmail` wasn't in the clear list.
  - The clear list now holds **derived state only**; the fixed identities survive, and folder 00
    self-heals them if a hand-edited environment lost them. Vestigial `bdrmEmail` removed.
  - **`scripts/audit_postman.py` (new): a static run-order audit.** It simulates a top-to-bottom
    Collection Runner pass — every `pm.environment.set`/`unset` in every script, every `{{var}}`
    consumed in URLs/headers/bodies — and classifies findings (HARD never-written / ORDER
    written-later / UNSET cleared-then-used / COND only-written-inside-if / EMPTY). This exact bug
    reports as 15 blocking findings on the previous collection; the fixed one audits clean.
  - The generator now **refuses to emit** a collection with blocking findings (both environments
    audited at generation time), and CI runs the same audit on the committed artifacts.


- **Dex rejected every sign-in: the config's bcrypt hash encoded `"password"`, not `"prism"`.**
  All five static identities shared a hash lifted from the Dex documentation example — which is
  the hash of the literal string `password` — while the comment above it, `ssoPassword` in both
  Postman environments, and every doc said `prism`. Result: folder 00b failed with Dex's own
  `access_denied / Invalid username or password` on every identity (caught live on a user's VM).
  All five hashes replaced with a verified bcrypt of `prism`, and CI now **checks every
  `staticPasswords` hash verifies against the documented password** (`bcrypt.checkpw`) so a
  non-verifying hash can never ship silently again. To pick the fix up on a running stack the
  `dex` container must be recreated — a config-file edit alone changes nothing until then.

- **HTTPS is the one front door everywhere — and the Dex/compose path is turnkey.** The edge
  already terminated TLS on `:8443` with `:8080` reduced to a 301, but several consumers still
  pointed at `:8080`, where a followed 301 replays a POST as a GET (every create silently becomes a
  list).
  - **CI (`e2e.yml`) actually goes through the edge now.** The dev-posture newman run targeted the
    NGINX port without ever *starting* NGINX (it wasn't in the first `up` list), no step generated
    the TLS certs NGINX refuses to start without, and both runs used `http://…:8080`. Now: certs
    are generated first, `nginx` is in both service lists, an edge health-wait precedes newman, and
    both runs enter at `https://localhost:8443` (`--insecure` for the self-signed dev cert).
  - **`postman/PRISM_Full_Dex.postman_environment.json` (new, generated).** The prod-posture run no
    longer needs a hand-edited environment: this one is identical to the dev environment except
    `dexUrl` is pre-filled — the single switch that turns folder 00b (sign-in) on. A hand-copy that
    misses a variable sends literal `{{adminToken}}` text and 401s in a way that looks like a
    platform bug; both shipped environments are asserted to carry the identical variable set. The
    CI prod-posture run uses it.
  - **`scripts/gen_dev_certs.sh` learned `EXTRA_SANS`** (`EXTRA_SANS="IP:192.168.44.128" … --force`)
    so a stack reached from another machine — Postman on the host, PRISM in a VM — can have the
    VM's address in the certificate SANs and keep TLS verification ON, instead of being forced to
    disable it. Invalid entries are refused with an explanation.
  - Docs: POSTMAN.md's file table now leads with the three E2E files and both environments; the
    stale `http://localhost:8080` base-URL diagram is corrected; a "Postman on one machine, PRISM
    in a VM" section covers the IP swap + SAN regeneration; README/QUICKSTART put
    `scripts/gen_dev_certs.sh` before every compose `up` (NGINX will not start without certs).
  - Verified here: both environments generated and asserted identical modulo `dexUrl`; folder 00b
    proven to make **zero outbound requests** under the dev environment and real sign-in attempts
    under the Dex one; collection parses (68 items); merged compose config valid with all 13
    services; workflow YAML valid; cert script exercised with and without `EXTRA_SANS` and with a
    malformed entry.

- **Two identity providers at once: Google for production, Dex for dev/test.** Previously each
  service accepted exactly one issuer, so choosing Google for staff meant losing the local
  password-grant IdP the Postman journey signs in with. Both are now supported side by side, with
  the membership check that a public IdP makes mandatory.
  - **`MultiIssuerVerifier` (`evam_backend_core.oidc`).** Accepts a registry of issuers configured
    as `"issuer|audience,issuer2|audience2"`. A token is verified **only by the verifier whose
    `iss` claim matches** — never by trying each in turn, so a weaker issuer can never vouch for
    another's audience. An unrecognised `iss` is refused outright.
  - **E-mail domain allowlist (`*_OIDC_ALLOWED_DOMAINS`) — the control a consumer IdP requires.**
    A valid Google token proves the account is *real*, not that it belongs to Evam: any
    `@gmail.com` would otherwise authenticate and be stopped only later, by the user lookup. The
    domain is now checked during **authentication**, so a non-organisation identity never reaches
    authorization at all. Empty = no restriction (the dev default, so local setups are unaffected).
  - **`build_verifier()`** is the single construction path, used identically by the gateway,
    orchestrator and ATLAS. It returns `None` when nothing is configured, which is exactly what
    preserves the existing dev header-trust behaviour.
  - **ATLAS was still building its verifier by hand** and so would have accepted only one issuer,
    and no allowlist, even after the gateway was fixed. It now uses `build_verifier` too, verified
    across all four configurations (unset / single / multi / allowlist).
  - **The Helm charts did not render the new keys**, which would have made the `values-prod.yaml`
    entries silently inert. `gateway`, `workflows` and `atlas` now emit `*_OIDC_ISSUERS`,
    `*_OIDC_ALLOWED_DOMAINS` and `*_OIDC_EMAIL_CLAIM`; confirmed by rendering the production
    overlay and reading the values back off the containers.
  - **The chart now refuses to render an unsafe combination.** Accepting a public issuer
    (Google/Microsoft) with an empty `allowedDomains` fails the render with an explanation, per
    service — a misconfiguration that would otherwise deploy quietly and authenticate anyone. The
    `requireAuth` guard was also widened: it previously demanded the *single* issuer setting and so
    rejected a valid multi-issuer-only configuration.
  - **Postman: folder `00c · Sign in (Google)`.** Google publishes no password grant, so the
    collection uses the **refresh-token** grant and takes the **`id_token`** (Google's access
    tokens are opaque and carry no verifiable claims). Disabled by default, so the Dex-based dev
    run is unchanged. Keep client secrets and refresh tokens in the Postman **Vault** or a secret
    environment variable — never in an exported collection.
  - Tests: `packages/evam-backend-core/tests/test_oidc_multi_issuer.py`, 14 cases, asserting the
    **refusals** as hard as the successes (unknown issuer, no cross-verifier fallthrough, malformed
    token, `@gmail.com` rejected despite a valid signature). CI gained the four render assertions.

- **Production-posture verification, CI enforcement, and two control hardenings.** The green E2E
  proved the business flow but ran with four controls at their dev default of `false`, so the
  controls themselves were unproven.
  - **`deploy/compose/docker-compose.prod-posture.yml` (new).** An overlay that turns on
    `GATEWAY_REQUIRE_AUTH` + OIDC issuer, `WORKFLOWS_REQUIRE_AUTH` + issuer,
    `REGISTER_ENFORCE_RBAC` and `REGISTER_ENFORCE_RLS`. It must be used **with `--profile sso`** to
    start Dex: an override cannot un-gate a profile-gated service (Compose filters profiled services
    out before merging, so `profiles: []` has no effect — verified on Compose v5). Without the flag
    the stack runs with REQUIRE_AUTH on and no reachable issuer, and every request 401s. Merged
    config validated, dex confirmed present in the service list.
  - **The E2E collection now runs in BOTH postures unchanged.** Every request carries
    `Authorization: Bearer {{…Token}}` alongside `X-User-Email`: empty token ⇒ the gateway falls
    back to header trust (dev), a verified token wins under `REQUIRE_AUTH` (prod). New folder
    **00b · Sign in (Dex)** obtains ID tokens via the password grant and is tolerant when Dex is
    absent.
  - **Fixed E2E identities + idempotent provisioning.** A bearer can only be issued for an identity
    the IdP knows, and maker-checker needs two distinct verified people — so the journey uses stable
    e-mails (`e2e.rm@`, `e2e.maker@`, `e2e.checker@`, added to `dex/config.yaml`) instead of per-run
    generated ones. Creates accept **201 or 409** and the id is resolved with
    `GET /access/v1/users?q=<email>`, so re-runs work against `UNIQUE(tenant_id, email)`.
  - **CI runs the collection with newman, twice** (dev default and prod posture), `--bail`, reports
    uploaded as artifacts. The three integration bugs found by hand this week would all have failed
    the build.
  - **Governance provenance is now VERIFIABLE, not merely present (control fix).** `executed_agreement`
    required a `workflow_id` + `run_id` but never checked them, so a caller could cite an invented
    run and have it recorded as provenance. The cited workflow must now resolve to a decision
    recorded for **this tenant and this subject**; a mismatched subject is refused. The collection
    accordingly cites the per-line committee decision (`{workflow_id}:lending:{line_id}`).
  - **A swallowed lookup no longer hides a divergence.** If the orchestrator cannot list a deal's
    lending lines, the deal sanctions while its facility does not. That path logged a WARNING; it is
    now an **ERROR** carrying the operational impact and the remedy (re-send the committee decision).
  - Deferred, as agreed: the VocX identity-propagation gap and name-only company matching.

- **E2E collection: the audit check filtered on the wrong `resource_type` (returned `[]`).** The
  audit log records `resource_type` as the **table name** — `CRUDRepository.resource =
  model.__tablename__`, so `lending_tracker` — not the URL segment `lending` nor the subject_type
  `Lending`, and different writers use different conventions (`governance_evidence`,
  `cp_cs_checklists`, `advaya_handover_packages`, `Lending` for the break-glass path). The final
  verification now filters by **`resource_id` alone**, which is unique and cannot drift, and logs
  the distinct `resource_type` and `action` values it found so the trail is visible.

- **E2E collection: file `cp_cs_completion` after the CP/CS approval (missing step).** Approving the
  checklist does NOT create evidence — `evidence.py` only *verifies* that kind against an approved
  checklist, so `PATCH lending → 'CP/CS Completed'` was refused with
  *"without the governance evidence that stage requires: ['cp_cs_completion']"*. The collection now
  files it between the approval and the transition, citing the **checklist id** as `decision_ref`;
  the Register proves the checklist is `Approved`, belongs to that lending line, and was approved by
  a different checker than its preparer, then GENERATES the provenance from it
  (`workflow_id = "cpcs:{id}"`, `run_id = checklist_version`) — which is why, unlike
  `executed_agreement`, no `sha256` / `workflow_id` / `run_id` is sent. Corrected the docs that
  claimed the approval minted it.

- **Lending sanction fan-out: send only fields the lending line has.** The fan-out reused the
  DEAL's `extra` payload, which carries `product_type` — a Deal field. `LendingUpdate` is
  `extra="forbid"`, so the PATCH came back 422 and the activity retried indefinitely (attempt 8+),
  leaving the line at `Data Awaited`. It now builds its own `line_extra` (`rm` only); verified that
  every field the fan-out sends (`stage`, `rm`) exists on `LendingUpdate`.
  **Note:** Temporal records an activity's arguments in history when it is scheduled, so a run
  already stuck on the bad PATCH will keep retrying with the old payload. Rebuild the worker and
  start a NEW deal-structuring run — resuming the old one cannot pick up the corrected arguments.

- **Fixed the delegated-caller deserialisation that stalled every workflow that writes to the
  Register.** A live run of `DealStructuringWorkflow` failed on its FIRST `attach_evidence` with
  `AttributeError: 'dict' object has no attribute 'tenant'` and then retried forever, leaving the
  deal parked at `Note Circulated` with no evidence on file. Cause: Temporal's payload converter
  cannot always resolve the `CallerContext` annotation (with `from __future__ import annotations`
  every hint is a string), so it hands the activity a plain `dict` — and `_client()` accessed
  `caller.tenant` directly. `_as_caller()` now normalises either shape (ignoring unknown keys, so
  an older or newer payload can never break a running worker) and `_client()` calls it first. Every
  `caller.*` access lives inside `_client`, so the single fix covers all activities. Verified
  against the exact payload from the failure: dict → CallerContext, passthrough, None and junk all
  behave. This was never caught because the workflow tests use mocked activities and a
  time-skipping server — the real converter only runs against a live worker.
- **E2E collection: two client-side fixes found by running it.**
  - The orchestrator's `GET /v1/workflows/{id}` requires a **verified** identity (an OIDC bearer)
    and answers 401 to a dev `X-User-Email`, even though the committee-decision write on the same
    headers succeeds. Those two status reads are replaced by bounded **polls against the Register**
    (`/v1/deals/{id}`, `/v1/lending/{id}`) that re-run themselves via `setNextRequest` up to 15
    times with a short pause — which also absorbs Temporal's asynchrony. (Polling loops only in the
    Collection Runner.)
  - `executed_agreement` is governance evidence and must carry provenance — the Register refused it
    with *"must cite its workflow_id and run_id"*. Both fields are now sent.

- **A committee decision now sanctions the deal AND its lending facility (correctness fix).** The
  lending line could never reach `Sanctioned`, which made `CP/CS Completed`, `Ready for
  Disbursement` and `Disbursed` unreachable — the entire handover feature set was
  effectively dead. Cause: `DealStructuringWorkflow` filed evidence and advanced the stage on the
  **Deal** only (every `attach_evidence` used `"Deal"`/`"Lead"`, every `advance_stage` used
  `"deals"`), while the Register binds a decision to its subject
  (`_verify_committee_decision` refuses "a different subject"). So Lending's own evidence gate had
  no possible producer.
  - **Orchestrator**: when recording the committee decision it now ALSO records a subject-bound
    decision for each of the deal's lending lines, keyed `{workflow_id}:lending:{line_id}`, carrying
    the deciding human's committee authority — which the workflow, a service principal, could never
    supply. Best-effort per line: a line that cannot be recorded is simply not sanctioned, and the
    deal outcome still stands.
  - **Workflow**: after the deal is Sanctioned, `DealStructuringWorkflow` walks each lending line to
    `Note Circulated`, files `credit_committee_approval` + `sanction_letter` against the **Lending**
    subject citing that per-line decision, then advances the line to `Sanctioned`.
  - **New activity** `find_lines_for_deal(resource, deal_id, caller)` (registered on the worker), and
    **`deal_id` is now a whitelisted filter** on lending / syndication / asset-monetisation — the
    fan-out needs it, and the UI wants it.
- **The whole platform is reachable through the one public door.** The gateway now prefix-routes
  **`/access`** to the Access service (injecting Access's own credential, as it already did for
  `/atlas`, `/vocx`, `/pulse`, `/orchestrator`). User provisioning no longer needs the direct
  `:8002` port, so a client never has to step outside the edge.
- **`postman/PRISM_E2E_Full.postman_collection.json` (new, 58 requests / 12 folders).** Every
  request enters at `https://<host>:8443`; Postman presents **no backend api key** (the gateway
  injects each upstream's). All three product lines reach terminal state — Lending
  `Disbursed` via the Temporal committee decision, Syndication `Disbursed`, Asset
  monetisation `Closed` — with real maker-checker on CP/CS and the handover. Four requests must
  fail (unknown filter, lead→`Converted`, hand-typed `Sanctioned`), proving the gates. Generated by
  `scripts/gen_e2e_full.py`; all 32 request bodies validated against the frozen register +
  orchestrator specs (fields, maxLength, regex patterns, nested array items).

- **The edge now speaks HTTPS (self-signed for local/demo).** TLS terminates at NGINX, so no
  client talks to PRISM in plaintext.
  - `scripts/gen_dev_certs.sh` generates a self-signed pair into `deploy/nginx/certs/`, with
    Subject Alternative Names for `localhost`, `127.0.0.1`, `::1`, `nginx` and `prism.local` (a
    cert without SANs fails verification even when trusted). Also exposed as `make certs`.
  - **nginx**: `:443` terminates TLS (TLSv1.2/1.3, HTTP/2) and `:80` now serves **only** a 301 to
    HTTPS plus the health probes, so plaintext cannot be used by accident. Compose publishes
    `8443:443` (the front door) and `8080:80` (redirect), and mounts the certs read-only. HSTS is
    deliberately left off while the cert is self-signed — it would pin browsers to HTTPS for
    `localhost` and break later local debugging.
  - **Private keys are gitignored** (`deploy/nginx/certs/*`, keeping `.gitkeep` + a README that
    documents the two expected paths). Production mounts a CA-issued pair at the same paths — or
    cert-manager provides them in Kubernetes — with no `nginx.conf` change.
  - Postman/`docs` updated for the self-signed cert: turn off SSL verification, or trust
    `deploy/nginx/certs/tls.crt`. `docs/WSL_DEPLOY.md` gains the cert step, TLS verification
    commands and matching troubleshooting.

- **Postman: routed through the NGINX edge, plus a UI-facing CRUD collection.** Fixes two real
  defects in the generated environment and adds the collection a PRISM UI developer actually needs.
  - **Routing fix (was broken).** `orchestratorUrl` pointed at the **gateway's** own port
    (`:8001/orchestrator`) rather than the public edge. Everything now enters at one contact
    point — `baseUrl = https://localhost:8443` and
    `orchestratorUrl = https://localhost:8443/orchestrator` — matching how the platform actually
    routes: the **edge forwards every request to the gateway**, and the **gateway** routes by path
    prefix (`/atlas`, `/vocx`, `/pulse`, `/orchestrator` → those services, stripping the prefix;
    anything else → the Register behind the RBAC gate). `registerDirectUrl` (:8000) /
    `orchestratorDirectUrl` (:8006) are kept for debugging only — they bypass the gate.
  - **Credentials are injected, not sent (corrected).** The gateway **strips** any client
    `X-API-Key` and injects the correct scoped upstream credential itself, so Postman no longer
    sends one — `X-API-Key` ships disabled, for direct-port debugging only. Likewise
    `X-User-Roles` is **not** trusted at the edge (the gateway resolves roles from the **Access**
    service), so the guide now says to change the *user* rather than the roles header. Added
    `bearerToken` for the OIDC path, which is the real identity once an issuer is configured.
  - **`PRISM_UI_CRUD.postman_collection.json` (new, 158 requests / 20 folders).** Table CRUD only,
    one folder per table, **every request through the edge** — the same path the browser takes, and
    the only one where the gateway actually authorizes the call. Governance operations (CP/CS,
    handover) are deliberately excluded: the UI reaches those through the workflow plane's
    maker/checker pair, not plain CRUD.
  - **Identity headers on Register requests.** `X-User-Email` / `X-User-Roles` are now sent
    alongside the API key, so the RBAC matrix and record scope are observable from Postman: set
    `userRoles` to `BDRM` and scoped operations refuse another RM's records. Added distinct
    `makerEmail` / `checkerEmail` / `seniorRoles` so the CP/CS and handover maker-checker controls
    can be exercised (self-approval must 403). Removed the stale
    `Register.postman_environment.json`, and retired the superseded Register-only generator
    (`services/register/scripts/gen_postman.py`) — its `make postman` target now runs the
    repo-level generator, so it can no longer clobber the full collections.
  - **`docs/POSTMAN.md` (new).** How to use all three collections: selecting the environment (the
    usual cause of unresolved `{{variables}}`), which host serves which plane, per-plane
    credentials, the six-operation contract every table follows, the two-person maker-checker
    sequence, chaining ids, `If-Match` / `Idempotency-Key` / `X-Request-ID`, why sample bodies must
    be replaced, and a troubleshooting table.
  - **`docs/ARCHITECTURE.md` §6 — VocX identity.** Documents that VocX is a capture surface, not an
    authority, in both shapes it ships as (a button inside the PRISM UI, where the signed-in user's
    token and roles are already in hand; or a standalone field app against the same OIDC issuer).
    The rule — **VocX proposes, the user approves, the Register decides and writes** — with a
    per-action/per-record decision table and an honest status table: the human path already enforces
    tenant + role + record scope + lifecycle, but VocX still writes as `svc_vox` without propagating
    the verified user, so record scope cannot bind on that path (open gap, with the touchpoint
    review/approve step).

- **Postman collections now cover the full REST surface (Register + Orchestrator).** The previous
  collection was Register-only and missing the workflow plane. `scripts/gen_postman.py` now generates
  **from the frozen OpenAPI specs** (`docs/openapi/*.json`, not by importing the services) into
  `postman/`: `Register.postman_collection.json` (186 requests — all CRUD + evidence, decisions, CP/CS
  checklists, handover packages), `Orchestrator.postman_collection.json` (14 requests — every
  workflow-plane endpoint incl. **CP/CS checklist** and **Advaya handover prepare + approve**), and a
  shared `PRISM.postman_environment.json` (`baseUrl` → Register, `orchestratorUrl` → gateway
  `/orchestrator`). Request bodies are sampled from the schemas (nested objects like document refs and
  checklist items filled in, not left empty). `scripts/export_openapi.sh` regenerates the collections
  alongside the specs so they never drift. The stale single-service `Register.postman_environment.json`
  was removed. (access/gateway/VocX/PULSE/ATLAS are service-internal and intentionally not in the
  collections; the gateway is a transparent proxy for the two specs above.)

- **CP/CS Temporal workflow (8th) + deployed compose E2E harness.**
  - **`CpcsChecklistWorkflow`** — the 8th workflow. The maker's phase records the authoritative CP/CS
    checklist through the Register (`activities.prepare_cpcs_checklist`); it's exposed business-facing
    via the orchestrator (`POST /v1/workflows/cpcs-checklists` [maker], `…/{id}/approve` [checker,
    senior authority, different person]) and mapped at the gateway. Registered on the worker;
    workflow test added (skips offline like the other Temporal tests).
  - **Deployed E2E.** `scripts/e2e_smoke.sh` runs against a live compose stack (real PostgreSQL +
    Temporal + all services): health checks, Register CRUD, the CP/CS maker-checker end-to-end
    (prepare → self-approval refused → different-checker approve → Approved), and the handover
    endpoint's precondition gate. `.github/workflows/e2e.yml` brings the stack up with `docker compose`
    and runs it in CI. Compose fix: the orchestrator now gets `WORKFLOWS_REGISTER_BASE_URL` (needed
    for the durable decision + handover-approval calls it makes to the Register).
  - **WSL runbook** (`docs/WSL_DEPLOY.md`) — one-command bring-up + smoke on Docker Desktop/WSL2.
    OpenAPI + Postman regenerated for the new CP/CS orchestrator routes.

- **Handover maker-checker enforced, package integrity verified, CP/CS waiver/CS-deferment controls,
  frozen OpenAPI contracts.** Consolidated milestone hardening the handover + CP/CS operations.
  (Pre-release: migration 0016 amended in place as the schema baseline.)
  - **Real two-person maker-checker (P1).** The handover is now two phases. A MAKER *prepares* the
    package (`POST /v1/internal/handover-packages`) in a **Prepared** state — this no longer advances
    the stage. A DIFFERENT CHECKER *approves* it (`POST /v1/internal/handover-packages/{lending_id}/approve`),
    which freezes the package and advances the stage transactionally. Both identities are resolved
    from the AUTHENTICATED context (never submitted names), and the Register REQUIRES the checker's
    user id to differ from the maker's — one person can no longer initiate and approve. The
    orchestrator exposes both as `POST /v1/workflows/advaya-handover` (maker) and
    `POST /v1/workflows/advaya-handover/{lending_id}/approve` (checker), each senior-authority-gated;
    gateway mappings added.
  - **Package integrity + real document (P1).** `executed_document_refs`, `delivery_method` and
    `recipient` are now REQUIRED. The executed-document references are RECONCILED against the on-file
    `executed_agreement` evidence (the agreement's digest must appear among them), and the CP/CS
    checklist version is RECONCILED against the approved checklist that minted `cp_cs_completion`
    (mismatch refused). The package MANIFEST is generated and its digest computed **server-side**
    (callers can't submit a digest), stored, and returned by the download endpoint — which
    self-verifies the digest against the stored document. An empty/partial package can no longer
    advance the stage.
  - **CP/CS waiver + CS-deferment controls (P1).** Checklist items now carry a `condition_type`
    (**CP** vs **CS**); a checklist must have ≥1 item. Waiving or deferring a condition requires
    senior authority (Credit Head/Management/Admin) — a non-senior maker is refused. A **Waived**
    item requires a reason; a CP may be **Deferred as CS** only with a reason AND an `expiry_date`
    (a CS cannot be deferred). A completed checklist may not leave a required CP outstanding.
  - **Frozen OpenAPI contracts (P1).** `docs/openapi/{register,orchestrator,gateway}.openapi.json`
    are generated from the live apps and committed for the ATLAS/Node.js team, with
    `scripts/export_openapi.sh` to regenerate. The Postman collection is regenerated to cover the new
    endpoints.
  - Tests: rewritten `register/test_handover.py` (two-phase maker-checker + package integrity) and
    `register/test_cpcs.py` (waiver/CS-deferment); updated the workflow prepare-only test + mock.
  - **Still open (reviewer's program, deferred):** a dedicated CP/CS Temporal workflow (the CP/CS
    operation is exposed as a business-facing Register/orchestrator operation for now); a
    deployed live-Temporal E2E (the time-skipping test server isn't available in this sandbox — the
    register handover/CP/CS flow is exercised end-to-end against real Postgres).

- **Operationally complete handover: durable package, authenticated operation, disabled dormant path,
  authoritative CP/CS.** Completes the three handover P1s so `Disbursed` is a real,
  provable operation — not just a stage change.
  - **Durable, immutable handover PACKAGE (P1-1).** New `advaya_handover_packages` aggregate
    (migration 0016): handover id/timestamp, lending+deal ids, the AUTHORITATIVE facility + proposed
    drawdown amount/date (snapshotted from the Lending row server-side, never trusted from input),
    CP/CS checklist version, executed-document references+hashes, exported package reference+digest,
    initiator+approver, delivery method/recipient, notes, and a full snapshot. Created transactionally
    via `POST /v1/internal/handover-packages` (register `handover.py`): it loads the line, confirms
    `Ready for Disbursement`, re-verifies CP/CS + executed-document evidence, writes the immutable
    snapshot, and ONLY THEN advances the stage. A trigger blocks DELETE and every UPDATE except a
    one-time set of the manual `advaya_reference`. So the record proves WHAT was handed over.
  - **Authenticated handover operation (P1-2).** New orchestrator `POST /v1/workflows/advaya-handover`
    — loads the Lending record server-side, confirms `Ready for Disbursement`, uses authoritative
    amounts (not workflow inputs), requires **Credit Head / Management / Admin** authority (fresh via
    Access; maker+checker recorded), and starts `AdvayaHandoffWorkflow`, which calls the package
    endpoint. Exposed to the workspace via `GET /v1/lending/{id}/handover-package` and
    `POST …/download`; gateway mapping added. The workflow no longer does a bare stage PATCH.
  - **Dormant Advaya acknowledgement path DISABLED by default (P1-3).** `Disbursement Pending` is
    removed from the current lifecycle — `Disbursed` is now the terminal. A default-off
    `REGISTER_ADVAYA_INTEGRATION_ENABLED` flag gates the whole ack path: the internal
    `/v1/internal/advaya-handoffs` router is not registered, `attach_advaya_evidence` is not in the
    workflow service's grant, the `advaya_acknowledgement` attach is refused as disabled, and startup
    fails closed if the flag is on without a configured endpoint. Enabling it re-arms everything
    together for a future real integration.
  - **Authoritative CP/CS checklist + maker-checker.** New `cp_cs_checklists` aggregate: a maker
    prepares/completes it, a DIFFERENT checker approves it (frozen once terminal). `cp_cs_completion`
    evidence is now VERIFIED against an `Approved` checklist (`evidence.py::_verify_cpcs_checklist`,
    verify-source `cpcs`) — no longer caller-attached.
  - **Proposed vs actual disbursement fields.** Lending gains `proposed_disbursement_amount` /
    `proposed_disbursement_date` (the drawdown PRISM proposes, gated at `Ready for Disbursement`); the
    pre-existing `disbursed_amount` / `disbursement_date` are reserved for a real disbursement
    confirmation and never set by PRISM.
  - **Legacy import mapping.** The governed XLSX importer maps ATLAS-era `Documentation` →
    `CP/CS Completed`; `Disbursed` imports verbatim (a Disbursed row's amount/date
    become the proposed drawdown), so historical spreadsheets load into the current vocabulary.
  - New tests: `register/test_handover.py`, `register/test_cpcs.py`, updated `test_evidence`,
    `test_policy_enforcement`, `test_import`, `test_rbac_writes`, `workflows/test_business_workflows`.

- **Honest disbursement lifecycle: PRISM hands a facility OVER to Advaya and never self-disburses.**
  With no Advaya integration planned, PRISM must not mark a loan `Disbursed` on its own authority.
  The post-sanction credit pipeline is renamed for the real-world work at each milestone and the
  synthetic self-disbursement is removed:
  - **New stage chain** (Deal & Lending share it):
    `Sanctioned → CP/CS Completed → Ready for Disbursement → Disbursed →
    Disbursement Pending`. The old vague `Documentation` / `Disbursed` labels are gone (Syndication
    keeps its own `Disbursed` status — unchanged). `Disbursed` is PRISM's honest
    TERMINAL: the last state it can assert on its own authority.
  - **Gates.** `CP/CS Completed` requires `cp_cs_completion` + `executed_agreement` evidence;
    `Ready for Disbursement` requires the `disbursed_amount` + `disbursement_date` mandatory fields;
    `Ready for Disbursement` / `Disbursed` / `Disbursement Pending` are row-locked to
    senior credit authority (Admin / Management / Credit Head). `Disbursement Pending` (Advaya has
    taken the package up) is reachable ONLY on a real, verified `advaya_acknowledgement` — which
    nothing can produce until Advaya is integrated, so a facility honestly rests at the
    terminal and onward states are never fabricated.
  - **Workflow.** `AdvayaHandoffWorkflow` now performs the single handover hop
    `Ready for Disbursement → Disbursed` (no Advaya call, no fabricated acknowledgement);
    the `advaya_handoffs` record + verified-ack machinery is retained, dormant, as the ready hook for
    a future Advaya integration.
  - **Vocabulary + import.** `STAGE_VOCAB`, the `Lending Stage` / `Terminal (Lending)` reference
    dropdowns, and the `LendingStage` enum are updated together (the vocab-vs-dropdown drift test
    guards them). The governed XLSX importer keys on the new vocabulary. NOTE: legacy ATLAS-era
    spreadsheets that carry the old `Documentation` / `Disbursed` lending labels are not yet mapped
    to the new stages — that stage-label migration is a follow-up.
  - Tests updated across `evam-backend-core`, register (`test_policy_enforcement`, `test_rbac_writes`,
    `test_import`) and workflows to walk the new chain and assert the honest terminal.

- **Round M foundation milestone: committee decision is now signal-verified, the Advaya
  acknowledgement is authoritative, CP/CS is enforced, and the control docs are corrected.**
  - **Committee verification (P1).** The Deal-Structuring workflow no longer re-records the decision
    with the initiator context and no longer trusts the signal. `record_committee_decision` is
    removed; a new `verify_committee_decision(deal_id)` activity reads the AUTHORITATIVE decision the
    orchestrator persisted (fresh-authorized, single-winner) and derives the outcome, approver, note
    AND references from it — rejecting missing / cross-subject / non-terminal records. The
    `committee_decision` signal is a wake-up only; a spoofed/direct signal is ignored and the run
    keeps waiting (→ TimedOut). Decision references (`committee_reference`,
    `sanction_letter_reference`) are carried on the decision record (migration 0014). New tests:
    approved/rejected via the record, and a spoofed-signal-without-a-record → TimedOut.
  - **Advaya acknowledgement is authoritative (P1).** A new immutable, single-winner `advaya_handoffs`
    record (migration 0015; handoff key, payload digest, status, ack id; UPDATE/DELETE-blocked;
    fail-closed RLS) with a service-only API (`/v1/internal/advaya-handoffs`). `advaya_acknowledgement`
    evidence is now VERIFIED against an `Accepted` handoff for the same Lending line with a matching
    payload digest (provenance generated from the record) — so Admin/Management can no longer invent
    workflow/run values to satisfy the disbursement gate. A new `AdvayaHandoffWorkflow` performs the
    handoff (idempotent on the key), records the outcome, files the verified ack, and advances to
    `Disbursed`. New tests: invented/rejected/wrong-digest handoffs refused; single-winner handoff
    record; handoff workflow disburses only via the verified ack.
  - **CP/CS enforced (P1).** Lending `Disbursed` now requires `cp_cs_completion` in addition to
    `executed_agreement` + `advaya_acknowledgement`.
  - **Control docs corrected.** FOUNDATION_SPEC / IMPLEMENTATION_MATRIX / SCENARIO_CATALOGUE
    re-baselined and the stale claims fixed (executed-doc gate IS wired; Advaya contract IS frozen;
    committee signal IS verified).
  - Still open (matrix): committee quorum/multi-member; the Advaya handoff TIMEOUT branch +
    orchestrator start endpoint; CP/CS waiver state model (mandatory/waived/pending/completed +
    waiver authority/reason/expiry); OCR maker-checker; CIPHER.

- **Milestone: freeze the Engagement + Advaya contracts and gate money-movement on executed docs +
  Advaya acknowledgement.**
  - **Advaya boundary FROZEN** (`FOUNDATION_SPEC.md` §11): ownership boundary, handoff preconditions,
    idempotent handoff key, the `advaya_acknowledgement` evidence kind, the Disbursed gate, and the
    timeout/duplicate/retry/rejection semantics the handoff workflow must implement.
  - **Engagement model FROZEN by decision** (§1): the Deal is the engagement unit; no separate
    `Engagement` table in Release 1 (a Company's engagement = the grouped view of its Deals). Rationale
    + the condition under which to revisit are documented.
  - **New evidence kinds** `advaya_acknowledgement` (op `attach_advaya_evidence`, reserved to the
    Advaya-handoff service / Ops / Management / Admin) and `cp_cs_completion`; both governance-grade
    (digest + run provenance).
  - **Lending `Disbursed` is now evidence-gated** on `executed_agreement` + `advaya_acknowledgement`
    (`policy.EVIDENCE_FOR_STAGE`), so money moves for humans AND services only once the executed
    facility agreement is on file and Advaya has acknowledged the handoff. Enforced by the shared
    `check_write` on the generic PATCH and the change-request approval path. Tests: the real-lending
    route test now proves Disbursed is refused without the evidence and allowed with it; the ebc
    single-authority test covers the gate.
  - Still open (matrix): the `AdvayaHandoffWorkflow` + activity + orchestrator endpoint that DRIVE
    the handoff and produce the ack evidence; the `cp_cs_completion` stage gate; qualification→
    conversion gate; OCR/CIPHER/fraud.

- **Gate-1 foundation freeze + Milestone: the three business workflows are now operationally
  exposed and the Credit Committee decision is fresh-authorized and persisted before signalling.**
  - **Docs:** `docs/FOUNDATION_SPEC.md` (frozen shared contracts, code-grounded, gaps marked),
    `docs/IMPLEMENTATION_MATRIX.md` (consolidated backlog with Definition-of-Done columns + honest
    status + release/gate plan), `docs/SCENARIO_CATALOGUE.md` (business + governance scenarios with
    current coverage). These replace the per-ZIP review loop with milestone gates.
  - **Orchestrator endpoints** for the three workflows: `POST /v1/workflows/lead-qualifications`,
    `/deal-structurings`, `/document-collections` (auth-gated, verified initiator, fail-closed
    delegated identity, tenant-bound idempotent ids), plus `/{id}/committee-decision` and
    `/{id}/document-received` signal endpoints. Gateway route-operation mappings added for all five.
  - **Committee decision governance.** `/{id}/committee-decision` re-checks committee authority
    (Credit Head/Management/Admin) FRESH via Access at decision time, DURABLY records a
    single-winner, subject-bound committee decision (provenance server-set) BEFORE signalling the
    Deal-Structuring workflow — so the Round-L evidence gate verifies the sanction against it and a
    raw Temporal signal alone cannot manufacture a committee outcome. `WorkflowDecision` gained the
    `committee` kind + subject binding in Round L; this wires the front door to it.
  - **Tests:** orchestrator auth-gating for every new endpoint (no verified identity → 401, bad key
    → 401) and gateway route classification for all five routes. Still open (tracked in the matrix):
    committee quorum/multi-member, OCR/CIPHER/CP-CS/Advaya, broader evidence gates, UI.

- **Round L — governance provenance is now VERIFIED, not just recorded; committee decisions are
  durable; and revocation/supersession are integrity-checked.** Closes the "provenance is a caller
  assertion" bypass the Round K review found.
  - **Committee/sanction evidence is verified against a durable decision.** ``workflow_decisions``
    gains ``subject_type`` / ``subject_id`` / ``run_id`` (migration 0013) so a decision can be a
    single-winner Credit Committee decision bound to a specific Deal/Lending, recorded only by
    committee authority (Credit Head / Management / Admin) through the workflow plane. Attaching a
    ``credit_committee_approval`` / ``credit_committee_rejection`` / ``sanction_letter`` record now
    cites ONLY a ``decision_ref``; the Register RESOLVES it against that decision and refuses unless
    the outcome matches (Approved/Rejected), the tenant + subject match, and the decision was
    recorded by committee authority — then GENERATES the evidence's provenance (workflow/run/decider)
    from the record. Invented, mismatched, rejected and cross-subject decisions are all refused, and
    a partial unique index enforces one evidence row per (decision, kind) — no duplicate manufacture.
  - **The Deal-Structuring workflow records the decision before filing evidence.** A new
    ``record_committee_decision`` activity persists the committee outcome as a durable, single-winner
    record (the same pattern Lead Conversion uses) BEFORE any evidence is attached; the evidence then
    verifies against it. So a raw Temporal signal alone can no longer manufacture a committee
    outcome — the Register rejects evidence with no backing decision.
  - **Revocation / supersession integrity.** Attachment, listing, revocation and supersession now
    share ONE authorization path that reloads the subject and enforces a SCOPED caller's row scope
    (a FULL grant, Admin/Management, or a named service pass) — so listing and revoking are no longer
    open to any same-tenant principal, and an out-of-scope revoke/list is refused. Supersession
    requires the prior row to be the SAME tenant, subject AND evidence_kind and currently valid (a
    scoped document authority can no longer "supersede" — and thereby invalidate — committee
    evidence). Revocation locks the evidence row and rejects a repeated/contradictory terminal status.
  - **Tests.** Provenance verification (nonexistent / rejected / cross-subject / non-committee-
    authority decisions refused; genuine decision accepted; provenance copied from the record;
    one-to-one uniqueness), and revocation/supersession integrity (cross-kind supersession refused,
    out-of-scope revoke/list refused, double-revoke refused). The ordered-sequencing and
    change-request tests seed a real committee decision before walking through Sanctioned.

- **Round K — governance evidence is now trustworthy: authorised by kind, bound to provenance, and
  revocable.** Closes the "any identified principal can manufacture sanction evidence" bypass the
  Round J review found, and hardens evidence authority.
  - **Attachment is authorised BY KIND.** A new shared registry
    (``evam_backend_core.evidence``) maps every evidence kind to the RBAC operation a caller must
    hold. Four operations were added — ``attach_committee_evidence`` / ``attach_sanction_evidence``
    (reserved to Credit Head / Management / Admin and the workflow service),
    ``attach_document_evidence`` and ``attach_qualification_evidence``. So a committee approval or
    sanction letter can no longer be minted by an ordinary RM/Analyst or an unrelated service —
    ``POST /v1/evidence`` runs ``enforce_operation`` for the kind's op (fail-closed for both users
    and named services), and an anonymous unnamed key is refused outright. Arbitrary
    ``evidence_kind`` strings are rejected (controlled vocabulary, with a controlled
    ``document:<name>`` prefix).
  - **Bound to a real subject, scope and provenance.** The subject must exist and be a type the
    kind allows; a SCOPED authority may only attach to a subject in their scope. Governance-grade
    kinds (committee/sanction/executed) additionally REQUIRE an integrity digest (``sha256``) AND a
    binding to the authoritative Temporal run + decision (``workflow_id`` / ``run_id`` /
    ``decision_ref``) — a free-typed committee record is refused (422).
  - **Immutable but revocable.** Evidence rows stay write-once, but a mistaken or fraudulent record
    is neutralised by APPENDING a terminal status to a new append-only ledger
    (``governance_evidence_status`` — migration 0012, fail-closed RLS, UPDATE/DELETE-blocked):
    ``POST /v1/evidence/{id}/revoke`` marks it ``Revoked`` / ``Invalidated`` (and supersession marks
    the prior row ``Superseded``). The policy loader now consumes only CURRENTLY-VALID evidence, so
    a revoked committee approval no longer satisfies the sanction gate while its history is
    preserved. The evidence gate is enforced identically on the generic PATCH and the change-request
    approval path.
  - **Workflows file provenance.** The ``attach_evidence`` activity now binds each governance record
    to this run's ``workflow_id`` / ``run_id`` and a committee ``decision_ref``, with an integrity
    digest, so the Deal-Structuring workflow's committee/sanction evidence is traceable to the run
    that produced it. New authorization/provenance/revocation tests (RM and Analyst refused,
    unknown kind refused, wrong subject type refused, missing digest/provenance refused, phantom
    subject refused, out-of-scope subject refused, revoked evidence no longer satisfies the gate).

- **Round J — reconciliation is safe under concurrency, waived records stay out of operational
  reads, and evidence-based lifecycle gates land with the first business workflows.** Closes the
  three P1s the Round I review left open.
  - **Concurrent resolution can no longer leave a wrong subject flag.** Resolving a reconciliation
    item now SERIALISES on the business record: it locks every open item for the
    ``(tenant, subject_type, subject_id)`` set ``FOR UPDATE`` in a deterministic id order (which
    also covers the target item), then locks the subject row, then recomputes the flag against the
    settled set — so two admins closing different items on the same subject queue instead of racing,
    and the ordered lock acquisition avoids a deadlock. Assignment and closure are idempotent via an
    optional ``If-Match`` item version (a stale version → 409). New tests fire two simultaneous
    resolutions (``asyncio.gather``) and assert the final flag is correct, and that a stale
    ``If-Match`` is refused.
  - **Waived incomplete records are excluded from routine reads by default.** Reconciliation now
    has THREE operational classes — ``NULL`` (complete, visible), ``Required`` (hidden), and
    ``Waived`` (a deliberate senior exception, ALSO hidden). The centralised exclusion predicate
    hides every still-flagged record (only ``NULL`` is operationally complete), so a waived-but-
    incomplete Disbursed line can no longer silently enter disbursed totals or trigger downstream;
    it surfaces only under an explicit Admin/Management inclusion, still marked ``Waived``.
  - **Waiver requires designated senior authority.** A waiver keeps an incomplete record in the
    business of record, so it is now reserved to Management (not any single Admin operator); a plain
    Admin waiver is refused (403). Reconciliation list/assign/resolve require an Admin **or**
    Management identity (never a service).
  - **Evidence-based lifecycle gates (P1-C).** A new gate in the shared policy engine
    (``EVIDENCE_FOR_STAGE`` + ``evidence_error``, wired into ``check_write``) refuses a sensitive
    transition until the IMMUTABLE governance evidence that stage requires is on file — for humans
    AND services alike. Seeded on the sanction milestone: a Deal/Lending line reaches ``Sanctioned``
    only once both the Credit Committee approval AND the sanction letter are recorded. Evidence
    lives in a new append-only ``governance_evidence`` table (migration 0011, fail-closed RLS, a
    trigger that rejects UPDATE/DELETE) with an attach/list API (``/v1/evidence``); the gate is
    enforced on the generic PATCH transition AND the change-request approval path (no bypass). The
    only way past a missing-evidence gate is an audited break-glass reserved to Admin/Management
    (``X-Evidence-Break-Glass`` justification header), recorded in the audit log. A no-op
    re-assertion of the stage a row already holds does not trigger the gate (so reconciliation's
    re-verification of an existing stage still works).
  - **First business workflows started.** Three durable Temporal workflows now orchestrate the
    governance work and file the evidence the gate requires: ``LeadQualificationWorkflow`` (records
    the qualification review as evidence and hands off), ``DealStructuringWorkflow`` (walks the
    ordered pipeline, circulates the credit note, waits for the Credit Committee decision by signal,
    then FILES the committee-approval + sanction-letter evidence and advances to ``Sanctioned``
    through the Register's normal API — which accepts it precisely because the evidence now exists),
    and ``DocumentCollectionWorkflow`` (collects the required documents by signal and files the
    executed-agreement evidence when complete). New ``attach_evidence`` / ``advance_stage`` /
    ``get_resource`` activities (evidence attach is idempotent); registered on the worker. Tests
    prove the structuring workflow files evidence BEFORE it can sanction (and a rejection never
    does), and that an ``advance_stage`` to Sanctioned is refused until the evidence is present.

- **Round I — reconciliation is closed off as a write bypass, and the exclusion is consistent
  everywhere.** Closes the reconciliation-safety defects the review found in rounds G/H.
  - **No inline write bypass.** The resolve endpoint no longer accepts an inline ``corrected``
    (or any business field) — that path applied arbitrary attributes with ``setattr``, skipping the
    update schema, the policy engine, field/row locks, optimistic locking and history. A record is
    now corrected only through its normal, policy-enforcing update API; resolution merely VERIFIES
    (all declared missing fields present AND the complete ``policy.check_write`` accepts the record
    at its current stage) and is refused otherwise. Immutable/system fields can't be touched at all
    (``extra='forbid'``).
  - **Exclusion is centralised and applied to every read path.** A single predicate now hides
    still-``Required`` records from the generic list, the **single-record GET** (404, fail closed
    for services — a known id can't fetch it), and the **Excel / JSON / counts exports**. Only an
    Admin may include them, explicitly, via ``include_reconciliation=true``; services never can.
  - **Waived stays distinct.** A waiver now persists ``reconciliation_status='Waived'`` on the
    subject (not cleared to look complete) — it remains visible but marked, a deliberate exception,
    never equivalent to fully reconciled.
  - **Multiple-item flag keyed correctly.** The remaining-open-item check now matches
    ``subject_type`` + ``subject_id`` (ids live in separate tables), so a different resource that
    happens to share a uuid can't hold — or wrongly clear — another's flag.

- **Round H — reconciliation resolution now proves the fix, and unresolved records are kept out
  of operational reads.** Closes the two reconciliation-safety P1s that Round G left open.
  - **Resolve must prove the data is corrected.** ``POST /v1/reconciliation/{id}/resolve`` no
    longer clears the flag on a note alone. For **Resolved**, every field the item flagged missing
    must now be present on the record (corrected via its normal, policy-enforcing API, or supplied
    inline as ``corrected``), and the record must pass ``policy.mandatory_field_error`` at its
    current stage — otherwise the resolution is refused (422). **Waived** is an explicit
    break-glass outcome that keeps an incomplete record and therefore requires a **ticket**. The
    audit event preserves the original imported values plus the before/after of the corrected
    fields.
  - **The subject flag clears only when nothing is left open.** Resolving one item no longer
    clears ``reconciliation_status`` while another ``Required`` item still exists for the same
    subject — a record with a second open issue stays flagged.
  - **Unresolved records are excluded from operational reads by default.** Every generic list now
    excludes rows flagged ``reconciliation_status='Required'`` (so they can't count toward
    disbursed/sanctioned totals or feed downstream processing). Services can **never** opt in (fail
    closed); only an Admin may, explicitly, via ``include_reconciliation=true``. They remain
    visible in the dedicated ``/v1/reconciliation`` work queue. Tests prove an unresolved record
    is absent from operational lists and returns only under the Admin opt-in.

- **Round G — reconciliation is now a persistent operational object, and import history is
  complete for every product line.** Closes two of the three follow-up P1s (the third — business
  evidence gates — is deferred to the workflow build, since it depends on the workflows that
  produce the evidence). Migration ``0010``.
  - **Persisted reconciliation (P1).** A retained-incomplete import row (``retain_incomplete=true``)
    now opens a durable ``import_reconciliation_items`` record — batch id + checksum lineage, the
    missing fields, the ORIGINAL imported values (preserved), an owner, and an open/closed status —
    AND flags the subject record ``reconciliation_status='Required'``, so it is excluded from
    "operationally complete" reads (the flag is exposed on every tracker's read model). New Admin
    endpoints list / assign / resolve the items (``/v1/reconciliation``); resolution is audited
    (``reconciliation.resolve``, preserving the original values) and clears the subject's flag. The
    information no longer lives only in the HTTP response / audit event.
  - **Complete, unified import history (P1).** One helper now records history for ALL four product
    lines (Deal gains a ``stage_history`` column; Asset Monetisation gains ``status_history``). A
    NEW historical row imported directly at an advanced stage gets an INITIAL ``null → stage``
    ``xlsx-import`` event; a MERGE that changes a stage records the transition — for Deal, Lending,
    Syndication and Asset Monetisation alike. Every event carries source + batch id + checksum +
    sheet + actor + timestamp, and the record always ends AT the value its final history entry
    names. Tests cover new + merge imports for every line.
  - **Deferred (P1, workflow-dependent).** Stage-specific business-evidence gates (document
    completeness, CIPHER appraisal, Credit Committee outcome, sanction conditions, Advaya
    acknowledgement) and their break-glass overrides require the workflows that generate that
    evidence; they land with each product line's workflow. The policy module already documents its
    mandatory-field rules as a seed.

- **Round F — real ORDERED lifecycle sequencing + imports that can't persist policy-invalid
  states.** Closes the two follow-up P1s: the graphs were any-to-any (stage-skipping), and the
  importer only warned on (still imported) mandatory-field violations.
  - **Ordered business transition graphs.** The any-to-any `_pipeline_graph` is replaced with real
    ORDERED graphs per product line (Deal/Lending credit pipeline; Syndication mobilisation;
    Asset-Monetisation). A step may only advance to the NEXT stage, step back one for
    refer-back/rework, go On Hold and resume, or move to a terminal outcome — so an API update or
    an approved request can no longer skip document/diligence/appraisal/committee/sanction gates
    (e.g. `Data Awaited → Disbursed` is now refused). Deeper workflow-generated-evidence gates land
    with each product line's workflow.
  - **Creation restricted to genuine ENTRY stages.** The creation allowlist is narrowed to the true
    start of each lifecycle (e.g. Deal/Lending only `Data Awaited`/`Diligence`; not
    `Note Circulated`/`Documentation`), and the same entry gate now applies to setting the FIRST
    stage of a stage-less row via PATCH — closing the NULL-source loophole where a row could jump
    straight to an advanced stage.
  - **Imports can no longer persist an incomplete terminal state.** A known stage missing its
    mandatory data (a Disbursed lending line with no amount/date) is now QUARANTINED by DEFAULT —
    the same state the interactive API rejects — instead of being imported with a warning. Retaining
    genuine historical-incomplete data is an explicit, audited override (`retain_incomplete=true`),
    and each retained row is flagged `reconciliation_status=Required` with its missing-field list and
    batch id so it is never treated as operationally complete.
  - **Import lineage + stage-history.** Every import now carries a batch id tying its accepted /
    quarantined / reconciliation rows and history events together. A MERGE import that changes an
    existing tracker's stage appends an `xlsx-import` event (source + batch id + timestamp) to the
    append-only history — an import-driven transition is recorded, not silently overwritten — and the
    changes are reported and audited.

- **Round E — authoritative lifecycle vocabularies + a governed spreadsheet-import path.**
  Closes the two follow-up P1s: creation protection was only a denylist, and the xlsx importer
  bypassed the policy authority entirely.
  - **Authoritative vocabularies, not a denylist.** ``STAGE_VOCAB`` now defines the complete legal
    stage/status set for Lead / Deal / Lending / Syndication / Asset Monetisation, mirrored from
    the ATLAS reference dropdowns (``REF_VALUES``) with a test that cross-checks the two so they
    cannot drift. An **unknown / free-text lifecycle value is rejected on every interactive path**
    (create, PATCH, approval) — including the case where it would be the FIRST stage of a row whose
    stage was still NULL (which the transition graph exempts).
  - **Explicit allowed-initial states (allowlist).** Creation is gated by an ALLOWLIST of
    intake/working states per product line, replacing the partial reserved-state denylist — so a
    resource can be born only in a working state; every governance outcome (Sanctioned, Disbursed,
    Closed) and terminal state (Rejected, Withdrawn, Dropped, Converted) is reached only through
    the flow or an approved transition.
  - **Full transition graphs for all four product lines.** Each product line now has a complete
    graph over its authoritative vocabulary: legitimate non-linear moves within the pipeline pass,
    unknown values are rejected, and a **terminal/committed state cannot be silently reversed**
    (e.g. a Disbursed line cannot go back to Diligence). Strict stage-by-stage GATING (must pass
    diligence before sanction) remains each product line's workflow's job.
  - **The spreadsheet importer is now governed.** ``POST /v1/import/atlas-xlsx`` requires a
    mandatory **reason** (and optional ticket), records the file's **SHA-256 checksum**, and writes
    an immutable ``mis.import`` audit event naming the importer, mode, checksum, reason, counts and
    the exceptions. Rows whose lifecycle value is **unknown are QUARANTINED** (skipped, surfaced in
    the response report and audit) rather than silently written; a KNOWN terminal state missing its
    mandatory data is imported but recorded as a **warning** for reconciliation (historical data
    may legitimately begin at a later stage — the governed exception, made explicit).

- **Round D — the shared policy engine is now UNAVOIDABLE, and creation obeys the lifecycle.**
  Closes two P1 policy bypasses: the change-request approval path and resource creation each
  enforced only a subset of the rules a direct PATCH does.
  - **One authority for every write path.** A single ``evam_backend_core.policy.check_write(...)``
    now runs the whole policy — transition validation, mandatory-fields-to-enter-a-stage,
    role/stage field locks and row locks — and returns a typed violation (``validation`` → 422,
    ``forbidden`` → 403). The direct PATCH (``_enforce_transition``), the **change-request
    approval** (``/v1/requests/{id}/approve``) and **resource creation** all call it, so no path
    can enforce a different (or no) policy. Authorization (locks, 403) is checked before data
    validation (422) so an unauthorised caller isn't handed hints about what a stage needs.
  - **Approval can no longer bypass mandatory fields.** Approving a change merges the current row
    with the proposed field and runs the full check — so a Lending line cannot be approved into
    ``Disbursed`` without ``disbursed_amount``/``disbursement_date`` on the row, and a Deal cannot
    be approved into ``Sanctioned`` without ``product_type``/``rm`` (these bind the approver, even
    Admin — they are data-completeness invariants, not permissions).
  - **Creation obeys the lifecycle.** A new ``RESERVED_INITIAL`` denylist stops a resource being
    born in a governance-terminal state — a Deal as ``Sanctioned``, a Lending line as
    ``Disbursed``, a Syndication as ``Sanctioned``, an Asset Monetisation in a terminal state —
    for humans and machines alike; those are reached only through the flow or an approved
    transition. Creation also applies the mandatory-field rules when a lifecycle value is
    supplied. (A NULL/unset stage is treated as an initial set, not a transition.)
  - **Scope note.** Full per-product transition GRAPHS for Deal / Lending / Syndication / Asset
    Monetisation are intentionally NOT added here: their real stage vocabularies are richer than
    any seed sample (e.g. Lending has ``Note Circulated``), and a fail-closed graph seeded from an
    incomplete vocabulary would reject legitimate stages. Those graphs land with each product
    line's workflow round, which owns its authoritative stage list; creation is meanwhile guarded
    by the reserved-state denylist (safe with an incomplete vocabulary).

- **Round C — close the two policy/redrive gaps flagged in review.**
  - **Product-line subject names now match the resource registry.** The policy stage map keyed
    on ``LendingTracker`` / ``SyndicationTracker`` (the ORM class names), but the Register passes
    the real ``subject_type`` strings ``Lending`` / ``Syndication`` — so ``stage_field_of`` returned
    ``None`` and every mandatory-field / field-lock rule for those two product lines silently
    no-op'd. Corrected to ``Lending`` / ``Syndication`` (``AssetMonetisation`` already matched),
    with a comment tying the keys to the registry and unit + **integration tests that PATCH the
    real ``/v1/lending`` and ``/v1/syndication`` routes** so the wiring can't drift again. Seeded
    the first rules for both lines while here: a **Lending** line cannot be marked ``Disbursed``
    without ``disbursed_amount`` + ``disbursement_date``; a **Syndication**'s committed
    ``amount_cr`` is locked at ``Sanctioned`` to Syn Head / Management / Admin.
  - **Redrive now requires — and audits — a reason and the previous failure.** ``POST
    /v1/internal/decisions/{id}/redrive`` takes a **mandatory non-empty ``reason``** (422 if
    absent/blank) and an optional ``ticket`` reference, and the immutable ``decision.redrive``
    audit event now records the reason, the ticket, and the **previous dead-letter cause**
    (captured atomically via a CTE before ``last_error`` is cleared) alongside the admin and the
    from/to transition. The client helper takes ``reason`` (required) and ``ticket``.

- **Round B — a shared stage/field policy engine, enforced centrally in the Register.** A new
  ``evam_backend_core.policy`` module is now the single server-side authority for the three
  lifecycle rules every PRISM workflow needs, so each workflow stops reinventing (and drifting
  on) validation:
  - **Transitions** — the legal status/stage graph. Re-exported from the existing
    ``ALLOWED_TRANSITIONS`` / ``transition_error`` / ``initial_status_error`` so callers depend
    on ONE module, not scattered copies.
  - **Mandatory fields to enter a stage** — a resource may not advance to a target status/stage
    until the fields that stage requires are present (in the change, or already on the row).
    Seeded so a Deal cannot reach ``Sanctioned`` without ``product_type`` and ``rm``.
  - **Role/stage field locks** — at a given stage a field may be edited only by the named roles
    (Admin is always break-glass). Seeded so a Sanctioned deal's ``rm`` can be reassigned only by
    Management/Admin.
  - **One enforcement chokepoint.** The Register applies all three in ``_enforce_transition`` on
    the generic update path, reading the current row ONCE for transition, mandatory-field and
    field-lock checks. The policy DATA is seeded conservatively for the Lead/Deal flows that
    exist today and is the documented extension point every subsequent workflow round adds its
    product line's rules to. Unit tests cover the evaluators; integration tests exercise the
    Register enforcement against live Postgres.

- **Round A — redrive is now an audited Admin action.** ``POST
  /v1/internal/decisions/{id}/redrive`` re-activates a financial decision, so it now requires a
  verified **Admin** identity in the delegated context (``svc_workflows`` is only the transport;
  a service key or a non-Admin human is refused), and it writes an **immutable audit event**
  (``decision.redrive``) naming the admin, the workflow and the from/to transition. The client
  helper takes the delegated Admin context via ``extra_headers``.

- **Security audit round 15h — reconciler durability hardening: backfill, lease fencing,
  no-false-dead-letter, unbounded retry for accepted decisions, and a redrive path.**
  - **Backfill (migration 0009).** The outbox is now seeded from every existing
    ``workflow_decisions`` row (``INSERT … SELECT … ON CONFLICT DO NOTHING``), so decisions
    accepted before the outbox existed (rounds 15–15f) become deliverable instead of being
    invisible orphans. Idempotent same-outcome replay ALSO re-ensures the outbox row.
  - **Lease fencing.** A claim now stamps a ``claim_token`` and returns it; a delivery update
    applies only where ``status='pending' AND claim_token`` matches. A stalled claimant whose
    lease expired can no longer regress a row another replica has re-claimed — and ``applied``
    is terminal (a stale completion is a reported no-op, never a corruption).
  - **No false permanent dead-letter.** A transient ``result()`` failure on a COMPLETED run now
    PROPAGATES (→ retry) instead of being coerced to "different outcome, dead". Dead-lettering
    happens only on an authoritative terminal mismatch (missing run, or a run that
    completed/closed with a different outcome).
  - **Accepted decisions retry indefinitely.** The attempt-count dead-letter cap is removed —
    a transient worker/Temporal outage no longer decides a financial outcome by exhausting a
    budget; running/transient cases retry until they resolve, surfaced via the aged-pending
    gauge.
  - **Audited redrive.** ``POST /v1/internal/decisions/{id}/redrive`` returns a dead-lettered
    delivery to pending (attempts reset) for operator recovery.

- **Security audit round 15g — the background decision outbox + reconciler, and the Helm
  embedded-placeholder fix.**
  - **Transactional decision-delivery outbox.** Recording a decision now ALSO creates a
    delivery row (``workflow_decision_outbox``, migration 0008) in the SAME transaction — so an
    accepted decision always has a durable "deliver me" record. The outbox is mutable (unlike
    the immutable decision), fail-closed RLS like every other tenant table, and carries
    ``status`` / ``attempts`` / ``next_attempt_at`` / ``leased_until`` for the reconciler.
  - **Background reconciler daemon** (``python -m app.reconciler``, a new small deployment).
    It scans every active tenant and, for each pending delivery: claims it with a **lease**
    (``SELECT … FOR UPDATE SKIP LOCKED`` — safe across replicas), re-delivers it to the
    workflow, marks it **applied** once the run has converted with that outcome, **retries**
    with backoff while the run is still running, and **dead-letters** it when the run closed
    without applying or attempts are exhausted. Aged-pending and dead counts are logged each
    sweep for metrics/alerting. New Register endpoints back it: claim, mark-delivery, stats,
    and an active-tenant list — all restricted to ``svc_workflows``.
  - **Helm embedded-placeholder bypass fixed.** The secret guard now rejects a value that
    CONTAINS ``REPLACE`` anywhere (not only as a prefix), so a composite key like
    ``svc_atlas:REPLACE-…,svc_vox:REPLACE-…`` no longer slips through. CI gains a positive
    render with every credential replaced and a targeted negative that leaves only the embedded
    service-key placeholder.

- **Security audit round 15f — transient signal recovery and comprehensive Helm secret
  validation.**
  - **Transient Temporal signal failures are no longer misreported as a closed workflow.** A
    signal ``RPCError`` is no longer assumed to mean "closed": the orchestrator re-describes and
    acts on the ACTUAL state — if the run is still RUNNING (a transport blip), it returns **503
    "decision persisted; retry delivery"** (a retry re-signals safely, and the run ignores a
    duplicate once decided) instead of a bogus "closed (RUNNING)" 409; only a genuinely closed
    run is reconciled (already-applied 200 vs a real 409).
  - **Every production credential is validated centrally.** A new umbrella template fails the
    render if ANY production credential is left as a ``REPLACE-*`` / ``change-me-in-prod``
    placeholder — gated by ``global.requireRealSecrets`` (ON in values-prod.yaml, OFF by default
    so dev/CI renders are unaffected). Each check is SKIPPED when an ``existingSecret`` is
    configured (the auditor's usability fix — a valid external Secret is never rejected for a
    stale inline value), and every path is read with ``dig`` so a deploy with real secrets always
    renders. The gateway's earlier inline REPLACE check (which ignored ``existingSecret``) is
    removed in favour of this.
  - **Positive + negative Helm render tests in CI.** The prod overlay renders cleanly with the
    guard off (positive), and — with the guard on — the shipped placeholders and a blank OIDC
    issuer both FAIL the render (negative), asserted in the CI helm job.

- **Security audit round 15e — decision delivery made idempotent + reconciling, fail-closed
  least privilege, CI privilege check, and Helm auth guards.**
  - **Idempotent, reconciling decision delivery.** ``approve``/``reject`` now reconcile against
    a closed workflow instead of returning a misleading error: if the run already COMPLETED with
    this decision's outcome (the signal landed but the caller lost the response and retried), the
    API returns the AUTHORITATIVE applied result (200 ``already_applied``); if the run closed in
    the tiny window after the RUNNING check but before the signal, the same reconciliation runs
    against the final state; and a run closed with a different/absent outcome returns a clear 409
    to start a fresh attempt (the persisted decision row remains for reconciliation). This
    addresses the persist→signal race and the lost-response retry directly.
  - **Fail-closed least-privilege convergence.** When the deploy intends a runtime login
    (``REGISTER_APP_PASSWORD`` set), ``apply_rls`` now REVOKEs UPDATE/DELETE on the append-only
    tables and VERIFIES (via ``has_table_privilege``) that ``register_app`` holds neither — the
    Job FAILS if it still does, so a false least-privilege posture is never shipped. Dev stays
    best-effort.
  - **CI privilege assertion.** The end-to-end ``apply_rls`` provisioning test now asserts
    ``register_app`` lacks UPDATE/DELETE on ``workflow_decisions`` after convergence (runs where
    a superuser can provision the role; skips otherwise).
  - **Helm auth guards.** The gateway and orchestrator templates now ``fail`` the render when
    ``requireAuth`` is true but the OIDC issuer is empty (and the gateway flags a remaining
    ``REPLACE-*`` shared secret), so a production deploy can't silently render with auth
    mis-configured.
  - **Still open (larger, separate workstreams):** a true background outbox/reconciler for
    un-retried orphaned decisions; coordinated cross-service tenant provisioning; the shared
    field/stage policy engine; full audit + MIS reconciliation; production Temporal (HA/mTLS/
    namespace auth); and the assignment UI. These are tracked, not closed.

- **Security audit round 15d — make the round-15c fixes actually hold at runtime: correct
  Temporal memo access, a real (non-superuser) RLS proof, and least privilege that survives
  provisioning.**
  - **Temporal memo is read via the async accessor.** ``desc.memo`` is a coroutine method in the
    Temporal SDK, not a dict — the previous ``isinstance(memo, dict)`` was always false, so
    ``lead_id`` came back None AND the workflow **initiator was never recognised** (a normal
    requester polling their own conversion status got 403). Now ``await desc.memo_value(...)``
    is used for both the decision lead id and status authorization. The orchestrator test fake
    now exposes the real async ``memo_value`` (so this class of bug fails the test), plus a new
    test proves the memo initiator can read status while a stranger cannot.
  - **The RLS proof runs as a role that cannot bypass RLS.** The prior test queried through the
    schema owner, which — when the deploy connects as a PostgreSQL superuser (as the postgres
    image creates ``POSTGRES_USER``) — bypasses RLS even under FORCE, so it proved nothing. It
    now hops to a NOSUPERUSER + NOBYPASSRLS role and asserts the effective role genuinely can't
    bypass before checking that a different tenant sees zero rows.
  - **Least privilege survives ``apply_rls``.** ``apply_rls`` grants DML on ALL tables, which
    re-granted UPDATE/DELETE on the append-only ``workflow_decisions`` that migration 0007
    revoked. It now REVOKEs UPDATE/DELETE on the append-only tables again after the generic
    grant, every run — so the least-privilege claim is true post-provisioning (the 0007 trigger
    remains the hard stop regardless).
  - **Approval responses echo the persisted outcome + note**, not only the approver — so the API
    response fully matches the run and the database.

- **Security audit round 15c — decision-resource hardening: correct retry lead id, DB-level
  immutability, authoritative API responses, and a direct RLS proof.**
  - **Retry decisions record the REAL lead id.** The orchestrator now carries the lead id in
    the workflow memo and reads it back when recording a decision, instead of deriving it from
    the (retry-suffixed) workflow id — so a ``lead1-r2`` attempt records ``lead1``.
  - **The decision row is immutable at the database (migration 0007).** ``register_app`` loses
    UPDATE/DELETE on ``workflow_decisions`` (SELECT/INSERT only), and a trigger RAISEs on any
    UPDATE or DELETE — so a recorded decision cannot be altered or removed even by the owner.
  - **API responses report the AUTHORITATIVE approver.** ``approve``/``reject`` now return the
    approver, note and outcome from the persisted single-winner record (the FIRST approver on
    an idempotent replay), so the HTTP response can no longer name a later caller while the run
    and DB use the first.
  - **Direct RLS proof for the new table.** A test enables FORCE ROW LEVEL SECURITY and shows
    the owner connection sees a decision row only under its own tenant GUC — proving isolation
    at the database, not just via the application's WHERE clause. Also added: DB-level
    immutability test.
  - **Known, consciously-deferred (not P0):** (1) ``describe → persist → signal`` is not a
    single atomic step — a workflow could close in the tiny window after the RUNNING check,
    leaving a persisted-but-unapplied decision; this is benign under the ``-r2`` scheme (a
    terminal id is never reused, so the row is never consumed) and a full outbox/validated
    Temporal Update is tracked as remaining work. (2) No legacy ``#2`` retry ids exist to
    migrate — nothing was ever deployed — so no upgrade shim is added.

- **Security audit round 15b — retry workflows made durable: URL-safe retry ids, record-only
  attribution, no decisions for phantom workflows, and RLS convergence for the new table.**
  - **URL-safe retry ids (P0).** A retried conversion attempt now uses ``{id}-r2`` instead of
    ``{id}#2``. The ``#`` made every generated approval/status URL and the decision-lookup path
    truncate at the fragment, so a retry attempt's durable decision could not be fetched and a
    legitimate approval could be discarded after the token expired. The client also
    percent-encodes the workflow id in the decision path defensively.
  - **The record is the SOLE authority for attribution.** ``verify_decision`` now always
    derives the outcome, the approver identity AND the note from the persisted single-winner
    record — never the signal's (latest-caller) token or note. When two approvers submit the
    same outcome, the run and the database always name the same (first) approver and note.
  - **No decisions for phantom/closed workflows.** The orchestrator now confirms the workflow
    exists and is RUNNING (404 if missing, 409 if already closed) BEFORE it writes the decision
    record — so a stale row on a deterministic id can't be pre-seeded and later consumed by a
    run that reuses the id.
  - **RLS convergence covers the new table.** ``workflow_decisions`` is added to
    ``apply_rls.py``'s recurring convergence list, so later enforcement runs keep it fail-closed
    and FORCEd, matching every other tenant table.
  - Tests added: retry ``-r2`` resolution, truly-concurrent Approve-vs-Reject (one 201 / one
    409), same-outcome-different-approver attribution, decisions for nonexistent/closed
    workflows (404/409), and tenant isolation of ``workflow_decisions``.

- **Security audit round 15 — a dedicated, single-winner decision resource: no lost decisions
  on a transient failure, and Approved/Rejected can never both persist.**
  - **New internal decision resource in the Register.** A dedicated ``workflow_decisions``
    table (migration 0006) with a **UNIQUE (tenant_id, workflow_id)** constraint, fronted by
    service-only endpoints ``POST /v1/internal/decisions`` and
    ``GET /v1/internal/decisions/{workflow_id}``. It replaces the earlier approach of recording
    the decision as a general interaction, and fixes the two remaining P0s:
    - **Single-winner (atomic).** The FIRST decision for a workflow wins at the database level
      (``INSERT ... ON CONFLICT DO NOTHING``): replaying the SAME decision returns the original
      record, and the OPPOSITE decision returns **409** — even after the workflow completed. A
      concurrent Approve+Reject can no longer both persist and both be acknowledged. The
      orchestrator surfaces the 409 and does NOT signal.
    - **Transient failure no longer loses a decision.** The worker's durable-path read now
      distinguishes a genuine ``NotFound`` (invalid reference → discard) from a transport /
      429 / 5xx error, which is **re-raised** so Temporal retries the activity WITHOUT
      consuming the decision. Previously every exception was swallowed into ``valid: false``,
      which discarded a legitimate, already-acknowledged decision on a brief Register blip.
  - **Server-controlled provenance + least privilege.** The decision's ``decided_by`` and the
    approver's grant are set server-side from the verified delegated context (the signed
    internal token), never a client field; and the endpoints are restricted to the
    ``svc_workflows`` principal — so the over-broad ``/v1/interactions`` read grant added in
    14b is **removed** (the workflow service no longer reads every tenant interaction).
  - **Genuinely unbounded reconciliation.** The decision-critical activities drop the 7-day
    ``schedule_to_close`` cap; retries are bounded only by the workflow's own execution
    timeout, so a long Register outage after acceptance reconciles rather than exhausting.
  - **Note concurrency.** ``mark_lead_note`` now writes with an If-Match (``expected_version``)
    precondition, so a concurrent edit to a lead's notes can't be silently overwritten.
  - Fail-closed RLS covers the new table exactly like every other tenant table (FORCEd in
    production). Validated against real Postgres + the migration.

- **Security audit round 14b — decision durability closed properly: freshness restored and
  synchronous, reconciling persistence.**
  - **Decision freshness restored.** The approval token no longer verifies with expiry off. It
    is checked WITH expiry enforced (`verify_exp=True`), so a captured token is not an
    indefinitely-valid credential. A decision that outlives its short token is honoured only
    through the durable record below — never a stale bearer token.
  - **Synchronous, at-acceptance persistence.** The orchestrator now writes an IMMUTABLE,
    audited decision record to the Register **synchronously, before it acknowledges** the
    approve/reject and before the signal is delivered. If that write fails the API returns 502
    and no signal is sent — a decision is never acknowledged unless it is already recorded. The
    signal carries the record id, and the worker CONSUMES that record (verifying its
    workflow + decision binding) as the authority when the token has since expired. The
    workflow service gains a least-privilege read grant for `/v1/interactions`, and the
    orchestrator deployment gains the Register credentials it needs to write.
  - **Reconciling retries — no fail-after-accept.** The decision-critical activities (verify,
    convert, record rejection/timeout) run under a long-lived, unbounded retry policy
    (capped 5-minute backoff, 7-day reconciliation window) instead of the 5-attempt default,
    so a Register outage AFTER the API accepted a decision reconciles until the write lands
    rather than failing the run.
  - **Rejection/timeout auditing.** The rejection note is now attributed to the VERIFIED
    rejecter (or the system actor on a timeout), never the original requester, and
    `mark_lead_note` is idempotent (it won't double-append under retry).

- **Security audit round 14 — the decision path made operable and tamper-proof: registered
  verification, durable audited decisions, decision-bound tokens, a first-wins decision queue,
  and fail-closed conversion.**
  - **`verify_decision` (and the new `record_decision`) are now REGISTERED on the worker.**
    They were called by the conversion workflow but missing from the worker's activity list,
    so in production every approve/reject would have failed with "activity is not registered"
    and no decision could ever complete. Both the real worker and the e2e worker now register
    them. This was the blocker that made the whole round-13 gate non-functional.
  - **Durable, audited decisions — no longer dependent on a short-lived JWT.** The instant a
    decision is verified, the workflow writes an immutable, audited **decision record** to the
    Register (a `Conversion Decision` interaction on the lead, carrying the verified
    decider's identity, tenant, the decision and its reason). And `verify_decision` no longer
    requires the approval token to be *unexpired* (`verify_exp=False`): a worker that was down
    longer than the token's TTL still honours a decision already made — durability comes from
    Temporal history + the audited record, while signature and bindings stay enforced.
  - **The token binds the DECISION, not just the workflow.** The approval token now carries an
    immutable `Approved`/`Rejected` claim, and `verify_decision` requires an exact match. An
    approve token can no longer be replayed as a `reject` signal (or vice-versa) to flip the
    outcome.
  - **A first-wins decision QUEUE replaces the single pending slot.** Two signals arriving
    close together (approve+reject, or two approves) are queued and verified in arrival order;
    the first that verifies wins and the rest are ignored. A single mutable slot previously let
    a later signal silently overwrite an earlier one (last-writer-wins).
  - **Conversion fails closed without a verified approver.** `convert_lead_txn` no longer falls
    back to the original requester's context (`approver or inp.caller`): in production it
    refuses (non-retryable) when there is no verified approver, so a run can never convert on
    the requester's own authority. Provenance is strictly the verified approver identity.

- **Security audit round 13 — decisions verified before they count, durable approval, mandatory VOX binding, fail-closed orchestrator starts, status subject-scope, Temporal isolation.**
  - **Every conversion decision is verified BEFORE it becomes the workflow's first
    decision.** Signals are now untrusted input: the handler stores a *pending* decision, and
    the run loop validates it via a `verify_decision` activity — for BOTH approve AND reject
    — before it counts. A spoofed **reject** can no longer finalise a fake rejection, and a
    spoofed **approve** can no longer lock the run into a failing Approved state (the
    authorization-DoS): an unverified signal is discarded and the run keeps waiting.
  - **Durable approval.** The verified approver context is captured in workflow history at
    decision time, so the conversion no longer depends on a short-lived JWT surviving a
    worker outage; `approved_by` now comes from the verified token identity, not the signal
    argument.
  - **VocX requires the token binding to be PRESENT.** An unbound token (method/path absent)
    is now rejected, not accepted — method, path AND tenant claims must be present and exact.
  - **Orchestrator starts fail closed.** With signing configured, a workflow start (VocX
    capture or conversion) is REFUSED unless it carries a verified, route-bound delegated
    identity — no silent fallback to `svc_workflows` authority. Unbound tokens don't delegate.
  - **Workflow status is subject-scoped.** `GET /v1/workflows/{id}` is readable only by the
    run's INITIATOR (recorded in the workflow memo at start) or an approver-role holder for
    its vertical — not any same-tenant caller who merely knows the id.
  - **Temporal network isolation (Helm).** A NetworkPolicy restricts the Temporal frontend
    (:7233) to the labelled worker + orchestrator only, and production disables the
    signalling Web UI (with a pointer to mTLS + namespace authorization).

- **Security audit round 12 — direct-Temporal approval fail-closed, VOX token binding, workflow-status identity, fail-closed RLS convergence.**
  - **A direct Temporal signal can no longer approve a conversion.** The orchestrator mints a
    SIGNED approval token bound to the specific workflow id (after its fresh Access check);
    the convert activity REQUIRES and verifies that token (signature + workflow binding) in
    production and **never falls back to the requester's authority** — a raw Temporal signal,
    which can't forge the token, fails closed. Compose no longer publishes the Temporal gRPC
    port (7233) and gates the UI behind a `debug` profile; the code notes mTLS + NetworkPolicy
    for production.
  - **VocX enforces the incoming token's binding.** Beyond the signature, VocX now requires
    the token to be bound to `POST /v1/touchpoints` AND its signed tenant to equal the
    request's `X-Tenant`, and re-mints for the orchestrator using the **verified** tenant —
    so a VocX-key holder can't replay a tenant-A token and re-scope it to tenant B. The
    orchestrator now **rejects unbound tokens** (binding must be present, not just matching).
  - **Workflow status requires a verified identity.** `GET /v1/workflows/{id}` now needs a
    verified caller (not just the shared orchestrator key) under the production identity
    posture, and a legacy (pre-tenant-binding) workflow id **fails closed** rather than
    skipping tenant validation. (Subject/assignment-level scoping is noted as a further step.)
  - **RLS convergence fails closed.** After hardening `register_app`, `apply_rls` now QUERIES
    `pg_roles` and **fails the migration** unless both `rolsuper` and `rolbypassrls` are
    false — a pre-existing unsafe role that couldn't be fixed refuses to deploy rather than
    silently bypassing RLS. The integration test asserts both attributes.

- **Security audit round 11 — fresh-approver authorization, workflow tenant isolation, no generic Register key, hop-bound tokens, RLS role convergence.**
  - **Conversion is authorized as the VERIFIED APPROVER, not the stale requester.** The
    approve/reject decision now resolves the approver's identity + live grant from Access
    **at decision time** (a role revoked mid-wait is caught now), carries that `CallerContext`
    into the workflow, and the worker re-mints the conversion under the **approver's** fresh
    authority — closing "approval uses the requester's stale snapshot" and "approved_by is
    payload, not verified delegated identity".
  - **Workflow approval/status is tenant-isolated.** Approve, reject and status/result are
    bound to the workflow's tenant (the request's `X-Tenant` must reproduce the tenant slug
    in the business id), the Access approver lookup now carries `X-Tenant`, and the tenant
    slug is **collision-free** (a hash suffix, so `A-B` and `AB` no longer share a prefix).
  - **No generic Register key in production, and fail-closed if one exists.** `values-prod`
    drops the unnamed data-plane key (every caller is a named principal or delegated human),
    and under `enforce_rbac` the Register now **fails closed for any unnamed key** — it can
    no longer read tenant-wide, request `include_deleted`, or pivot tenants via `X-Tenant`
    without a user context.
  - **Conversion assignments reach the Register.** The orchestrator's HTTP model now accepts
    `rm_id`/`analyst_id`, so an API-started conversion actually creates the RM/analyst
    product-line assignments (they were always `None` before).
  - **Hop-bound tokens.** VocX re-mints a token **bound to the orchestrator's route** for the
    next hop (instead of forwarding the one minted for its own `/v1/touchpoints`), and the
    orchestrator **enforces** the method/path binding — a token minted for another route no
    longer delegates.
  - **RLS runtime role converges to a safe shape.** `apply_rls` now explicitly resets
    `register_app` to `NOSUPERUSER NOBYPASSRLS` every run (best-effort under a savepoint, so
    it never poisons the migrate transaction), rather than assuming a pre-existing role is
    harmless.

- **Security audit round 10 — workflow delegation + multi-tenancy, composite-read isolation, named gateway key, creation-time lifecycle, VOX fail-closed, proven RLS bootstrap.**
  - **Durable workflows carry the caller's TENANT and IDENTITY.** Every workflow input now
    holds a `CallerContext` (tenant + human identity + live grant). The worker's Register
    calls run in the caller's tenant (never the fixed `WORKFLOWS_REGISTER_TENANT` default),
    and — when signing is configured — re-mint a signed context per activity so a lead
    conversion (and a company-name capture's writes) is authorized as the HUMAN with their
    scope, not the worker's full `svc_workflows` grant. Workflow ids are tenant-scoped so a
    tenant-B run can't collide with tenant-A. Closes the "SCOPED caller authorization is lost
    in the workflow" and "workflows use a fixed tenant" P0s.
  - **VOX company-name capture delegates.** VocX forwards the tenant + the gateway's signed
    context to the orchestrator, which verifies it and threads the identity into the
    workflow — so the company-name path is delegated end to end, matching the direct path.
  - **VOX fails closed + guards its front door.** With signing configured, a user-triggered
    capture that carries no valid delegated identity is REFUSED (no silent fallback to the
    service key), and VocX validates the gateway-injected `X-API-Key` so it is not an open
    endpoint any pod can call.
  - **Composite company reads are isolated.** Dossier, financial history, timelines,
    documents (+ content) and lender-matrix are gated on a capability NO service holds on
    its own key — so an entity-matching service (`svc_pulse`) can match entities but cannot
    pull a company's full footprint; it must forward a user context.
  - **The gateway→Register key is NAMED.** `svc_gateway` is a pure delegation transport with
    NO own authority — a call on that key WITHOUT a signed context can neither read nor
    write anything, closing the "unnamed gateway key reads tenant-wide, including deleted".
  - **Creation-time lifecycle.** `POST /v1/leads` rejects an invalid initial status (a lead
    can no longer be born `Converted`) via a shared `initial_status_error` — the same
    lifecycle a later edit obeys, for humans and machines.
  - **RLS bootstrap is fail-closed and PROVEN by running it.** The `ALTER ROLE … PASSWORD`
    now uses a safely-escaped inline literal (PostgreSQL utility DDL can't bind a param —
    the previous form would have failed at runtime), and the integration test EXECUTES
    `apply_rls.apply()` itself, then logs in as the real `register_app` role and proves
    tenant isolation under FORCE RLS.
  - **Tenant reads work in production.** The gateway now injects the admin credential on
    tenant GET/list too (not only writes), so `GET /v1/tenants` no longer 401s behind the
    boundary. Compose now enables named service principals + per-service front doors so it
    demonstrates the production trust model, not `dev-local-key` everywhere.

- **Security audit round 9 — delegated service reads, capability-route authz, VOX identity propagation, fail-closed transitions, fail-closed RLS bootstrap, admin-key inside the boundary.**
  - **ATLAS reads unblocked; service reads isolated.** `enforce_service_read` now
    distinguishes a DELEGATED read (a signed user context is present → the user's view/row
    scope governs, so `svc_atlas` serves legitimate reads) from an OWN-KEY read (restricted
    to a per-service resource allowlist, `SERVICE_READ_GRANTS`). A write grant no longer
    implies tenant-wide read of every table — `svc_pulse` reads its intelligence context,
    not deals.
  - **Gateway authorizes capability routes.** `/vocx/v1/touchpoints`, `/pulse/v1/scan|items`
    and `/orchestrator/v1/workflows/*` now map to RBAC operations, so an unauthorized user is
    stopped at the door before a backend (or a durable workflow) is ever reached; each
    backend still enforces its own final authorization.
  - **VocX propagates the human identity.** When the signed-context channel is configured,
    VocX verifies the caller context and RE-MINTS one bound to the Register interaction
    write, so the human — not VocX's service key — is the authorization identity. Production
    also gives VocX the orchestrator front-door key (was missing → 401 on company-name
    captures).
  - **One fail-closed transition validator.** `transition_error()` is shared by the direct
    PATCH and the change-request approval path, and it now rejects an UNRECOGNISED current
    state (free-text / undefined) instead of waving it through — closing the approval bypass.
  - **RLS bootstrap fails closed.** When `REGISTER_APP_PASSWORD` is set (production intent),
    a failure to create/grant/log-in the runtime role now FAILS the migrate Job instead of
    being swallowed; a new integration test actually LOGS IN as the non-owner `register_app`
    role and proves tenant-isolated reads/writes under FORCE RLS.
  - **Admin credential stays inside the boundary.** The gateway injects the
    tenant-administration key on tenant-admin routes for a verified Admin only (and always
    strips a client-supplied one), so the browser never holds it. Compose no longer
    publishes the fronted services' host ports — they're reachable only through the gateway.
  - **Name↔id binding on conversion.** A supplied RM/analyst name must denote the same
    Access identity as the supplied id (no one-person's-UUID-with-another's-name).

- **Security audit round 8 — mandatory gateway path, injected service credentials, assignee verification, deployable RLS, proven under a superuser.**
  - **The gateway is now the single trust boundary.** It fronts *every* service and routes
    by path prefix (`/atlas`, `/vocx`, `/pulse`, `/orchestrator` → their services, stripping
    the prefix; everything else → the Register). The Compose NGINX edge no longer routes
    around the gateway to sub-services — one entry, one boundary. Closes "Compose routes
    services around Gateway; Gateway only knows how to forward to Register".
  - **Injected internal credentials.** The gateway strips the client's `X-API-Key` at the
    edge and injects the *scoped per-upstream* service credential (a leaked edge token can
    never be replayed on the data plane); the signed internal context is bound to the
    **downstream (stripped)** method + path. Closes "Gateway forwards the caller's API key".
  - **Read-only service principals can't read on their own key.** `enforce_service_read`
    blocks a named service with an empty allowlist (e.g. `svc_atlas`) from reading the data
    plane or `include_deleted` rows without a forwarded user context; machine line-writes go
    through the same operation gate as humans.
  - **Assignments.** The assignee's identity + role are **verified against the Access
    service** before an assignment (or a conversion's auto-assignment) is placed — a service
    can no longer assign an arbitrary UUID, nor a role the user doesn't hold. A machine
    caller may not enumerate the tenant-wide assignment directory (must filter by
    user/line).
  - **Change requests.** A Head now sees only their **vertical's** queue (derived from the
    same approver map enforcement uses) plus requests they raised; the approval path applies
    the **same transition state-machine** a direct edit obeys; and each decision takes a
    `FOR UPDATE` lock so concurrent approve/reject calls serialise.
  - **Conversion.** The idempotency hash is **bound to the lead id** (a reused key on a
    different lead is a 409, not a silent replay); auto-assignment ids are verified; and the
    Temporal workflow propagates the human **approver** as conversion provenance.
  - **RLS is deployable and PROVEN.** The Helm migration Job now injects
    `REGISTER_APP_PASSWORD` from the runtime secret, so a fresh deploy self-provisions the
    non-owner login with no manual `psql` step. The RLS boundary test no longer *skips*
    under a CI superuser — it creates a `NOBYPASSRLS` probe role and asserts fail-closed /
    isolation / `WITH CHECK` under `SET LOCAL ROLE`, so RLS is verified in exactly the
    environment that used to bypass it.
  - **Production values connect.** ATLAS/Workflows now present the shared Access key (was a
    mismatch); PULSE's front-door key uses the correct `config.apiKeys` path; the gateway's
    upstream URLs + injected per-upstream keys are wired via anchors so a merged render
    actually routes.

- **Security audit round 7 — service principals, mandatory signed context, transitions, RLS bootstrap, deployable prod values.**
  - **Signed context is now the SOLE identity path once configured.** When
    `internal_signing_secret` is set the Register no longer accepts legacy `X-User-*`
    headers (no downgrade), and every token is **bound to the request method + path** so it
    can't be replayed across routes within its TTL. ATLAS now mints a `GET`-bound signed
    context (replacing its plaintext headers + shared secret) that can never be replayed to
    a write route.
  - **Service principals (least privilege for machines).** A named service key
    (`svc_pulse`/`svc_vox`/`svc_workflows`/`svc_atlas`) binds a machine caller to an
    operation allowlist — enforced on line creates, company-scoped writes, custom
    financial/intel routes, interactions and assignments. `svc_pulse` can write
    intelligence but not create leads; `svc_atlas` is read-only. Closes "any Register-key
    holder can create financials / ack intel / log interactions", and unblocks the Temporal
    conversion under `enforceRbac` (svc_workflows may `push_lead_to_deals`).
  - **Transitions.** `Lead.status → Converted` is blocked in the generic PATCH for **every**
    caller (machine included); a transition graph (`ALLOWED_TRANSITIONS`) rejects undefined
    jumps; and change-request approval now re-checks the current value still equals
    `from_value` (409 on a stale request).
  - **Conversion.** Authorization now runs **before** any idempotency replay; the
    Idempotency-Key stores a real `request_hash` and rejects reuse with a different body;
    `rm`/`analyst` must be known people; and product-line owner assignments are created from
    `rm_id`/`analyst_id`.
  - **Exports & tenant admin.** Each exported table is gated by its own view permission;
    `include_deleted` always needs `backup_restore` (Admin-only, even for Management);
    generic-CRUD `include_deleted` is gated on the audit capability; tenant administration
    requires a **verified Admin identity** in addition to the admin key, stamps the verified
    actor (not client `X-Actor`), and sets the tenant GUC so its audit insert survives
    forced RLS.
  - **RLS is self-bootstrapping and deterministic.** A migrate-time `app.db.apply_rls` step
    runs every deploy: it creates/refreshes `register_app` (LOGIN + password from
    `REGISTER_APP_PASSWORD`) and (re)asserts FORCE to match the flag — so flipping
    `enforceRls` takes effect without hand-editing the DB. The RLS boundary test now
    honestly SKIPs under a superuser (which bypasses FORCE) instead of passing hollow.
  - **Production values connect as supplied.** `values-prod.yaml` uses YAML anchors so every
    cross-service credential matches (gateway↔access key, register data key, per-service
    keys, signing secret, gateway secret); CI now renders the prod overlay.

- **Signed internal context — identity propagation realigned to the reference architecture.**
  The gateway→Register channel moves from *plaintext identity headers + a static shared
  secret* (with the Register re-deriving authz from its compiled matrix) to the diagram's
  **"signed user context"**: after OIDC + Access resolve, the gateway mints a short-lived
  **signed** token (`X-Internal-Context`, `evam_backend_core.internal_token`) carrying the
  caller's identity + the *live* effective permissions; the Register verifies the signature
  and enforces from it.
  - **Tamper-evident & expiring** — roles can't be rewritten in flight, a stolen token dies
    in ~2 min, and a leaked static secret can no longer be replayed to forge an identity.
  - **Single source of truth** — `operation_access` / `view_access` prefer the forwarded
    live grant, so an Admin's live Access-matrix edit is enforced by the Register
    immediately; Register and Access can no longer disagree (the prior "policy source"
    caveat is resolved when the secret is set).
  - **Tenant-bound** — a token minted for one tenant is rejected against another.
  - Backward compatible: no signing secret → the legacy header path (dev) is unchanged.
    HS256 default; RS256 supported. Wired through Compose, both Helm charts (Secret-backed)
    and `values-prod.yaml`. New tests: core mint/verify (tamper/expiry/wrong-key) + Register
    e2e (identity-from-token, live-grant allow/deny, forged-header-ignored, cross-tenant).

- **Security audit round 5 — custom routes, transitions, conversion race, RLS deployability.**
  - **Custom-route authz bypasses (R5-1).** The versioned financials create gated on the
    loose `add_company_note`; it now requires `edit_fi_record` (a Deal Analyst / AM RM can
    no longer publish financials). Intelligence acknowledge/dismiss required only company
    READ; they now require `edit_intel`, so a read-only clients viewer (Credit Head, Deal
    Analyst) cannot mutate a signal. The flat `/v1/syndication-lenders` list is now scoped
    by the parent syndication tracker's company — a scoped Syn RM no longer reads every
    lender tenant-wide.
  - **Status transitions cannot bypass the workflow (R5-2).** A generic PATCH can no
    longer set `Lead.status` to `Converted` (that must go through `/convert`, which creates
    the deal + product lines atomically), the change-request flow refuses the same
    transition, and a row lock (Converted lead, Disbursed lending) is now enforced on the
    **target** value of a generic update — not only once the row is already locked.
  - **Conversion concurrency & idempotency (R5-3).** The lead row is locked
    `FOR UPDATE` for the whole conversion, so two concurrent converts serialise (the second
    sees Converted → 409) instead of racing to two deals; the Idempotency-Key is re-checked
    under the lock so a same-key retry replays the first result.
  - **RLS is genuinely deployable (R5-4).** The migration Job now runs as the schema
    **owner** (`database.migrationUser`) while the Deployment runs as the non-owner
    `register_app` — so DDL / role-creation / FORCE succeed and the runtime is actually
    bound by RLS. A new test drives real API CRUD with FORCE RLS on to prove the
    per-request GUC pattern keeps working; `values-prod.yaml` and DEPLOYMENT.md document
    the two-role setup.

- **Security audit — P0 authorization bypasses closed (write/scope/export/tenant/RLS).**
  - **Company-resource writes deny READ/NONE (P0-1/P0-3).** The company-write helper only
    checked SCOPED, so a READ-only viewer could PATCH financials / contracts / intel /
    monitoring / documents. It now requires each resource's specific WRITE operation
    (`edit_fi_record`, `edit_contract`, `edit_intel`, `edit_monitoring`,
    `upload_remove_documents`) — READ/NONE roles are refused, SCOPED is company-scoped,
    FULL passes — and validates the payload's `entity_id` on create. **Entity** profile
    edits gained a dedicated `edit_client` operation, fixing the inversion where humans
    were denied while machine callers slipped through.
  - **Orphan resources are gated (P0-2).** People, counterparties and the document
    checklist now gate reads by a view and writes by an operation (`edit_employee`,
    `manage_counterparty`, `manage_checklist`); the flat `/v1/syndication-lenders` route
    is **read-only** (mutation only through the secured nested routes).
  - **Conversion & workflow-adjacent writes hardened (P0-4).** Lead conversion rejects
    any closed lead (not just Converted), is **idempotent** on the Idempotency-Key, and a
    SCOPED caller now needs **exact write access to the lead** (assignment / own-book /
    vertical default), not mere company visibility. Assignment and change-request lists
    are self-scoped (Admin/Management/Heads see all); machine callers ending an assignment
    honour `enforce_rbac`; change-request approval re-checks the row-lock policy.
  - **Exports are row-scoped (P0-5).** `/export/excel|json|counts` now apply the caller's
    row scope for non-admins; `/export/counts` is gated (was open); a full or
    `include_deleted` backup requires `backup_restore` (Admin-only).
  - **Tenant administration is Admin-only (P0-6).** A separate `X-Admin-Key` credential
    (distinct from the shared data-plane key) plus a **verified Admin identity** are
    required to create / (de)activate tenants — a shared-key holder can no longer
    administer tenants.
  - **PostgreSQL RLS is fail-CLOSED (P0-8).** Migration 0005 recreates every tenant
    table's policy with no NULL escape (missing tenant context → zero rows), extends
    coverage to the tables 0001 missed (documents, checklist, assignments, change
    requests, tenant_settings, idempotency, audit), creates a non-owner `register_app`
    role, and — when `REGISTER_ENFORCE_RLS` is on — FORCEs RLS so even the owner is bound.
    A two-tenant database-level test proves fail-closed + isolation + WITH-CHECK.
  - **Identity propagation tightened (P0-7, partial).** Access now verifies the gateway
    signature on forwarded identity (no Admin impersonation via a shared key); ATLAS Helm
    gains OIDC config so it validates the bearer itself; a `values-prod.yaml` overlay
    flips OIDC/requireAuth/enforceRbac/enforceRls on and points the app at `register_app`.
    (Distinct per-service DB principals and a single authoritative Access/Register decision
    source remain follow-up work.)
  - New adversarial tests: 11 write/scope/export/tenant cases + the two-tenant RLS test.

- **Round-3 review close-out — the remaining production-blocking findings, fixed.**
  - **MIS import is now a true upsert, not a re-insert.** A second (merge) import of the
    same workbook previously re-inserted people, counterparties, leads, deals and every
    tracker — tripping the `*_tenant_*` unique constraints. Each is now reconciled by its
    natural key: people by `full_name`, counterparties by `name`, and leads / deals /
    lending / syndication / asset-monetisation by their entity (with a `lead_no`/`tracker_no`
    generator that skips numbers already in use). Company **canonicalisation now peels
    corporate suffixes** (`Private Limited`, `Pvt Ltd`, `Ltd`, `LLP`, …) so legal-form
    variants of one name collapse to a single entity. New tests: a same-workbook merge is a
    no-op on counts, and three suffix variants resolve to one entity.
  - **Approval identity is mandatory and token-derived.** The orchestrator's requester
    (`start_conversion`) and decider (`approve`/`reject`) identities now come from the
    verified OIDC token, never a caller-supplied string. A new `WORKFLOWS_REQUIRE_AUTH`
    switch makes this compulsory: with it on and no OIDC configured, the orchestrator
    **refuses** the request rather than trusting `by`/`requested_by`. New unit tests prove
    the refusal (and that the API-key gate fires first).
  - **Orchestrator is no longer open in Compose, and its keys are Secret-backed in Helm.**
    Compose now gives the orchestrator a machine API key (VocX forwards it) plus Access
    wiring; the Helm chart renders the orchestrator API key and Access key into its
    `Secret` and injects them via `secretKeyRef` — no plaintext key in pod env — with a
    `requireAuth` value for production.
  - **One public edge fronts every service.** NGINX now routes `/atlas`, `/vocx`,
    `/pulse` and `/orchestrator` prefixes to their services (carrying the OIDC bearer
    through) alongside `/` → gateway → Register, so the whole platform is reachable on a
    single host instead of a spread of dev ports.

- **Security & robustness pass — the RBAC/workflow review findings, fixed.**
  - **Wrong-company VOX lead (data-integrity bug), fixed.** `Lead` now whitelists
    `entity_id` as a filter, and the core CRUD repository **refuses an unknown filter
    instead of silently dropping it** — a dropped `entity_id=` filter was how "the
    company's active lead" degraded to "the newest active lead in the tenant". Two
    regression tests (register + the VOX e2e) create a NEWER unrelated lead first, so
    the old behaviour would fail them.
  - **Gateway internal-header injection, fixed.** The gateway now strips every
    internal identity/authz header (`X-Authz-Decision`, `X-Gateway-Auth`, `X-User-Id`,
    `X-User-Roles`, the reporting-team headers) from the INCOMING request before adding
    its server-derived values — a client can no longer inject `X-Authz-Decision: FULL`
    on an unmapped route and have the gateway stamp its valid secret onto the forgery.
    New e2e test CF8 proves the wall.
  - **Scope evaluator applied to the remaining routes:** versioned financials
    create/history, syndication-lender nested list/add, the lender matrix, the
    Data-Register roll-up, intel acknowledge/dismiss, change-request creation
    (a SCOPED requester must be on the line/company), scoped deal/product-line creation,
    and `/v1/authz/check` — which now answers from the CENTRAL evaluator (own book /
    connected company / team / vertical-Head default) instead of exact-assignment only,
    so it can never disagree with actual enforcement.
  - **Verified OIDC identity (opt-in), the impersonation fix.** New shared
    `evam_backend_core.oidc` (JWKS fetch + RS256/ES256 validation of iss/aud/exp). With
    an issuer configured, the **gateway** derives the caller's e-mail from the bearer
    TOKEN (not the client-assertable `X-User-Email`), and the **orchestrator** derives
    the approver from the token AND confirms an approver role via the Access service —
    a caller can no longer claim to be the Credit/BD Head. Unit tests cover valid /
    wrong-audience / unknown-key tokens.
  - **ATLAS forwards verified identity.** ATLAS read paths now attach the caller's
    identity + roles (+ the gateway secret) to their Register client, so the Register's
    row-level scope applies to dashboards — a scoped user no longer receives tenant-wide
    rows. (New SDK `extra_headers` supports this.)
  - **MIS import made safe.** The replace import was a `TRUNCATE … CASCADE` that wiped
    EVERY tenant; it is now a **tenant-scoped `DELETE … WHERE tenant_id`** (child→parent).
    Merge is a **real upsert**: entities are matched canonically and reused (empty fields
    enriched, curated data never clobbered) instead of re-inserted. Regression test
    proves a replace import for tenant B leaves tenant A's rows intact.
  - **Deploy hardening.** Access `enforceRbac: true` in the umbrella (an identity-less
    Access-key holder can't mint users/roles); the Orchestrator ships a real API key
    (`prism-workflows-key`) + optional OIDC/Access wiring; the Register ingress stays
    off in favour of the gateway ingress.
  - **Build correctness.** The workflows image installed shared packages `--no-deps`
    but the service under-declared its transitive deps (`httpx`, `pydantic-settings`,
    `pyjwt`) — now declared, so runtime imports resolve. New CI jobs **build every
    service image and smoke-import its app**, and **`helm lint` + `helm template`** the
    umbrella and every subchart — the class of failure editable installs hide.
  - **Workflow robustness.** VOX-created leads now get a REAL `LineAssignment` for the
    capturing BDRM (`assigned_rm_id`) via a narrow machine-caller carve-out (primary-
    owner role only), so the actual RM owns the lead. Lead conversion is now
    **compensating** — a failure mid-apply soft-deletes the deal + created lines so no
    orphan survives — and **restartable**: re-requesting after a rejected/timed-out run
    starts a fresh attempt (`leadconv-{lead}#{n}`) instead of colliding with terminal
    history.
  - Still open, stated plainly: real STT/Haiku understanding and an approval UI, actual
    calendar event creation (today it records `meta.calendar.status=pending`), forced
    RLS (`REGISTER_ENFORCE_RLS` is still advisory), a single public ingress fronting
    ATLAS/VocX/PULSE/Orchestrator, the full field-policy engine, the remaining lifecycle
    workflows, and production-grade (HA/mTLS) Temporal.

- **RBAC 3.1 scope completion — ONE central scope evaluator, invoked everywhere**
  (closing the scope-scenario gaps in the RBAC review):
  - **`app/authz/scope.py`** — the single definition of "in my scope": direct
    **assignment** ∪ **connected company** (assigned to any line of the company →
    READ across its records) ∪ **own book** (rows you created — authenticated writes
    are now stamped with the VERIFIED user e-mail, never the spoofable X-Actor) ∪
    **team** (the Access service resolves the transitive `reports_to` tree; the
    gateway forwards it as `X-User-Report-Ids`/`X-User-Reports`) ∪ **vertical-Head
    default ownership** (an UNASSIGNED line belongs to Credit/Syn/AM Head —
    operational, not descriptive).
  - Invoked consistently: **list** filtering (SQL disjunction incl. unassigned-line
    ownership), **direct GET-by-id** (a scoped user can no longer fetch an unrelated
    row by knowing its id — the EcoSoch/Meera hole, closed), **create** (operation
    gate from the matrix + **auto-assignment**: a BDRM's new lead is assigned to them
    at birth, so their scoped list can never hide it), **update** (evaluator-backed),
    **documents** (subject writes verify the referenced line/company; downloads check
    the company), **interaction timelines** (log + read), **dossier**, **entities**
    (the clients view is now scope-aware), **audit** (Admin-only guardrail enforced),
    **restore** (mirrors Admin-only delete), **MIS import** (backup_restore,
    Admin-only), **settings** (Admin/Management), **exports** (export_csv).
  - **Field Rules, first slice — row locks** (`ROW_LOCKS` in the shared policy):
    a Converted lead locks against edits except Admin/Management/BD Head; a
    Disbursed lending line except Admin/Management/Credit Head.
  - **Access service**: user governance (create/edit users, grant/revoke roles) now
    allows **Management** as the spec says (`edit_employee` = F F …); the access
    MATRIX stays Admin-only. `/v1/resolve` returns the transitive reporting tree.
  - **Machine-caller policy made explicit**: vetted API keys (VocX/PULSE/workflows)
    keep ingestion write paths; the RBAC-mandatory flag hard-gates the destructive /
    audit surfaces for identity-less callers. The Helm umbrella now ships
    `register.enforceRbac: true`, and the platform's ingress moved to the **gateway
    chart** (Register + Access stay cluster-internal).
  - **Tests** (register 65 → 71; access 5 → 6): the concrete review scenarios —
    Arun's auto-owned lead, Meera's direct-GET wall + connected-company reads,
    Syn RM connected-dossier protection, team scope via reports headers, vertical-Head
    default ownership, the Converted-lead lock, audit/restore guardrails, Management
    governance + resolve reports.
  - Still open from the review, called out honestly: Dex/OIDC token-derived identity,
    the full field-policy engine (mandatory fields, per-stage field locks, author-only
    interaction edits, duplicate matching), tenant-scoped MIS reconciliation, and the
    ATLAS v17 front-end wiring.

- **The workflow plane made operational — Orchestrator API + a genuine end-to-end VOX
  workflow + human-in-the-loop signals** (closing the gaps in the Temporal review):
  - **Orchestrator API** (`services/workflows/app/api.py`, `python -m app.api`; compose
    `orchestrator` :8006, Helm `prism-workflows-api`): starts workflows over HTTP with
    **stable business workflow ids** (`vox-{capture_id}`, `leadconv-{lead_id}`) and
    **idempotent starts** (an id that already ran attaches instead of duplicating);
    delivers `approve`/`reject` signals; answers status (execution state + in-workflow
    stage + result). Nothing needs a Temporal client or CLI anymore.
  - **`VoxTouchpointWorkflow`** — the full capture flow: resolve company by **canonical
    name** (suffix-stripped matching), create entity + lead when missing / link & update
    the active lead when present; the interaction now carries **transcript, audio
    reference, language, GPS, attendees, key intel, next steps, contact, acting RM +
    assigned RM, follow-up dates**, the Temporal workflow id in `source_ref`, and a
    calendar hand-off record in `meta.calendar` for the calendar integration.
  - **`LeadConversionWorkflow`** — Temporal **signals** (`approve`/`reject` with
    decided-by + note, first decision wins), a **query** (`status`) and a decision
    timeout; approval applies deal + product lines + lead Converted atomically through
    idempotent activities; rejection/timeout is recorded on the lead.
  - **VocX** routes company-name captures through the orchestrator automatically
    (`VOCX_ORCHESTRATOR_URL`); resolved-subject captures keep the direct fast path.
  - **Tests**: canonical-matching + full-payload activity tests on the mock Register,
    plus a real e2e suite (Orchestrator → Temporal test server → worker → real Register
    on real Postgres) covering new-company capture, **duplicate-retry replay** (same
    capture id → same rows, nothing new), existing-company lead linking, and
    signal-driven conversion approval. The Temporal-runtime tests skip where the test
    server can't be downloaded (offline sandboxes) and run in CI.
  - Still deferred from the review, called out honestly: Dex/OIDC identity, ingress
    hardening, tenant-scoped MIS reconciliation import, the remaining lifecycle
    workflows (lending stages, syndication chase, document/OCR, CIPHER, Advaya,
    covenant monitoring), and the production Temporal posture (dedicated HA datastore,
    mTLS, search attributes, worker versioning) — see docs/DEPLOYMENT.md notes.

- **A full README in every service — each one runnable on its own.** All seven
  services (`register`, `access`, `gateway`, `vocx`, `pulse`, `atlas`, `workflows`)
  now carry the same README shape: what it is and why, the API table, the complete
  env-var configuration table, **"Run it standalone"** (plain `docker run` with a
  throwaway dependency where needed, the one-file-compose subset command, and the
  vendored-chart `helm install` for just that service), tests, and an
  "extending it — start here if you are new" section. A user can pick any single
  service — e.g. Access as a standalone user-management API, or the Register as a
  standalone system of record — and run it with nothing else from the platform.

- **PULSE + ATLAS as individually deployable services — every PRISM module now ships
  on its own.** Two NEW stateless services on the platform SDK:
  - **`services/pulse`** — the news / adverse-media radar. Pluggable providers
    (RSS / JSON endpoint / offline sample), explainable entity matching (name match +
    configurable RED/GREEN keyword signals), and idempotent intel writes — every
    (item, entity) pair is keyed `pulse:{tenant}:{entity}:{url-hash}`, so re-running a
    scan never duplicates an alert. `POST /v1/scan` (cron/Temporal-triggered; the
    pulse Helm chart ships a CronJob for the 7 AM IST run), `POST /v1/items` (push
    door for scrapers/webhooks), `GET /v1/digest` (RED/AMBER/GREEN digest payload).
    Multi-tenant per request via `X-Tenant`; optional own API key (`PULSE_API_KEYS`).
  - **`services/atlas`** — the live management dashboard service (read-side BFF).
    `GET /v1/dashboard` (every vertical summarised: counts by stage/status, ₹ Cr
    amounts, open intel), `GET /v1/today` (due lead actions, lender chases, covenants
    due), `GET /v1/pipeline/{vertical}`, `GET /v1/entities/{id}/summary`. View-level
    RBAC through the Access service's admin-editable view matrix (TTL cache +
    last-known-good, same policy as the gateway); row-level security stays in the
    Register. Pure aggregation functions live in `app/aggregations.py` (unit-tested
    in isolation).
  - **Deploy**: compose grows to 12 services (PULSE :8004, ATLAS :8005); Helm umbrella
    grows to 10 vendored subcharts, every module behind an `enabled:` flag — install
    the whole platform, one module, or any subset (see the new
    **`docs/DEPLOYMENT.md`**: need-basis installs, public-cloud posture with managed
    Postgres/S3, multi-tenant onboarding, scaling guidance for 1000s of transactions).
  - **Docs for newcomers**: **`docs/ONBOARDING.md`** — the freshman tour: the
    60-second mental model, the five platform habits (env config, request-id JSON
    logs, problem-JSON errors, idempotent writes, optimistic locking), a worked
    first-change example, and a debugging checklist.
  - Tests: PULSE (matching unit tests + scan→intel→digest e2e vs a real Register) and
    ATLAS (aggregation unit tests + composed-view e2e). CI and `make ci` run both.

- **Three-service RBAC architecture — Gateway + Access service + Register (the agreed
  design, implemented).** Two NEW microservices, one rewire:
  - **`services/access`** — user management & access-control facts: `users`, `user_roles`
    and the **access matrix as admin-editable tables** (`access_grants` +
    `matrix_versions`), seeded from the spec artifact (now shared as
    `evam_backend_core.rbac`). Admin-only governance APIs with **guardrail cells**
    (delete/backup-restore/audit surfaces immutable even to Admin); every edit bumps a
    matrix version. `GET /v1/resolve` returns user → roles + effective matrices +
    version for the gateway's cache. Own `access` database on the shared Postgres.
  - **`services/gateway`** — the REST-API service: **cached binary RBAC gate**
    (route → operation map; NONE → 403 at the gateway, FULL/SCOPED forwarded with an
    `X-Authz-Decision` header), identity-header forwarding stamped with a shared secret,
    reverse proxy to the Register, and a composed `GET /v1/me` (Access facts + Register
    assignments). Stateless; the future home of client-specific logic. Facts are fetched
    from Access **on cache miss/TTL only — never per request** (last-known-good on
    outage).
  - **Register rewired** (migration `0004`, reversible): local `users`/`user_roles`
    dropped (identity lives in Access); identity arrives via gateway-verified headers
    (`X-Gateway-Auth` secret — spoofed identity on direct calls is rejected);
    `line_assignments` + `change_requests` + the **scoped enforcement stay next to the
    data**: scoped writes on the 5 line resources require an active assignment, scoped
    list access filters to assigned lines, delete stays Admin-only.
  - **Verified end-to-end**: 7 gateway e2e tests run the REAL three-service stack
    (register + access as live uvicorn servers on their own test DBs) covering CF1–CF7 —
    incl. **admin edits a matrix cell → new rule live with no deploy**, and the bypass
    wall. Plus 5 access-service tests and the register suite. Compose gains `access` +
    `gateway` (NGINX now fronts the gateway); Helm gains both subcharts (9 services /
    7 subcharts total).
- **User management & RBAC — the ATLAS RBAC spec (v3.1), implemented.** Four new tables
  (migration `0003`, reversible, RLS'd): `users` (the Employees governance table —
  @evamfinance.com e-mail enforced, active flag, `reports_to`), `user_roles` (role
  stacking across the 10-role catalogue; highest role wins), `line_assignments` (the
  assignment-driven permission primitive — assigning a user to a Lending/Syn/AM line
  grants write on THAT line until unassigned; co-assignees supported), and
  `change_requests` (the request → approve/reject stage-change flow).
  - **Matrices encoded verbatim** from the spec (`app/authz/matrix.py`): 13-view access
    matrix, 35-operation matrix, assignment authority (Credit Head owns the analyst
    pool), approval routing (Admin/Mgmt/relevant vertical Head), ownership defaults
    (unassigned line → its Head).
  - **Endpoints:** `/v1/users` (+ grant/revoke roles), `/v1/assignments` (+ end),
    `/v1/requests` (+ approve — which APPLIES the change with history/audit — + reject),
    `/v1/me` (effective views/operations/assignments — ATLAS renders its menu from
    this), `/v1/authz/check` (evaluate any operation, optionally against a line).
  - **Enforcement:** requests carrying `X-User-Email` are always checked (e.g. "Delete a
    row — Admin ONLY" now 403s Management); machine-to-machine API-key calls keep
    working, governed by `REGISTER_ENFORCE_RBAC` (default off). Bootstrap provisions
    `admin@evamfinance.com` (Admin+Management) so a fresh Register is governable.
  - 8 new tests (domain validation, stacking, cross-vertical assignment + revoke,
    authority denial, approval routing incl. wrong-vertical Head, applied stage change
    with auto-history, admin-only delete, inactive-user lockout). Suite: 68 passing.
- **Single Docker Compose file — whole platform, one command, ONE Postgres.** Merged
  `docker-compose.workflows.yml` into `docker-compose.yml`; a plain
  `docker compose up --build` now brings up everything: NGINX + Register + Postgres +
  MinIO + Temporal (server + UI) + the worker. The second Postgres container is gone —
  Temporal now persists to the shared Postgres in its own `temporal` /
  `temporal_visibility` databases (auto-created on first start), one server with a
  database per concern, matching the Helm umbrella. Name just the core services on the
  command line if you don't want the workflow plane. No second `-f` file, no `--profile`
  flag. (If an older run left stale containers, one `docker compose down
  --remove-orphans` resets the network.)
- **Object storage (S3 / MinIO) for document bytes.** The Register now *stores the bytes*,
  not just references. New `app/storage/` backend (boto3; works with AWS S3 and MinIO —
  same API, different endpoint), with blocking calls off the event loop.
  - **Upload endpoints:** `POST /v1/documents/upload` and nested
    `POST /v1/<subject>/{id}/documents/upload` (multipart) — the Register puts the bytes in
    the bucket (auto-created) and catalogs the resulting `storage_uri`.
  - **Download** (`GET /v1/documents/{id}/content`) redirects to a freshly-signed
    **presigned URL** (or streams through the API when configured); inline small files
    still stream directly.
  - **Backend switch:** `REGISTER_STORAGE_BACKEND=inline|s3` (+ `REGISTER_S3_*`); inline
    stays the dev default so nothing external is required.
  - **Deploy:** MinIO added to Docker Compose (console :9001) and as a vendored Helm
    subchart (`charts/minio`, PVC-backed); the Register subchart gains `storage.s3.*` and
    wires the secret. Production points `register.storage.s3.*` at a managed S3.
  - Verified with an in-process S3 mock (moto): put/get/presign/delete, bucket auto-create,
    and the full upload→catalog→presigned-download path (6 new tests).
- **Documents & the ATLAS "Data Register".** The catalog + checklist behind ATLAS's
  Data Register modal (17 required documents across 6 sections). Two new tables:
  - `documents` — one row per document on file: a **reference** (`storage_uri` into
    object storage) plus metadata (title, size, checksum, owner, time). Large-file **bytes
    live in object storage**; a bounded `inline_content` (default ≤400 KB, config
    `REGISTER_DOCUMENTS_INLINE_MAX_BYTES`) is the small-file fallback until MinIO/S3 is
    wired — mirroring ATLAS ("files up to 400 KB stay viewable, larger are recorded").
    Attaches to a polymorphic subject (Lead/Entity/Deal/…) and denormalises `entity_id`.
  - `document_checklist` — the per-tenant checklist **template** (sections + required
    slots), seeded with Evam's default 24-slot / 17-required list; configurable via
    `/v1/document-checklist`.
  - **Endpoints:** subject-aware `POST /v1/documents` + nested
    `GET/POST /v1/<subject>/{id}/documents`; the rollup
    `GET /v1/<subject>/{id}/data-register` (sections, per-slot on-file/pending,
    percent-complete — exactly what the modal renders); `GET /v1/document-checklist/template`;
    `GET /v1/documents/{id}/content` (streams inline bytes / redirects to an http(s)
    reference); plus generic CRUD for both tables.
  - **Company-wide (entity-scoped) access.** Documents are shared across ALL of a company's
    records: upload the COI once against the lead and it shows on the Data Register for the
    deal, the lending tracker, the syndication and the entity alike (the read side keys off
    the denormalised `entity_id`, like interactions). `?scope=subject` narrows to only what
    was attached to that exact record; `scope=auto` (default) is the company-wide view.
  - Migration `0002_documents` (reversible); shared polymorphic-subject resolver extracted
    to `app/repositories/subjects.py` (interactions + documents use one definition).
- **ATLAS MIS xlsx importer.** Load the authoritative 6-sheet MIS spreadsheet into the
  Register — `POST /v1/import/atlas-xlsx?mode=replace|merge` (upload) and
  `python -m app.seed.xlsx_cli <file>` (CLI). Maps every sheet to its table, dedups
  companies into `entities`, folds Mandate Tracker onto the syndication mandate field.
  Verified round-trip: 100% company coverage vs the source (260/260), Leads/Deals/
  Lending/Asset-Mon counts match exactly.
- **ATLAS coverage audit → schema/API hardening.** Cross-checked every ATLAS UI parameter
  (from `atlas_data.json`) against the schema at three layers (DB column → API read → API
  write) and closed the gaps so the ATLAS front-end works seamlessly:
  - **Entity tags** (`tags` JSONB + GIN index) — Core-33 / Adaptation-10 / showcase
    memberships, seeded from the ATLAS curated lists (43 entities tagged).
  - **Lending sanctioned-vs-drawn** — `disbursed_amount` + `disbursement_date`.
  - **Financials basis/scale** — `is_consolidated`, `is_audited`, `scale`; plus a **typed
    `data` line-item contract** (`FinancialLineItem`/`FinancialData`) so a statements grid
    binds to a real shape instead of an untyped blob.
  - **External-intelligence triage** — `acknowledged_by/at`, `is_dismissed`, with
    `POST /v1/external-intelligence/{id}/acknowledge|dismiss`; the dossier hides dismissed.
  - **Covenant compliance** — Monitoring gains `target_value`, `actual_value`, `breached`,
    `waiver_status`.
  - **Interaction attachments** — first-class `attachments` list (was buried in `meta`).
  - **Server-side stage/status history append** — changing a tracker's `stage`/`status`
    now auto-appends `{from,to,at,by}` to its history (was a client-overwritten blob →
    last-write-wins); append-only and concurrency-safe under the version guard.
  - **Embedded syndication lenders** — `SyndicationRead` now carries `lenders[]` inline
    (ATLAS row shape) via an eager, soft-delete-aware relationship.
  - **Per-tenant settings** — `GET/PUT /v1/settings` backs the ATLAS alert thresholds
    (`tenant_settings` table; built-in defaults merged on read).
  - **Derived lender matrix** — `GET /v1/entities/{id}/lender-matrix` rolls up lender
    posture from `syndication_lenders` (derived, never stored — the source had conflicts).
  - **Reference dropdowns** — added `Syndication Type`, `Mandate Status 3`, `Yes/No`,
    `Terminal (Lending)`, `RM`, `Analyst`, `Financial Section`, `Scale`, `Waiver Status`.
  - **Seed fidelity** — `people.started_on`, lead `created_at`, and tracker→deal linkage
    (61/61 lending, 74/74 syndication) now preserved. 11 new tests → **42 total**.
- **Tenant CRUD API.** New `/v1/tenants` endpoints (`POST` create, `GET` list, `GET/PATCH/
  DELETE {code}`) so tenants can be managed over the API, not only via `bootstrap`/SQL.
  These sit **above** tenancy: gated by `X-API-Key` alone, no `X-Tenant` header (the key is
  the admin credential). `code` is immutable; `DELETE` deactivates (soft — never orphans
  business rows), `PATCH {"is_active":true}` reactivates; changes are audited and invalidate
  the tenant cache immediately. 4 new tests (full lifecycle, 404, validation, auth) → 31 total.
- **Fresh-but-usable bootstrap.** New `bootstrap` step (`python -m app.seed.bootstrap`,
  entrypoint `migrate-bootstrap-serve`) provisions the default tenant + reference dropdowns
  and **no business data** — so tenant-scoped requests work on a fresh DB instead of failing
  `403 "Unknown or inactive tenant"`. It's now the Docker Compose default and the Helm
  production default (`migrations.bootstrap: true`). A bare `migrate-serve` still gives a
  totally empty DB; provision the tenant yourself with `python -m app.seed.bootstrap`.
- **Production posture: start fresh, no real data in the repo or image.** Docker Compose now
  comes up with **no business data** — nothing is auto-loaded on boot. The
  real consolidated MIS spreadsheet has been **removed from git and is `.gitignore`d /
  `.dockerignore`d** (`register/data/*.xlsx|xlsm|csv`), so no real financial data ships in the
  image. Load on demand at runtime: upload your own file via `POST /v1/import/atlas-xlsx`
  (recommended), or `docker compose cp` it in and run `python -m app.seed.xlsx_cli <path>`.
  The synthetic prototype mock (`data/atlas_data.json`, `python -m app.seed`) is kept for
  smoke tests. `import-mis`/`migrate-import-serve` now leave the DB empty (no synthetic
  fallback) when the file is absent.
- **DB → Excel / JSON export** for verification and backup: `GET /v1/export/excel`
  (one sheet per table), `GET /v1/export/json` (type-faithful), `GET /v1/export/counts`
  (row counts). Tenant-scoped; supports `?include_deleted` and `?tables=`.
- **Migrations squashed to a single baseline for the first release.** There is now one
  Alembic migration (`0001_initial_schema`) that creates the entire schema, including
  `interactions`. Alembic is kept as the runner (container/Helm/tests use
  `alembic upgrade head`); incremental versions (`0002`, `0003`, …) start only after the
  first release ships.
- **Interactions / Touchpoints merged into ONE table.** Removed the separate
  `touchpoints` table; the single `interactions` table is now PRISM master table 5
  ("Touchpoints" in the architecture, "interactions" in the ATLAS UI / VOX). VOX-rich
  fields folded in: `transcript`, `language`, `gps_lat`/`gps_lng`, `location`,
  `attendees`, `key_intel`, `next_steps`, `source_ref`.
  → Verify: `register/app/models/interactions.py` exists; there is **no**
  `register/app/models/*touchpoint*`; a fresh DB has an `interactions` table and no
  `touchpoints`.
- **Interactions are append-only** (create + read only; `PATCH`/`DELETE` return 405) to
  match the ATLAS modal's "Records are append-only".
- **Who added/updated tracking**: every interaction carries `performed_by` (who did it,
  the modal's PERSON) plus `created_by`/`updated_by`/`created_at`/`updated_at` (who logged
  it, from `X-Actor`) and an `audit_log` row.
- **Polymorphic interaction subjects** matching ATLAS `refType`/`refId`: log against a
  Lead, Deal, Entity, Counterparty, or a Lending / Syndication / Asset-Monetisation
  tracker. A Syndication interaction with a lender + direction updates that lender's
  response (inbound) / chased (outbound) date. VOX writes with `source:"VOX"`.
- **Helm**: single `prism` umbrella chart containing `charts/postgresql` (shared, free
  official `postgres` image — no Bitnami) and `charts/register`; `values-local.yaml` for a
  one-command local stack.
- **Docker**: fixed `.dockerignore` (keep `README.md`) and made `psycopg` a runtime dep so
  in-container migrations work.
- **Deploy layout**: Docker Compose + Helm both under `deploy/`.
- **QUICKSTART.md** added: run tests / build image / Docker Compose / Helm.

- **Helm now deploys the *whole* platform.** Added two vendored subcharts under the `prism`
  umbrella so `helm upgrade --install prism …` brings up everything, not just Register + DB:
  - **`temporal`** — dev/staging Temporal server (`auto-setup`) + optional Web UI, backed by
    the shared PostgreSQL in its own databases (production: point `temporal.datastore.*` at a
    dedicated instance). Service `prism-temporal:7233`.
  - **`workflows`** — the PRISM worker Deployment (runs `services/workflows`), wired to
    `prism-temporal` and the Register via env + secret; non-root, read-only rootfs.
  - Umbrella `Chart.yaml`/`values.yaml`/`values-local.yaml` updated with enable-conditions and
    stable service names (`prism-register`/`prism-temporal`/`prism-workflows`); NOTES + README
    refreshed. The in-cluster **edge** is the Register `ingress` (the NGINX role, via your
    ingress controller). All chart YAML validated.
- **NGINX edge + Temporal workflow engine — the Doors and Workflows rings, realized.**
  - **NGINX** reverse proxy in front of the Register (`deploy/nginx/nginx.conf` + a `nginx`
    service in Compose): TLS-ready, routing/load-balancing, **edge rate-limiting**,
    correlation-id minted at the boundary, security headers, gzip, timeouts. Edge on
    `:8080`, Register direct on `:8000`.
  - **`services/workflows`** — a Temporal worker service on `evam-backend-core`: durable
    workflows whose activities write the Register through `evam-register-client`. Reference
    `IngestInteractionWorkflow` (record interaction → read dossier) shows the pattern, with a
    workflow-derived idempotency key so **Temporal retries × idempotency = exactly-once
    effect** on the source of truth. The single compose file brings up
    Temporal + its *own* datastore + Web UI + the worker. 3 tests (activities on Temporal's
    ActivityEnvironment vs a mock Register; workflow on the in-memory test server, skipped
    offline). CI + Makefile now cover it; mypy/ruff clean.
- **Monorepo restructure + maintainability guardrails (team-scale readiness).**
  - **Layout**: `register/` → `services/register/`; the shape is now self-documenting —
    `services/*` (deployable) + `packages/*` (shared libs). Docker/compose/Helm/docs paths
    updated (build context stays repo root).
  - **CI** (`.github/workflows/ci.yml`): `ruff` + `mypy` + `pytest` (with a real Postgres)
    across the service and both packages, on every PR. Nothing merges red.
  - **Type gate is now green and enforced** — fixed the outstanding `mypy` findings and
    added `py.typed` markers to both packages; `mypy` passes on all three.
  - **Onboarding**: `CONTRIBUTING.md` (zero-to-productive runbook + how-tos), a root
    `Makefile` (`make install/lint/type/test/ci/new-service`), `.pre-commit-config.yaml`
    and `.editorconfig`.
  - **Decision records**: `docs/adr/` capturing the *why* (Register-first, entity-centric
    schema, optimistic concurrency, monorepo+shared-core, self-hosted Postgres, retry).
  - **Scaffolder**: `scripts/new_service.py` (`make new-service NAME=…`) spins a new vertical
    on `evam-backend-core` — verified it produces a lint-clean, buildable service.
- **`evam-register-client` — the shared Register SDK.** New `packages/evam-register-client`:
  a typed **async + sync** client every vertical (VOX / CIPHER / PULSE / gateway) uses to
  talk to the Register, so they all speak the contract identically. Built-in: auth headers,
  auto **Idempotency-Key** on creates (at-least-once safe), **optimistic concurrency**
  (`expected_version` → `If-Match`, → `VersionConflictError`), **transient retry** with
  backoff+jitter (network/timeout/429/502/503/504; writes only when idempotent), **request-id
  correlation**, **keyset pagination** (`Page` + `iterate`), and **typed errors** mapped from
  the RFC-9457 body. Vertical helpers: `log_interaction` (VOX), `create_financial_version`
  (CIPHER), `create_intelligence`/`acknowledge`/`dismiss` (PULSE), plus `dossier`,
  `lender_matrix`, `ref`, settings and tenant admin. 16 tests against a contract mock, and
  verified end-to-end against the real Register in-process.
- **Transient-error retry (production robustness).** New `RetryableRoute` transparently
  retries transient DB failures — deadlock (`40P01`) and serialization (`40001`) always
  (Postgres has rolled back, so it's safe), connection drops for reads only — with
  exponential backoff + jitter. Bound to every endpoint via `api_router()`; tuned by
  `REGISTER_DB_RETRY_*`. 5 new tests (classifier + retry/no-retry paths) → **47 total**.
- **Extracted `evam-backend-core` — the shared backend platform.** All cross-cutting
  concerns now live in `packages/evam-backend-core` (logging, RFC-9457 errors, request
  correlation, bounded pool + timeouts + retry, optimistic-locking CRUD, keyset pagination,
  health probes, and a one-call app factory). The Register is refactored to consume it as
  the reference implementation — its `app/core/*`, `app/db/*` and CRUD repo are now thin
  re-export shims; `Settings` subclasses `BaseServiceSettings`; `main.py` uses
  `create_service_app`. Future PRISM services inherit the whole stack. See
  `BACKEND_STANDARDS.md` and the runnable `examples/widget_service.py` (a full service in
  ~40 lines). Docker build context moved to the repo root so the image bundles the package.

## 0.1.0 — initial

- Register service: FastAPI + SQLAlchemy 2.0 async + asyncpg + Alembic + PostgreSQL 16.
- PRISM 7 master tables + ATLAS operational tables; tenant-aware, versioned, audited,
  soft-delete, RLS.
- Full CRUD per table (generic router), keyset pagination, optimistic locking,
  idempotency keys, structured logging, seed loader for the ATLAS mock dataset.
- Concurrency test suite (no lost updates / idempotent creates / deadlock-free / versioned
  financials), Postman collection, docs.
