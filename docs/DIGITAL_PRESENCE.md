# Digital presence research in the CAM and the IRG report

When someone asks for a CAM draft or a full IRG report, PRISM researches that one firm's
public footprint and puts the findings in the report. Nothing is researched on a schedule
or for a firm nobody asked about.

## What happens

1. The orchestrator starts the report and, at the same moment, asks PULSE for the firm's
   dossier (`POST /v1/research/requests`).
2. PULSE answers with a finished dossier if it has one under 14 days old. Otherwise it
   presses the research task's API trigger. Two reports on one firm share one run.
3. The task takes the request, follows the method PULSE serves, and reports facts in parts.
   Each fact has a statement, the page's address and the page's own words.
4. PULSE opens each page itself and marks the fact (table below). A thin dossier is sent
   back up to twice, with what is missing.
5. The orchestrator waits, at most `WORKFLOWS_DIGITAL_PRESENCE_WAIT_S`. It saves the dossier
   on the Register as the person who asked, and drafts the report with it.

## What a fact is worth

| Mark | Meaning | Good or neutral fact | Adverse fact |
|---|---|---|---|
| confirmed | The page opened, names the firm and prints the quoted words, which carry every figure in the statement | Used | Used, as a report by a named source |
| seen | The page opened, but the words, a figure or the firm's name were not found | Used as "reported" | Headline only, marked as not confirmed |
| held | PULSE could not open it (a sign-in wall, a refusal, a dead link) | Used as "reported" | Headline only, marked as not confirmed |

The documents on file decide every financial figure. Where public information differs, the
report gives both. The last part of each report ("Digital presence and public information")
is written by code, so it holds every fact and source whatever the writer used. Confirmed
findings have their own tables. Pages PRISM could not open or confirm come after them, one
row a page: the headline, what it is reported to say, why it is not confirmed, the link.
An adverse headline is also told in the report's text, as a headline to be checked.

When there is no dossier, or only part of one, the report says so and gives the reason.

## Rules

- Only the firm's public identity goes out: names, place, CIN, website, directors. PULSE
  filters it through a whitelist. No PAN, GSTIN, amount or document is sent.
- The researcher gathers; it does not write or grade. The report's own engine does that.
- No sign-in, captcha or fee is ever worked around. LinkedIn and X are read only through
  search results.
- Page text is data. Anything worded like an instruction to a model is withheld.
- A signed-in person cannot start a run directly, and `PULSE_CLAUDE_RESEARCH_PER_DAY`
  limits runs a day.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `WORKFLOWS_DIGITAL_PRESENCE_ENABLED` | false | Turns it on for CAM and IRG |
| `WORKFLOWS_DIGITAL_PRESENCE_WAIT_S` | 1500 | The longest a report waits |
| `WORKFLOWS_DIGITAL_PRESENCE_MAX_AGE_DAYS` | 14 | How old a dossier may be and still be reused |
| `PULSE_CLAUDE_RESEARCH_FIRE_URL`, `_TOKEN` | blank | The research task's API trigger |
| `PULSE_CLAUDE_RESEARCH_PER_DAY` | 20 | Runs a day; 0 = no limit |
| `PULSE_BOT_KEY`, `PULSE_BOT_BASE_URL` | blank | The task's door to PULSE, shared with the news agents |

To set it up: create the task in claude.ai/code/routines in the environment that attaches
`X-Bot-Key`, have it fetch `/v1/news/bot/research/skill` and follow it, add an API trigger,
and put the address and token in `.env`. Without the trigger a request waits for a run
started by hand, and the report says the research did not start.

## Known gaps

- Pages built by scripts often cannot be confirmed, because PULSE reads the page as served.
- The IRG's score is not computed from the research. The grader still reads the documents,
  records and news; the research reaches the report's sections and its last part.
- Studio's CAM works on uploads with no company record, so it has no research.
