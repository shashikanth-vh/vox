#!/usr/bin/env python3
"""
ScoreMe MCA report fetcher.

Follows the ScoreMe MCA API Gateway specification (v1.2):
  1. companySearch      GET /mca/external/companySearch?value=<CIN | name | LLPIN | FCRN | FLLPIN>
  2. (initiate)         the call that creates a referenceId is NOT in the specification; the script
                        uses --reference-id if given, a referenceId found in the search response, or
                        tries the candidate endpoints listed in endpoints.json (confirm with ScoreMe)
  3. getcompanyreport   GET /mca/external/getcompanyreport?referenceId=   -> pdfUrl, excelUrl, jsonUrl
                        RNP020 / ELT160 = still generating -> poll; EUP007 / ENR029 = stop
  4. download           PDF, Excel (.xlsx) and JSON report files; --raw also fetches the raw MCA zip
  5. report             JSON of the whole run plus an HTML and a Markdown run report with every call,
                        timestamp, response code and the files obtained

Usage:
    export SCOREME_CLIENT_ID="..." SCOREME_CLIENT_SECRET="..."
    python3 scoreme_mca_intel.py U28993MH1932PLC001828 --env sandbox -o out/godrej.json -v
    python3 scoreme_mca_intel.py "GODREJ AND BOYCE" --env sandbox -o out/godrej.json       # name search
    python3 scoreme_mca_intel.py U28993MH1932PLC001828 --reference-id f4b5eb... -o out/x.json  # resume / known id
    python3 scoreme_mca_intel.py U28993MH1932PLC001828 --raw --wait-mode async -o out/x.json

Exit codes: 0 ok, 1 not found / unable to process, 2 credentials, 3 report still generating (re-run to resume),
            4 reference id could not be created (initiation endpoint unknown; ask ScoreMe).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

LOG = logging.getLogger("scoreme")
HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE / "endpoints.json"
CIN_RE = re.compile(r"^[LUF]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$", re.I)
LLPIN_RE = re.compile(r"^[A-Z]{3}-?\d{4}$", re.I)


class ScoreMeError(Exception):
    pass


class AuthError(ScoreMeError):
    pass


class NotFoundError(ScoreMeError):
    pass


class PendingError(ScoreMeError):
    pass


class InitiationError(ScoreMeError):
    pass


# --------------------------------------------------------------------------- #
class ScoreMeClient:
    def __init__(self, client_id: str, client_secret: str, base: str, timeout: float = 60.0, min_interval: float = 0.3, dry_run: bool = False):
        if (not client_id or not client_secret) and not dry_run:
            raise AuthError("SCOREME_CLIENT_ID / SCOREME_CLIENT_SECRET are not set")
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.min_interval = min_interval
        self.dry_run = dry_run
        self._last = 0.0
        self.calls: List[Dict[str, Any]] = []
        self.session = requests.Session()
        self.session.headers.update({"clientId": client_id or "DRY", "clientSecret": client_secret or "DRY",
                                     "Content-Type": "application/json", "Accept": "application/json, */*",
                                     "User-Agent": "scoreme-mca-intel/1.0"})
        retry = Retry(total=3, backoff_factor=1.5, status_forcelist=(500, 502, 503, 504), allowed_methods=("GET", "POST"))
        self.session.mount("https://", HTTPAdapter(max_retries=retry)); self.session.mount("http://", HTTPAdapter(max_retries=retry))

    def call(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, json_body: Optional[Dict[str, Any]] = None,
             absolute: bool = False, binary: bool = False) -> Dict[str, Any]:
        url = path if absolute else self.base + path
        full = f"{url}?{urlencode(params)}" if params else url
        env: Dict[str, Any] = {"url": full, "method": method, "requested_at": datetime.now(timezone.utc).isoformat()}
        if json_body is not None:
            env["request_body"] = json_body
        if self.dry_run:
            env.update(ok=None, http_status=None, elapsed_ms=0, dry_run=True)
            self.calls.append({k: env.get(k) for k in ("method", "url", "http_status", "ok", "elapsed_ms")})
            LOG.info("DRY-RUN %s %s", method, full)
            return env
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        t0 = time.monotonic()
        try:
            resp = self.session.request(method, url, params=params, json=json_body, timeout=self.timeout, stream=binary)
            env["http_status"] = resp.status_code
            ctype = resp.headers.get("Content-Type", "")
            env["content_type"] = ctype
            if binary or ("json" not in ctype and resp.status_code == 200):
                blob = resp.content
                env["ok"] = resp.status_code == 200
                env["bytes"] = len(blob)
                env["_binary"] = blob
                if not env["ok"]:
                    env["error"] = f"HTTP {resp.status_code} while downloading"
            else:
                try:
                    body: Any = resp.json()
                except ValueError:
                    body = {"raw": resp.text[:4000]}
                env["response"] = body
                code = body.get("responseCode") if isinstance(body, dict) else None
                msg = body.get("responseMessage") if isinstance(body, dict) else None
                env["response_code"] = code
                env["response_message"] = msg
                inner = body.get("data") if isinstance(body, dict) else None
                if isinstance(inner, dict) and inner.get("responseCode") and not inner.get("pdfUrl"):
                    # nested status envelope (EUP007 / ELT160 inside data)
                    env["response_code"] = inner.get("responseCode"); env["response_message"] = inner.get("responseMessage")
                env["data"] = inner
                if resp.status_code == 412:
                    env["ok"] = False; env["error"] = "412 Precondition Failed: clientId / clientSecret headers missing or not accepted for this environment"
                elif resp.status_code >= 400:
                    env["ok"] = False; env["error"] = f"HTTP {resp.status_code}: {msg or body}"
                else:
                    env["ok"] = env["response_code"] == "SRC001"
                    if not env["ok"]:
                        env["error"] = f"{env['response_code']}: {env['response_message']}"
        except requests.RequestException as exc:
            env.update(ok=False, http_status=None, error=f"network error: {exc}")
        finally:
            self._last = time.monotonic()
            env["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        self.calls.append({k: env.get(k) for k in ("method", "url", "http_status", "response_code", "ok", "elapsed_ms", "error")})
        LOG.info("%s %s -> %s %s (%s ms)", method, full, env.get("http_status"), env.get("response_code") or "", env["elapsed_ms"])
        return env


# --------------------------------------------------------------------------- #
class McaIntel:
    def __init__(self, client: ScoreMeClient, reg: Dict[str, Any]):
        self.c = client; self.reg = reg

    def ep(self, key: str) -> Dict[str, Any]:
        return self.reg["endpoints"][key]

    def search(self, value: str) -> Dict[str, Any]:
        e = self.ep("company_search")
        env = self.c.call(e["method"], e["path"], {"value": value}); env["description"] = e["description"]
        return env

    def report_status(self, reference_id: str) -> Dict[str, Any]:
        e = self.ep("get_company_report")
        env = self.c.call(e["method"], e["path"], {"referenceId": reference_id}); env["description"] = e["description"]
        return env

    def raw_data(self, reference_id: str) -> Dict[str, Any]:
        e = self.ep("get_raw_data")
        env = self.c.call(e["method"], e["path"], {"referenceId": reference_id}); env["description"] = e["description"]
        return env

    def initiate(self, ident: str) -> Dict[str, Any]:
        """Try the candidate initiation endpoints until one returns a referenceId."""
        attempts: List[Dict[str, Any]] = []
        for cand in self.reg.get("initiate_candidates", {}).get("candidates", []):
            params = {k: v.replace("{id}", ident) for k, v in (cand.get("params") or {}).items()} or None
            body = {k: v.replace("{id}", ident) for k, v in (cand.get("json") or {}).items()} if cand.get("json") else None
            env = self.c.call(cand["method"], cand["path"], params, body)
            rid = _find_reference_id(env.get("data")) or _find_reference_id(env.get("response"))
            attempts.append({"url": env.get("url"), "http_status": env.get("http_status"), "response_code": env.get("response_code"), "reference_id": rid})
            if rid:
                env["reference_id"] = rid; env["attempts"] = attempts
                return env
            if env.get("response_code") == "EIC028":
                raise AuthError("EIC028: incorrect clientId and clientSecret")
        return {"ok": False, "attempts": attempts, "error": "no candidate initiation endpoint returned a referenceId"}

    def wait_for_report(self, reference_id: str, poll: float, poll_slow: float, max_wait: float, single: bool = False) -> Dict[str, Any]:
        deadline = time.monotonic() + max_wait
        polls: List[Dict[str, Any]] = []
        last: Dict[str, Any] = {}
        while True:
            last = self.report_status(reference_id)
            code = last.get("response_code")
            polls.append({"at": last["requested_at"], "http_status": last.get("http_status"), "code": code, "message": last.get("response_message")})
            if last.get("ok") and isinstance(last.get("data"), dict) and (last["data"].get("pdfUrl") or last["data"].get("excelUrl") or last["data"].get("jsonUrl")):
                last["state"] = "READY"; break
            if code == "EIC028":
                raise AuthError("EIC028: incorrect clientId and clientSecret")
            if code in ("EUP007", "ENR029", "EPI022", "EBF017") or last.get("http_status") in (401, 403, 412):
                last["state"] = "FAILED"; break
            if code == "SRC001" and not last.get("data"):
                last["state"] = "FAILED"; last["error"] = "SRC001 with empty data: report not available for this reference id"; break
            last["state"] = "PROCESSING"
            if single or self.c.dry_run or time.monotonic() >= deadline:
                break
            time.sleep(poll_slow if code == "ELT160" else poll)
        last["polls"] = polls
        return last

    def download(self, url: str, dest: Path) -> Dict[str, Any]:
        env = self.c.call("GET", url, absolute=True, binary=True)
        blob = env.pop("_binary", None)
        if env.get("ok") and blob:
            dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(blob)
            env["saved_to"] = str(dest); env["bytes"] = len(blob)
            if dest.suffix.lower() == ".json":
                try:
                    env["json_top_level_keys"] = list(json.loads(blob.decode("utf-8", "replace")).keys())[:60]
                except Exception:
                    pass
        return env


def _find_reference_id(obj: Any) -> Optional[str]:
    if isinstance(obj, dict):
        for k in ("referenceId", "reference_id", "refId", "ref_id"):
            if isinstance(obj.get(k), str) and obj[k]:
                return obj[k]
        for v in obj.values():
            r = _find_reference_id(v)
            if r:
                return r
    elif isinstance(obj, list):
        for it in obj:
            r = _find_reference_id(it)
            if r:
                return r
    return None


def _ext_from_url(url: str, default: str) -> str:
    name = urlparse(url).path.rsplit("/", 1)[-1]
    q = urlparse(url).query
    for part in ([name] + q.split("&")):
        m = re.search(r"\.(pdf|xlsx|xls|json|zip)$", part, re.I)
        if m:
            return m.group(1).lower()
    return default


# --------------------------------------------------------------------------- #
def write_reports(stem: Path, report: Dict[str, Any]) -> None:
    import html as _h
    esc = lambda x: _h.escape(str(x if x is not None else ""))
    wf = report.get("workflow") or []
    files = report.get("files") or {}
    md: List[str] = [f"# ScoreMe MCA run report: {report.get('entity', {}).get('name') or report.get('query')}", "",
                     f"- Generated: {report.get('generated_at')}", f"- Environment: {report.get('env')} ({report.get('base_url')})",
                     f"- Query: `{report.get('query')}` -> {report.get('entity', {}).get('cin_llpin')}  reference id: {report.get('reference_id')}",
                     f"- Calls: {report['stats']['ok']}/{report['stats']['total_calls']} ok, {report['stats']['elapsed_ms']} ms", ""]
    if report.get("error"):
        md.append(f"- **Result: {report['error']}**"); md.append("")
    md += ["## Flow and path taken", "", "```mermaid", "flowchart TD",
           "  S[companySearch] --> R{referenceId?}", "  R -- given / in search --> P[getcompanyreport]", "  R -- none --> I[initiate report] --> P",
           "  P -- RNP020 / ELT160 --> P", "  P -- SRC001 with urls --> D[download PDF / Excel / JSON]", "  P -- EUP007 / ENR029 --> END((END))",
           "  D --> Z[getrawdata zip]"]
    st = {w["step"]: w for w in wf}
    def cls(step, okword=("ok", "done", "READY")):
        w = st.get(step)
        if not w: return "skip"
        d = str(w.get("decision"))
        return "done" if any(d.startswith(o) for o in okword) else ("pend" if d.startswith(("PROCESSING", "deferred", "pending")) else ("skip" if d.startswith(("skipped", "not")) else "fail"))
    md += ["  classDef done fill:#C6EFCE,stroke:#2E7D32;", "  classDef skip fill:#EEEEEE,stroke:#9E9E9E;", "  classDef fail fill:#FFC7CE,stroke:#C62828;", "  classDef pend fill:#FFF2CC,stroke:#B26A00;",
           f"  class S {cls('companySearch')};", f"  class I {cls('initiate')};", f"  class P {cls('getcompanyreport')};", f"  class D {cls('download')};", f"  class Z {cls('getrawdata')};", "```", ""]
    md += ["## Decisions", "", "| # | Step | Decision | Reason |", "|---|---|---|---|"]
    md += [f"| {i} | {w['step']} | {w['decision']} | {w['reason']} |" for i, w in enumerate(wf, 1)]
    md += ["", "## Timeline of calls", "", "| # | Requested at (UTC) | Method | HTTP | Code | ms | URL |", "|---|---|---|---|---|---|---|"]
    ts = {s.get("url"): s.get("requested_at") for s in (report.get("sections") or {}).values() if isinstance(s, dict)}
    md += [f"| {i} | {ts.get(c.get('url')) or ''} | {c.get('method')} | {c.get('http_status')} | {c.get('response_code') or ''} | {c.get('elapsed_ms')} | {c.get('url')} |" for i, c in enumerate(report.get("calls") or [], 1)]
    md += ["", "## Files obtained", "", "| Kind | Saved to | Bytes | Source URL |", "|---|---|---|---|"]
    md += [f"| {k} | {v.get('saved_to')} | {v.get('bytes')} | {v.get('url')} |" for k, v in files.items()]
    md += ["", "## Responses", ""]
    for k, v in (report.get("sections") or {}).items():
        if not isinstance(v, dict): continue
        md += [f"### {k}", "", f"- {v.get('method', 'GET')} `{v.get('url')}`", f"- {v.get('requested_at')} | HTTP {v.get('http_status')} | {v.get('response_code') or ''} {v.get('response_message') or ''} | {v.get('elapsed_ms')} ms"]
        if v.get("polls"):
            md.append("- Polls: " + "; ".join(f"{p['at']} -> {p['code']}" for p in v["polls"]))
        if v.get("error"):
            md.append(f"- Error: {v['error']}")
        body = v.get("response") if v.get("response") is not None else v.get("attempts")
        md += ["", "```json", json.dumps(body, indent=1, default=str)[:4000], "```", ""]
    (stem.with_name(stem.stem + "_report.md")).write_text("\n".join(md) + "\n", encoding="utf-8")
    rows = "".join(f"<tr><td>{i}</td><td>{esc(w['step'])}</td><td>{esc(w['decision'])}</td><td>{esc(w['reason'])}</td></tr>" for i, w in enumerate(wf, 1))
    calls = "".join(f"<tr><td>{i}</td><td>{esc(ts.get(c.get('url')) or '')}</td><td>{esc(c.get('method'))}</td><td class='{'ok' if c.get('ok') else 'bad'}'>{esc(c.get('http_status'))}</td><td>{esc(c.get('response_code') or '')}</td><td>{esc(c.get('elapsed_ms'))}</td><td class=url>{esc(c.get('url'))}</td></tr>" for i, c in enumerate(report.get("calls") or [], 1))
    frows = "".join(f"<tr><td>{esc(k)}</td><td>{esc(v.get('saved_to'))}</td><td>{esc(v.get('bytes'))}</td><td class=url>{esc(v.get('url'))}</td></tr>" for k, v in files.items())
    resp = "".join(f"<details><summary><span class='{'ok' if v.get('ok') else 'bad'}'>HTTP {esc(v.get('http_status'))} {esc(v.get('response_code') or '')}</span> <b>{esc(k)}</b> <span class=url>{esc(v.get('url'))}</span> <small>{esc(v.get('requested_at'))} · {esc(v.get('elapsed_ms'))} ms</small></summary>"
                   f"{('<div><b>Polls:</b> ' + '; '.join(esc(p['at']) + ' → ' + esc(p['code']) for p in v['polls']) + '</div>') if v.get('polls') else ''}"
                   f"{('<div class=err>' + esc(v.get('error')) + '</div>') if v.get('error') else ''}<pre>{esc(json.dumps(v.get('response') if v.get('response') is not None else v.get('attempts'), indent=1, default=str)[:6000])}</pre></details>"
                   for k, v in (report.get("sections") or {}).items() if isinstance(v, dict))
    steps = [("companySearch", "GET /mca/external/companySearch?value="), ("initiate", "create referenceId (endpoint to be confirmed)"), ("getcompanyreport", "GET /mca/external/getcompanyreport?referenceId="), ("download", "pdfUrl / excelUrl / jsonUrl"), ("getrawdata", "GET /mca/external/getrawdata?referenceId=")]
    colors = {"done": "#C6EFCE", "pend": "#FFF2CC", "fail": "#FFC7CE", "skip": "#EEEEEE"}
    boxes = "".join(f"<div class=step style='background:{colors[cls(s)]}'><b>{i+1}. {esc(s)}</b><div class=url>{esc(u)}</div><div>{esc((st.get(s) or {}).get('decision', 'not reached'))}: {esc((st.get(s) or {}).get('reason', ''))}</div></div>" + ("<div class=arrow>&#8595;</div>" if i < len(steps)-1 else "") for i, (s, u) in enumerate(steps))
    html_doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>ScoreMe run {esc(report.get('query'))}</title><style>
body{{font-family:Arial,sans-serif;font-size:14px;margin:24px;max-width:1150px}} h1{{color:#1F3864;font-size:21px}} h2{{color:#1F3864;font-size:16px;border-bottom:2px solid #D9E1F2;margin-top:26px}}
table{{border-collapse:collapse;width:100%}} th{{background:#1F3864;color:#fff;padding:6px;text-align:left}} td{{border:1px solid #ddd;padding:5px;vertical-align:top}} tr:nth-child(even) td{{background:#F7F7F7}}
.ok{{color:#2E7D32;font-weight:bold}} .bad{{color:#C62828;font-weight:bold}} .url{{font-family:Consolas,monospace;font-size:12px;word-break:break-all}} .err{{color:#8a1c1c}}
.flow{{display:flex;flex-direction:column;align-items:center}} .step{{width:min(720px,95%);border:2px solid #999;border-radius:8px;padding:8px 12px}} .arrow{{font-size:20px;color:#777}}
details{{border:1px solid #ddd;border-radius:6px;padding:6px 10px;margin:8px 0}} pre{{background:#F4F6F8;padding:10px;overflow:auto;font-size:12px;max-height:420px}}
.banner{{padding:10px 14px;border-radius:6px;background:{'#FFC7CE' if report.get('error') else '#C6EFCE'}}}</style></head><body>
<h1>ScoreMe MCA run report: {esc(report.get('entity', {}).get('name') or report.get('query'))}</h1>
<p>Generated {esc(report.get('generated_at'))} · {esc(report.get('env'))} · {esc(report.get('base_url'))} · reference id <b>{esc(report.get('reference_id'))}</b> · {esc(report['stats']['ok'])}/{esc(report['stats']['total_calls'])} calls ok · {esc(report['stats']['elapsed_ms'])} ms</p>
<div class=banner><b>Result:</b> {esc(report.get('error') or 'completed')}</div>
<h2>1. Flow and path taken</h2><div class=flow>{boxes}</div>
<h2>2. Decisions</h2><table><tr><th>#</th><th>Step</th><th>Decision</th><th>Reason</th></tr>{rows}</table>
<h2>3. Timeline of calls</h2><table><tr><th>#</th><th>Requested at (UTC)</th><th>Method</th><th>HTTP</th><th>Code</th><th>ms</th><th>URL</th></tr>{calls}</table>
<h2>4. Files obtained</h2><table><tr><th>Kind</th><th>Saved to</th><th>Bytes</th><th>Source URL</th></tr>{frows}</table>
<h2>5. Responses</h2>{resp}
<p><small>Generated by scoreme_mca_intel.py. Full payloads are in the JSON next to this report.</small></p></body></html>"""
    (stem.with_name(stem.stem + "_report.html")).write_text(html_doc, encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("query", nargs="?", help="CIN, LLPIN, FCRN, FLLPIN or company name")
    p.add_argument("--env", choices=["sandbox", "production"], default=os.getenv("SCOREME_ENV", "sandbox"))
    p.add_argument("--base-url", help="Override base URL (testing)")
    p.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    p.add_argument("--reference-id", help="Use this reference id instead of searching / initiating")
    p.add_argument("--no-initiate", action="store_true", help="Do not try the candidate initiation endpoints")
    p.add_argument("--wait-mode", choices=["poll", "async", "none"], default=None, help="poll (default): wait for the report; async: save state, exit 3, re-run to resume; none: one status check only")
    p.add_argument("--poll-every", type=float, default=None); p.add_argument("--poll-slow", type=float, default=None); p.add_argument("--max-wait", type=float, default=None)
    p.add_argument("--formats", default="pdf,xlsx,json", help="Which report files to download (default pdf,xlsx,json)")
    p.add_argument("--raw", action="store_true", help="Also fetch the raw MCA documents zip (getrawdata)")
    p.add_argument("--search-only", action="store_true", help="Only run companySearch and stop")
    p.add_argument("--download-url", action="append", metavar="URL", help="Fetch this presigned s3filedownload link with the client headers (repeatable); no search or report call")
    p.add_argument("-o", "--output", type=Path, help="JSON output; files go to <stem>_files/; reports to <stem>_report.html/.md")
    p.add_argument("--compact", action="store_true"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--list-endpoints", action="store_true"); p.add_argument("-v", "--verbose", action="store_true")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if (args.verbose or args.dry_run) else logging.WARNING, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    reg = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    base = args.base_url or reg["base_urls"][args.env]
    if args.list_endpoints:
        print(f"env {args.env}  base {base}  headers: clientId, clientSecret, Content-Type")
        for k, e in reg["endpoints"].items():
            print(f"  {e['method']} {base}{e['path']}?{'&'.join(x + '=' for x in e['params'])}   [{k}] {e['description']}")
        print("  initiation candidates (unconfirmed):", ", ".join(f"{c['method']} {c['path']}" for c in reg['initiate_candidates']['candidates']))
        return 0
    if not args.query and not args.reference_id and not args.download_url:
        print("error: give a CIN / LLPIN / name, --reference-id, or --download-url", file=sys.stderr); return 1
    wf_cfg = reg.get("workflow", {})
    poll = args.poll_every or float(wf_cfg.get("poll_seconds", 30)); poll_slow = args.poll_slow or float(wf_cfg.get("poll_slow_seconds", 120))
    max_wait = args.max_wait or float(wf_cfg.get("max_wait_seconds", 1800)); wait_mode = args.wait_mode or wf_cfg.get("wait_mode", "poll")
    try:
        client = ScoreMeClient(os.getenv("SCOREME_CLIENT_ID", ""), os.getenv("SCOREME_CLIENT_SECRET", ""), base, timeout=args.timeout, dry_run=args.dry_run)
    except AuthError as exc:
        print(f"error: {exc}", file=sys.stderr); return 2
    intel = McaIntel(client, reg)
    t0 = time.monotonic()
    out = args.output
    files_dir = (out.parent / f"{out.stem}_files") if out else Path("scoreme_files")
    report: Dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "source": "ScoreMe MCA", "env": args.env, "base_url": base,
                              "query": args.query, "reference_id": args.reference_id, "entity": {}, "workflow": [], "sections": {}, "files": {}}
    wf = report["workflow"]; sections = report["sections"]
    def step(name: str, decision: str, reason: str) -> None:
        wf.append({"step": name, "decision": decision, "reason": reason}); LOG.info("workflow: %s -> %s (%s)", name, decision, reason)
    exit_code = 0
    state_file: Optional[Path] = None
    try:
        if args.download_url:
            for i, u in enumerate(args.download_url, 1):
                ext = _ext_from_url(u, "bin")
                name = urlparse(u).query.rsplit("/", 1)[-1] or f"download{i}.{ext}"
                d = intel.download(u, files_dir / name)
                report["files"][f"download_{i}"] = {k: d.get(k) for k in ("url", "http_status", "ok", "bytes", "saved_to", "content_type", "error", "json_top_level_keys")}
                step("download", "done" if d.get("ok") else "failed", f"{name}: HTTP {d.get('http_status')}, {d.get('bytes')} bytes")
            if not any(v.get("ok") for v in report["files"].values()):
                exit_code = 1
            raise StopIteration
        ident = (args.query or "").strip()
        # ---------- 1. companySearch ----------
        if ident:
            s = intel.search(ident); sections["company_search"] = s
            if s.get("response_code") == "EIC028" or s.get("http_status") in (401, 403, 412):
                raise AuthError(s.get("error") or "credentials rejected")
            hits = s.get("data") if isinstance(s.get("data"), list) else ([s["data"]] if isinstance(s.get("data"), dict) else [])
            if not s.get("ok") or not hits:
                step("companySearch", "failed", s.get("error") or "no hits")
                raise NotFoundError(f"companySearch returned no record for '{ident}' ({s.get('response_code')}: {s.get('response_message')})")
            norm = lambda x: re.sub(r"[^A-Z0-9]", "", str(x or "").upper())
            exact = [h for h in hits if norm(h.get("cinLlpin")) == norm(ident) or norm(h.get("companyName")) == norm(ident)]
            chosen = exact[0] if exact else hits[0]
            report["entity"] = {"cin_llpin": chosen.get("cinLlpin"), "name": chosen.get("companyName"), "last_viewed": chosen.get("lastViewed"),
                                "match": "exact" if exact else "first_of_%d" % len(hits), "candidates": hits[:10]}
            step("companySearch", "ok", f"{len(hits)} hit(s); using {chosen.get('cinLlpin')} {chosen.get('companyName')}")
            rid_from_search = _find_reference_id(s.get("response"))
            if rid_from_search and not report["reference_id"]:
                report["reference_id"] = rid_from_search; step("referenceId", "found in search response", rid_from_search)
        else:
            step("companySearch", "skipped", "reference id supplied")
        if args.search_only:
            step("stop", "search only", "--search-only"); raise StopIteration
        cin = (report["entity"] or {}).get("cin_llpin") or ident
        # ---------- 2. reference id ----------
        state_file = (out.parent if out else Path(".")) / f".scoreme_pending_{cin or report['reference_id'] or 'ref'}.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        if not report["reference_id"] and state_file.exists():
            try:
                report["reference_id"] = json.loads(state_file.read_text()).get("reference_id"); step("referenceId", "resumed from state file", report["reference_id"])
            except ValueError:
                pass
        if not report["reference_id"]:
            if args.no_initiate:
                step("initiate", "skipped", "--no-initiate"); raise InitiationError("no reference id and initiation disabled")
            ini = intel.initiate(cin); sections["initiate"] = ini
            if ini.get("reference_id"):
                report["reference_id"] = ini["reference_id"]; step("initiate", "ok", f"referenceId {ini['reference_id']} from {ini.get('url')}")
            else:
                step("initiate", "failed", "none of the candidate endpoints returned a referenceId; the creation call is not in the specification")
                raise InitiationError("Could not create a reference id: the ScoreMe document does not include the report-initiation endpoint. "
                                      "Ask support@scoreme.in for it and add it to endpoints.json (initiate_candidates), or pass --reference-id.")
        if state_file:
            state_file.write_text(json.dumps({"reference_id": report["reference_id"], "cin": cin, "submitted_at": datetime.now(timezone.utc).isoformat()}))
        # ---------- 3. getcompanyreport ----------
        if wait_mode == "none":
            st = intel.wait_for_report(report["reference_id"], poll, poll_slow, max_wait, single=True)
        elif wait_mode == "async":
            st = intel.wait_for_report(report["reference_id"], poll, poll_slow, max_wait, single=True)
        else:
            st = intel.wait_for_report(report["reference_id"], poll, poll_slow, max_wait)
        sections["get_company_report"] = st
        state = st.get("state")
        step("getcompanyreport", state or "unknown", f"{len(st.get('polls', []))} poll(s); last code {st.get('response_code')}: {st.get('response_message')}")
        if state == "FAILED":
            if state_file and state_file.exists():
                state_file.unlink()
            hint = (" getcompanyreport only serves reports created under your own account; a reference id from the specification "
                    "or from another account answers ENR029 even though its files may download directly (use --download-url).") if st.get("response_code") in ("ENR029", "EUP007") else ""
            raise NotFoundError((st.get("error") or f"{st.get('response_code')}: {st.get('response_message')}") + hint)
        if state != "READY":
            exit_code = 3
            report["error"] = f"report still generating ({st.get('response_code')}); re-run the same command to resume (state in {state_file.name})"
            step("download", "deferred", "waiting for SRC001 with file urls")
            raise StopIteration
        # ---------- 4. downloads ----------
        data = st.get("data") or {}
        wanted = [f.strip().lower() for f in args.formats.split(",") if f.strip()]
        urls = {"pdf": data.get("pdfUrl"), "xlsx": data.get("excelUrl"), "json": data.get("jsonUrl")}
        got = []
        for kind in ("pdf", "xlsx", "json"):
            if kind in wanted and urls.get(kind):
                ext = _ext_from_url(urls[kind], kind)
                d = intel.download(urls[kind], files_dir / f"{cin}_MCA_Report.{ext}")
                report["files"][kind] = {k: d.get(k) for k in ("url", "http_status", "ok", "bytes", "saved_to", "content_type", "error", "json_top_level_keys")}
                if d.get("ok"):
                    got.append(kind)
        step("download", "done" if got else "failed", f"saved {', '.join(got) or 'nothing'} to {files_dir}")
        if state_file and state_file.exists():
            state_file.unlink()
        # ---------- 5. raw data ----------
        if args.raw:
            rz = intel.raw_data(report["reference_id"]); sections["get_raw_data"] = rz
            furl = (rz.get("data") or {}).get("fileUrl") if isinstance(rz.get("data"), dict) else None
            if rz.get("ok") and furl:
                d = intel.download(furl, files_dir / f"{cin}_MCA_raw.zip")
                report["files"]["raw_zip"] = {k: d.get(k) for k in ("url", "http_status", "ok", "bytes", "saved_to", "error")}
                step("getrawdata", "done" if d.get("ok") else "failed", d.get("saved_to") or d.get("error") or "")
            else:
                step("getrawdata", "failed" if not rz.get("ok") else "pending", f"{rz.get('response_code')}: {rz.get('response_message')}")
    except StopIteration:
        pass
    except AuthError as exc:
        report["error"] = str(exc); exit_code = 2
    except InitiationError as exc:
        report["error"] = str(exc); exit_code = 4
    except NotFoundError as exc:
        report["error"] = str(exc); exit_code = 1
    except ScoreMeError as exc:
        report["error"] = str(exc); exit_code = 1
    finally:
        for sec in report["sections"].values():
            if isinstance(sec, dict):
                sec.pop("_binary", None)
        report["calls"] = client.calls
        report["stats"] = {"total_calls": len(client.calls), "ok": sum(1 for c in client.calls if c.get("ok")),
                           "failed": sum(1 for c in client.calls if c.get("ok") is False), "elapsed_ms": round((time.monotonic() - t0) * 1000)}
    text = json.dumps(report, indent=None if args.compact else 2, ensure_ascii=False, default=str)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True); out.write_text(text, encoding="utf-8")
        write_reports(out, report)
        print(f"wrote {out}, {out.with_name(out.stem + '_report.html')} ({report['stats']['ok']}/{report['stats']['total_calls']} calls ok, exit {exit_code})", file=sys.stderr)
    else:
        print(text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
