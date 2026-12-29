#!/usr/bin/env python3
"""What PRISM did with one person's mailbox and Drive — a report you can open.

    python3 deploy/mailbox-report.py prateek@evamfinance.com
    python3 deploy/mailbox-report.py prateek@evamfinance.com --since 2026-11-01

Run it on the PRISM server (it uses `docker exec` on the running postgres and pulse
containers; nothing is changed). It writes ``prism-activity-<name>-<date>.html`` in
the current folder and prints a short summary.

The report has two parts:

* **Entered into PRISM** — the conversations and meetings logged as interactions,
  company by company, and every document filed in a company's Data Register from this
  person's mail or Drive (new, already on file, or a newer version).
* **Waiting for a person** — conversations and meetings waiting in the Mail review
  queue, Drive folders and files waiting to be placed, links PRISM could not open (the
  Fetch list), and the filed documents still marked *Needs review*.

Standard library only. Mail tokens in Pulse's store are never read into the report.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any

EMAIL_RX = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def container(service: str) -> str:
    out = subprocess.run(["docker", "ps", "--filter", f"label=com.docker.compose.service={service}",
                          "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    names = [n for n in out.stdout.split() if n]
    if not names:
        sys.exit(f"No running '{service}' container found. Run this on the PRISM server.")
    return names[0]


def sql_json(pg: str, query: str, email: str, since: str) -> list[dict[str, Any]]:
    script = f"\\set ON_ERROR_STOP on\nSELECT coalesce(json_agg(t), '[]'::json) FROM ({query}) t;\n"
    out = subprocess.run(["docker", "exec", "-i", pg, "psql", "-U", "prism", "-d", "register", "-At",
                          "-v", f"email={email}", "-v", f"since={since}"],
                         input=script, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"The database query failed:\n{out.stderr.strip()}")
    return json.loads(out.stdout.strip() or "[]")


INTERACTIONS = """
SELECT coalesce(e.display_name, e.legal_name, '(company not found)') AS company, e.code,
       i.interaction_type AS type, i.direction, i.occurred_at, i.created_at, i.subject_type,
       i.summary, i.contact_name, i.meta->>'subject' AS mail_subject,
       i.meta->>'matched_on' AS matched_on, i.key_intel->>'signal' AS signal,
       i.next_action, i.next_action_date
  FROM interactions i LEFT JOIN entities e ON e.id = i.entity_id
 WHERE i.deleted_at IS NULL AND i.source = 'Email'
   AND lower(i.performed_by) = lower(:'email') AND i.created_at >= :'since'::date
 ORDER BY company, i.occurred_at DESC
"""

DOCUMENTS = """
SELECT coalesce(e.display_name, e.legal_name, '(company not found)') AS company, e.code,
       s.kind, s.name AS source_name, s.outcome, s.seen_at, s.meta AS source_meta,
       d.title, d.section, d.status, d.original_filename, d.size_bytes,
       (d.deleted_at IS NOT NULL) AS removed, d.verified_by, d.verified_at,
       d.meta->>'review' AS review_flag
  FROM document_sources s
  JOIN documents d ON d.id = s.document_id
  LEFT JOIN entities e ON e.id = coalesce(s.entity_id, d.entity_id)
 WHERE lower(s.account) = lower(:'email') AND s.seen_at >= :'since'::date
 ORDER BY company, s.seen_at DESC
"""


def pulse_store(pulse: str) -> dict[str, Any]:
    out = subprocess.run(["docker", "exec", pulse, "cat", "/data/pulse/mail.json"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        print("note: Pulse's store could not be read; the waiting lists are left out", file=sys.stderr)
        return {}
    return json.loads(out.stdout or "{}")


# --------------------------------------------------------------------------- #
# Shaping
# --------------------------------------------------------------------------- #
def review_state(d: dict[str, Any]) -> str:
    if d.get("removed"):
        return "Removed"
    st = d.get("status") or ""
    if st not in ("Verified", "Rejected", "Superseded") and d.get("review_flag") == "team-drive":
        return "On file (team Drive)"
    return {"Verified": "Accepted", "Rejected": "Rejected",
            "Superseded": "Replaced by a newer version"}.get(st, "Needs review")


OUTCOME = {"new": "Filed (new)", "duplicate": "Already on file - linked as a source",
           "version": "Filed as a newer version", "seen": "Already filed earlier"}
SECTION = {"kyc": "Company KYC & Corporate Documents", "prom": "Promoters & Management",
           "ops": "Business & Operations", "fin": "Financial Statements & Tax",
           "bank": "Banking & Existing Borrowings", "proj": "Projects, Assets & Security",
           "deal": "Funding Requests & Transactions", "work": "Analyst Workings",
           "cam": "Credit Appraisal & Approvals", "sanc_disb": "Sanctions, Agreements & Disbursements",
           "monitor": "Monitoring & Collections", "corr": "General Correspondence & Clarifications",
           "meet": "Meetings & Meeting Records", "comp": "Compliance & Bureau (retired)"}
# The folders from release 414: a file moved or uploaded into one carries its code. A file
# under an older code is shown with the older folder's name above (where it was filed).
SECTION.update({
    "kyc_borrower": "Borrower KYC", "kyc_guarantor": "Guarantor KYC", "kyc_promoter": "Promoter KYC",
    "biz_profile": "Business Profile", "fin_stmt": "Financial Statements",
    "debt_profile": "Debt Profile & Sanction Letters › Debt Profile",
    "debt_sanction": "Debt Profile & Sanction Letters › Sanction Letters",
    "proj_docs": "Project Documents & Agreements", "op_stock": "Operational Data › Stock Statements",
    "op_bank": "Operational Data › Bank Statements", "op_gst": "Operational Data › GST Statements",
    "op_supcust": "Operational Data › Supplier & Customer Data",
    "op_orders": "Operational Data › Order Book", "cust_corr": "Customer Clarifications & Correspondence",
    "in_vox": "VOX", "in_pulse": "PULSE", "in_probe": "Probe", "in_scoreme": "ScoreMe",
    "in_bureau": "Bureau reports", "in_lender": "Lender & market inputs",
    "in_other": "Other independent reports", "cipher_cam": "Cipher › CAM", "cipher_irg": "Cipher › IRG",
    "cipher_chitti": "Cipher › Chitti", "lend_work": "Lending › Analyst Workings",
    "lend_final": "Lending › Final Sanction Letter & CAM & Spreads",
    "lend_agmt": "Lending › Agreements, CP/CS & Disbursement",
    "lend_monitor": "Lending › Monitoring & Collections", "syn_work": "Syndication › Analyst Workings",
    "syn_nda": "Syndication › NDA & Mandate", "syn_im": "Syndication › IM & Presentations",
    "syn_subm": "Syndication › Lender-wise Submissions", "syn_query": "Syndication › Queries & Responses",
    "am_dd": "Asset Monetisation › Due Diligence Docs", "am_nda": "Asset Monetisation › NDA & Mandate",
    "am_teaser": "Asset Monetisation › Teaser & IM", "am_nbo": "Asset Monetisation › NBOs",
    "am_binding": "Asset Monetisation › Binding Offers",
})


def ts(v: Any) -> str:
    if v in (None, ""):
        return ""
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=UTC).strftime("%d %b %Y %H:%M")
    s = str(v)
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).strftime("%d %b %Y")
    except ValueError:
        return s[:16]


def e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def table(head: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return '<p class="none">Nothing here.</p>'
    th = "".join(f"<th>{e(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c if isinstance(c, Markup) else e(c)}</td>" for c in r) + "</tr>"
                   for r in rows)
    return f'<div class="scroll"><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>'


class Markup(str):
    pass


def link(url: str | None, text: str) -> Markup:
    if not url:
        return Markup(e(text))
    return Markup(f'<a href="{e(url)}" target="_blank" rel="noopener">{e(text)}</a>')


def kv(pairs: list[tuple[str, Any]]) -> str:
    return "<dl>" + "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in pairs if v not in (None, "")) + "</dl>"


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #
def build(email: str, since: str, inter: list[dict], docs: list[dict], store: dict[str, Any]) -> tuple[str, list[str]]:
    mail_rec: dict[str, Any] | None = None
    drive_rec: dict[str, Any] | None = None
    queue: list[dict] = []
    fetch: list[dict] = []
    dqueue: list[dict] = []
    for tenant in store.values():
        if not isinstance(tenant, dict):
            continue
        mail_rec = mail_rec or (tenant.get("mailboxes") or {}).get(email)
        drive_rec = drive_rec or (tenant.get("drives") or {}).get(email)
        queue += [q for q in (tenant.get("queue") or {}).values() if q.get("mailbox") == email]
        fetch += [f for f in (tenant.get("fetch") or {}).values() if f.get("mailbox") == email]
        dqueue += [q for q in (tenant.get("drive_queue") or {}).values() if q.get("owner") == email]

    meetings = [i for i in inter if (i.get("type") or "").startswith("Virtual Meeting")]
    mails = [i for i in inter if i not in meetings]
    live_docs = [d for d in docs if d.get("outcome") in ("new", "version")]
    linked = [d for d in docs if d.get("outcome") == "duplicate"]
    pending_docs = [d for d in live_docs if review_state(d) == "Needs review"]
    team_docs = [d for d in live_docs if review_state(d) == "On file (team Drive)"]
    low_q = [q for q in queue if q.get("priority") == "low"]
    queue = [q for q in queue if q.get("priority") != "low"]
    left = [x for t in store.values() if isinstance(t, dict)
            for x in (t.get("left_out") or {}).values() if email in (x.get("mailboxes") or [x.get("mailbox")])]
    companies = sorted({i["company"] for i in inter} | {d["company"] for d in docs})

    summary = [
        f"{len(mails)} e-mail conversation(s) and {len(meetings)} meeting(s) logged as interactions "
        f"across {len({i['company'] for i in inter})} companies",
        f"{len(live_docs)} document(s) filed in Data Registers ({len(linked)} more were already on file "
        f"and only linked)",
        f"On file from the team's Drive (no review needed): {len(team_docs)}; probably-not-needed mail: "
        f"{len(low_q)}; left out (last 30 days): {len(left)}",
        f"Waiting for a person: {len(queue)} conversation(s)/meeting(s) in the Review queue, "
        f"{len(dqueue)} Drive folder(s)/file(s), {len(fetch)} link(s) PRISM could not open, "
        f"{len(pending_docs)} filed document(s) marked Needs review",
    ]

    parts: list[str] = []
    name = email.split("@")[0].replace(".", " ").title()
    parts.append(f"<h1>PRISM activity: {e(name)}</h1>")
    period = "all time" if since <= "2000-01-01" else f"from {ts(since)}"
    parts.append(f'<p class="sub">{e(email)} &middot; {e(period)} &middot; generated '
                 f'{e(datetime.now(UTC).strftime("%d %b %Y %H:%M UTC"))}</p>')

    # tiles
    tiles = [("Conversations logged", len(mails)), ("Meetings logged", len(meetings)),
             ("Documents filed", len(live_docs)), ("Already on file", len(linked)),
             ("Mail waiting", len(queue)), ("Drive waiting", len(dqueue)),
             ("Links to fetch", len(fetch)), ("Docs needing review", len(pending_docs)),
             ("On file, team Drive", len(team_docs)), ("Probably not needed", len(low_q)),
             ("Left out (30 days)", len(left))]
    parts.append('<div class="tiles">' + "".join(
        f'<div class="tile{" warn" if 4 <= i <= 7 and n else ""}"><b>{n}</b><span>{e(t)}</span></div>'
        for i, (t, n) in enumerate(tiles)) + "</div>")

    # connection state
    parts.append("<h2>Connections</h2>")
    if mail_rec:
        c = mail_rec.get("counts") or {}
        bf = mail_rec.get("backfill") or {}
        parts.append("<h3>Mailbox</h3>" + kv([
            ("Status", mail_rec.get("status")), ("Connected", ts(mail_rec.get("connected_at"))),
            ("Reading back to", mail_rec.get("since")), ("Last pass", ts(mail_rec.get("last_run"))),
            ("History read", "complete" if bf.get("done") else f"in progress ({bf.get('threads', 0)} conversations listed)"),
            ("Conversations looked at", c.get("seen")), ("Filed", c.get("filed")), ("Queued", c.get("queued")),
            ("Errors", c.get("errors")), ("Current problem", mail_rec.get("error")),
            ("Still owed to the next pass", len(mail_rec.get("retry") or {}) or None),
        ]))
        skipped = c.get("skipped") or {}
        if skipped:
            parts.append("<h4>Left out, by reason</h4>" + table(
                ["Reason", "Conversations"], [[k, v] for k, v in sorted(skipped.items(), key=lambda x: -x[1])]))
        dc = c.get("documents") or {}
        if dc:
            parts.append("<h4>Attachments and links, by outcome</h4>" + table(
                ["Outcome", "Files"], [[OUTCOME.get(k, k), v] for k, v in sorted(dc.items(), key=lambda x: -x[1])]))
    else:
        parts.append('<p class="none">The mailbox is not connected.</p>')
    if drive_rec:
        roots = drive_rec.get("roots") or ([drive_rec["folder"]] if drive_rec.get("folder") else [])
        parts.append("<h3>Drive</h3>" + kv([
            ("Status", drive_rec.get("status")), ("Connected", ts(drive_rec.get("connected_at"))),
            ("Last pass", ts(drive_rec.get("last_run"))), ("Current problem", drive_rec.get("error")),
        ]))
        if roots:
            parts.append(table(["Folder read", "Link"], [
                [r.get("name") or r.get("id"), link(r.get("link") or (f"https://drive.google.com/drive/folders/{r['id']}"
                                                                     if r.get("id") else None), "open")]
                for r in roots if isinstance(r, dict)]))
    else:
        parts.append('<p class="none">Drive is not connected.</p>')

    # waiting
    parts.append('<h2 id="waiting">Waiting for a person</h2>')
    parts.append("<h3>Review queue (Tools &rarr; Review queue)</h3>")
    parts.append(table(["Last message", "Subject", "Outside parties", "PRISM's guess"], [
        [ts(q.get("last_at")), q.get("subject"),
         ", ".join(p.get("email") or "" for p in q.get("parties") or [])[:200],
         (f"{q['suggested']['name']} ({q['suggested'].get('how')})" if q.get("suggested") else "none")]
        for q in sorted(queue, key=lambda q: q.get("last_at") or "", reverse=True)]))
    if low_q:
        parts.append(f"<h3>Probably not needed ({len(low_q)}) — lenders' mail naming no client, one-line notes</h3>")
        parts.append(table(["Last message", "Subject", "Outside parties", "Why"], [
            [ts(q.get("last_at")), q.get("subject"),
             ", ".join(p.get("email") or "" for p in q.get("parties") or [])[:200], q.get("why_low")]
            for q in sorted(low_q, key=lambda q: q.get("last_at") or "", reverse=True)]))
    parts.append("<h3>Drive folders and files waiting</h3>")
    parts.append(table(["What", "Path", "PRISM's guess", "Link"], [
        ["File" if q.get("kind") == "file" else "Folder", q.get("path") or q.get("name"),
         (f"{q['suggested']['name']} ({q['suggested'].get('how')})" if q.get("suggested") else "none"),
         link(q.get("link"), "open")]
        for q in sorted(dqueue, key=lambda q: q.get("path") or "")]))
    parts.append("<h3>Links PRISM could not open (Fetch list)</h3>")
    parts.append(table(["Company", "Service", "Why", "From", "Mail subject", "Link"], [
        [f.get("entity_name"), f.get("service"), f.get("reason"), f.get("who"), f.get("subject"),
         link(f.get("url"), "open")] for f in fetch]))
    parts.append("<h3>Filed documents still marked Needs review (open the company &rarr; Data Register)</h3>")
    parts.append(table(["Company", "Folder", "File", "From", "Filed"], [
        [d["company"], SECTION.get(d.get("section") or "", d.get("section") or "From email / From Drive"),
         d.get("source_name") or d.get("original_filename") or d.get("title"), _from(d),
         ts(d.get("seen_at"))] for d in pending_docs]))

    # entered
    parts.append('<h2 id="entered">Entered into PRISM, company by company</h2>')
    by_co_i: dict[str, list[dict]] = defaultdict(list)
    by_co_d: dict[str, list[dict]] = defaultdict(list)
    for i in inter:
        by_co_i[i["company"]].append(i)
    for d in docs:
        by_co_d[d["company"]].append(d)
    toc = []
    for co in companies:
        ii, dd = by_co_i.get(co, []), by_co_d.get(co, [])
        anchor = re.sub(r"[^a-z0-9]+", "-", co.lower())
        toc.append(f'<a href="#{anchor}">{e(co)}</a> <span class="n">{len(ii)} &middot; {len(dd)}</span>')
        block = [f'<h3 id="{anchor}">{e(co)}</h3>']
        if ii:
            block.append("<h4>Interactions</h4>" + table(
                ["Date", "Kind", "Summary", "Contact", "Next step", "How matched"], [
                    [ts(i.get("occurred_at")), "Meeting" if i in meetings else (i.get("direction") or "E-mail"),
                     (("[" + i["signal"] + "] ") if i.get("signal") not in (None, "", "NONE") else "")
                     + (i.get("summary") or ""), i.get("contact_name"),
                     " ".join(x for x in (i.get("next_action") or "", ts(i.get("next_action_date"))) if x),
                     i.get("matched_on")] for i in ii]))
        if dd:
            block.append("<h4>Documents</h4>" + table(
                ["File", "Folder", "What happened", "Review", "From", "When"], [
                    [d.get("source_name") or d.get("original_filename") or d.get("title"),
                     SECTION.get(d.get("section") or "", d.get("section") or "From email / From Drive"),
                     OUTCOME.get(d.get("outcome"), d.get("outcome")), review_state(d), _from(d),
                     ts(d.get("seen_at"))] for d in dd]))
        parts.append("".join(block))
    if toc:
        parts.insert(parts.index('<h2 id="entered">Entered into PRISM, company by company</h2>') + 1,
                     '<p class="toc">' + " &middot; ".join(toc) + "</p>"
                     '<p class="sub">numbers: interactions &middot; documents</p>')
    else:
        parts.append('<p class="none">Nothing was entered from this mailbox or Drive in this period.</p>')

    return PAGE.replace("{{BODY}}", "\n".join(parts)).replace("{{TITLE}}", e(f"PRISM activity {name}")), summary


def _from(d: dict[str, Any]) -> str:
    m = d.get("source_meta") or {}
    if d.get("kind") == "email":
        return f"e-mail from {m.get('from') or '?'}: {m.get('subject') or ''}"[:160]
    if m.get("via"):
        return f"Drive link in an e-mail from {m.get('from') or '?'}"[:160]
    zipped = f" (inside {m['from_zip']})" if m.get("from_zip") else ""
    return f"Drive: {m.get('path') or ''}{zipped}"[:160]


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{TITLE}}</title>
<style>
:root{--ink:#1d2430;--muted:#5d6675;--line:#e3e6eb;--paper:#fff;--soft:#f5f7fa;--warn:#8a5d0f;--warnbg:#fbefd5;--acc:#1f5fa8}
body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:19px;margin:36px 0 8px;padding-top:8px;border-top:2px solid var(--line)}
h3{font-size:16px;margin:24px 0 6px}h4{font-size:13px;margin:14px 0 4px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.sub{color:var(--muted);margin:0 0 12px}.none{color:var(--muted);font-style:italic}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px;margin:16px 0}
.tile{background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.tile b{display:block;font-size:22px}.tile span{color:var(--muted);font-size:12px}
.tile.warn{background:var(--warnbg);border-color:#efd9a8}.tile.warn b{color:var(--warn)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{background:var(--soft);font-weight:600;white-space:nowrap}a{color:var(--acc)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:6px 0}dt{color:var(--muted)}dd{margin:0}
.toc{line-height:2}.toc .n{color:var(--muted);font-size:12px}
@media print{h2{break-before:page}}
</style></head><body><main>
{{BODY}}
</main></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("email", help="the person's work e-mail, e.g. prateek@evamfinance.com")
    ap.add_argument("--since", default="2000-01-01", help="only what was entered from this date (YYYY-MM-DD)")
    ap.add_argument("--out", default="", help="the HTML file to write")
    a = ap.parse_args()
    email = a.email.strip().lower()
    if not EMAIL_RX.match(email):
        sys.exit("That does not look like an e-mail address.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
        sys.exit("--since must be YYYY-MM-DD")
    pg, pulse = container("postgres"), container("pulse")
    inter = sql_json(pg, INTERACTIONS, email, a.since)
    docs = sql_json(pg, DOCUMENTS, email, a.since)
    store = pulse_store(pulse)
    page, summary = build(email, a.since, inter, docs, store)
    out = a.out or f"prism-activity-{email.split('@')[0]}-{datetime.now().strftime('%Y%m%d')}.html"
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    print("\n".join(summary))
    by = Counter(i["company"] for i in inter)
    if by:
        print("Most active companies: " + ", ".join(f"{c} ({n})" for c, n in by.most_common(5)))
    print(f"Report written to {out}")


if __name__ == "__main__":
    main()
