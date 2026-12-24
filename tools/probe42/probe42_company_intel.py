#!/usr/bin/env python3
"""
Probe42 Company Intelligence fetcher (API v1.3).

Resolves a company / LLP / proprietorship-partnership (P&P) on Probe42 from a CIN, LLPIN,
PAN, BID (Probe42's 64-char unique id) or legal name, then pulls every data block Probe42
exposes into ONE comprehensive JSON document. Every block records the exact URL called,
the HTTP status, the elapsed time and the data (or the error and what to do about it).

Workflow (Probe42 Annexure C, "API Workflow for Base API" and "API Workflow for Comprehensive API"):
  0. Search Entities API     GET /entities            name -> CIN / LLPIN / PAN      (skipped when an identifier is given)
  1. Data Status API         GET {prefix}/{id}/datastatus
       last_base_updated     older than --base-max-age-days     -> POST update-basedata, poll every 1 min  -> base-details
       last_details_updated  older than --details-max-age-days,
       or last_fin_year_end  behind the latest filed FY          -> POST update,          wait ~2 h       -> comprehensive-details
       otherwise                                                 -> FETCH INSTANTLY
  2. Base Details API        GET {prefix}/{id}/base-details
  3. Comprehensive API       GET {prefix}/{id}/comprehensive-details   (consumes credits)
       get-update-status: REQUESTED -> keep polling | FULFILLED -> fetch | CANCELLED (inactive company) -> END
       --wait-mode async (default): the update request is saved to a state file and the run exits 3;
       re-run the same command later and the script resumes from get-update-status.
  4. --directors / --report / --inc-docs / --documents   as before
  A workflow trace (every decision and why) is written into the JSON and a Markdown run report (--run-report).

Usage:
    export PROBE42_API_KEY="..."
    python3 probe42_company_intel.py U24239DL2002PTC114413 --env sandbox -o out/acme.json
    python3 probe42_company_intel.py AAACB8573G --auto-update --directors --report -o out/cocacola.json
    python3 probe42_company_intel.py 5eeeb9ce3e0a...4ac1e4 --id-type bid
    python3 probe42_company_intel.py 00121863 --id-type din             # director lookup only
    python3 probe42_company_intel.py --show-ip                            # IP to whitelist
    python3 probe42_company_intel.py --list-endpoints --env production    # URL catalogue
    python3 probe42_company_intel.py <id> --dry-run                       # print URLs, call nothing

Exit codes: 0 ok, 1 entity not found / bad input, 2 auth or IP-allowlist problem, 3 update still pending.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

LOG = logging.getLogger("probe42")
HERE = Path(__file__).resolve().parent
DEFAULT_REGISTRY = HERE / "endpoints.json"

CIN_RE = re.compile(r"^[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$", re.I)
LLPIN_RE = re.compile(r"^[A-Z]{3}-?\d{4}$", re.I)
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$", re.I)
BID_RE = re.compile(r"^[0-9a-f]{64}$", re.I)
DIN_RE = re.compile(r"^\d{8}$")
NEW_CIN_RE = re.compile(r"New CIN is\s+([LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})", re.I)

# PAN 4th character -> holder type
PAN_TYPE = {"C": "company", "F": "llp", "P": "pnp", "H": "pnp", "A": "pnp", "B": "pnp", "T": "pnp", "G": "company", "L": "company", "J": "company"}


class Probe42Error(Exception):
    pass


class AuthError(Probe42Error):
    pass


class NotFoundError(Probe42Error):
    pass


class PendingError(Probe42Error):
    """Data is being prepared on Probe42's side (424 PAN mapping / update not FULFILLED)."""


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #
class Probe42Client:
    def __init__(self, api_key: str, data_base: str, reports_base: str, api_version: str,
                 timeout: float = 60.0, min_interval: float = 0.25, dry_run: bool = False):
        if not api_key and not dry_run:
            raise AuthError("PROBE42_API_KEY is not set")
        self.data_base = data_base.rstrip("/")
        self.reports_base = reports_base.rstrip("/")
        self.api_version = api_version
        self.timeout = timeout
        self.min_interval = min_interval
        self.dry_run = dry_run
        self._last = 0.0
        self.calls: List[Dict[str, Any]] = []

        self.session = requests.Session()
        self.session.headers.update({
            "x-api-key": api_key or "DRY-RUN",
            "x-api-version": api_version,
            "Accept": "application/json",
            "User-Agent": "probe42-company-intel/2.0",
        })
        retry = Retry(total=3, backoff_factor=1.5, status_forcelist=(500, 502, 503, 504),
                      allowed_methods=("GET", "POST"), respect_retry_after_header=True)
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.mount("http://", HTTPAdapter(max_retries=retry))

    @staticmethod
    def _explain(status: int, body: Any) -> str:
        msg = ""
        if isinstance(body, dict):
            msg = str(body.get("message") or body.get("error") or body.get("detail") or "")
        table = {
            400: "Bad request: invalid URL/parameters (name search needs > 3 characters; director lookup needs DIN or PAN).",
            403: "Forbidden: API key invalid/missing, or this server's IP is not on the Probe42 allowlist (apiportal.probe42.in > My Account > Whitelisted IPs).",
            404: "Not found: entity does not exist for this identifier, or data not probed yet (call update), or API version unsupported.",
            422: "Unprocessable: invalid CIN/DIN/PAN format, entity inactive, or CIN has changed (see message).",
            424: "PAN mapping initiated on Probe42's side: retry in ~4 hours (stop after 10 days).",
            429: "Rate limit exceeded or insufficient credits for this call (buy credits on the platform).",
            500: "Probe42 internal error: retry later.",
        }
        if "sandbox" in msg.lower() and "unsupported" in msg.lower():
            return ("Sandbox only serves its fixed set of sample identifiers; this one is not among them. "
                    "Use --env production for real companies (consumes credits), or a sandbox sample CIN from the portal.")
        if status == 403 and "missing authentication token" in msg.lower():
            # AWS API Gateway wording for "no such route": the path is wrong, not the key or IP.
            return ("Endpoint path does not exist on this Probe42 API (gateway said 'Missing Authentication Token'). "
                    "Check the path in endpoints.json; the key and IP allowlist are not the problem.")
        base = table.get(status, f"HTTP {status}")
        return f"{base} Probe42 said: {msg!r}" if msg else base

    def call(self, method: str, url: str, params: Optional[Dict[str, Any]] = None,
             stream_binary: bool = False, allow_redirects: bool = True) -> Dict[str, Any]:
        full = f"{url}?{urlencode(params)}" if params else url
        env: Dict[str, Any] = {"url": full, "method": method, "api_version": self.api_version,
                               "requested_at": datetime.now(timezone.utc).isoformat()}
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
            resp = self.session.request(method, url, params=params, timeout=self.timeout,
                                        allow_redirects=allow_redirects)
            env["http_status"] = resp.status_code
            ctype = resp.headers.get("Content-Type", "")
            if resp.status_code == 200 and (stream_binary or "pdf" in ctype or "octet-stream" in ctype):
                env["ok"] = True
                env["content_type"] = ctype
                env["bytes"] = len(resp.content)
                env["_binary"] = resp.content
            else:
                try:
                    body: Any = resp.json()
                except ValueError:
                    body = {"raw": resp.text[:4000]}
                if 200 <= resp.status_code < 300:
                    env["ok"] = True
                    env["data"] = body.get("data", body) if isinstance(body, dict) else body
                    if isinstance(body, dict) and "metadata" in body:
                        env["metadata"] = body["metadata"]
                else:
                    env["ok"] = False
                    env["error"] = self._explain(resp.status_code, body)
                    env["response"] = body
        except requests.RequestException as exc:
            env.update(ok=False, http_status=None, error=f"network error: {exc}")
        finally:
            self._last = time.monotonic()
            env["elapsed_ms"] = round((time.monotonic() - t0) * 1000)

        self.calls.append({k: env.get(k) for k in ("method", "url", "http_status", "ok", "elapsed_ms", "error")})
        LOG.info("%s %s -> %s (%s ms)", method, full, env.get("http_status"), env["elapsed_ms"])
        return env

    def data(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.call(method, self.data_base + path, params)

    def report(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.call("GET", self.reports_base + path, params, stream_binary=True)


# --------------------------------------------------------------------------- #
# Orchestrator
# --------------------------------------------------------------------------- #
class CompanyIntel:
    def __init__(self, client: Probe42Client, registry: Dict[str, Any]):
        self.c = client
        self.reg = registry
        self.prefix = registry["entity_prefix"]

    # ---- identifiers ----
    @staticmethod
    def classify(query: str, forced: str = "auto") -> str:
        if forced != "auto":
            return forced
        q = query.strip().upper()
        if CIN_RE.match(q):
            return "cin"
        if LLPIN_RE.match(q):
            return "llpin"
        if BID_RE.match(q):
            return "bid"
        if PAN_RE.match(q):
            return "pan"
        if DIN_RE.match(q):
            return "din"
        return "name"

    def _path(self, key: str, group: str, entity: str, ident: str) -> Tuple[str, Dict[str, Any]]:
        spec = self.reg[group][key]
        if spec.get("enabled", True) is False:
            raise Probe42Error(f"endpoint {key} is disabled in endpoints.json")
        if entity not in spec["entities"]:
            raise Probe42Error(f"endpoint {key} is not available for entity type {entity}")
        path = spec["path"].replace("{prefix}", self.prefix.get(entity, "")).replace("{id}", ident)
        return path, spec

    @staticmethod
    def _id_params(id_type: str) -> Dict[str, Any]:
        # CIN / LLPIN need no identifier_type; PAN and BID must be declared.
        return {"identifier_type": id_type.upper()} if id_type.lower() in ("pan", "bid") else {}

    # ---- resolution ----
    def resolve(self, query: str, id_type: str, entity_type: str) -> Dict[str, Any]:
        q = query.strip()
        res: Dict[str, Any] = {"input": query, "detected_type": id_type, "steps": []}
        if id_type == "cin":
            res.update(entity_type="company", id=q.upper(), identifier_type="CIN")
        elif id_type == "llpin":
            llpin = q.upper()
            llpin = llpin if "-" in llpin else f"{llpin[:3]}-{llpin[3:]}"
            res.update(entity_type="llp", id=llpin, identifier_type="LLPIN")
        elif id_type == "bid":
            res.update(entity_type=entity_type if entity_type != "auto" else "company", id=q.lower(), identifier_type="BID")
        elif id_type == "pan":
            guess = PAN_TYPE.get(q.upper()[3], "company")
            res.update(entity_type=entity_type if entity_type != "auto" else guess, id=q.upper(), identifier_type="PAN",
                       pan_holder_hint=guess)
        elif id_type == "din":
            res.update(entity_type="director", id=q, identifier_type="DIN")
        else:
            self._resolve_by_name(q, entity_type, res)
        return res

    def _resolve_by_name(self, name: str, entity_type: str, res: Dict[str, Any]) -> None:
        """Search Entities API (Annexure C step 1): GET /entities -> CIN / LLPIN / PAN."""
        if len(name) <= 3:
            raise NotFoundError("Search string must be longer than three characters")
        spec = self.reg.get("search", {}).get("entities") or self.reg.get("search", {}).get("companies")
        if not spec:
            raise NotFoundError("No search endpoint configured; pass a CIN/LLPIN/PAN/BID instead")
        env: Dict[str, Any] = {}
        for style in spec.get("query_styles", ["filters", "name"]):
            params = ({"filters": json.dumps({"nameStartsWith": name}), "limit": 10, "offset": 0} if style == "filters"
                      else {"name": name, "limit": 10, "offset": 0})
            env = self.c.data("GET", spec["path"], params)
            env["query_style"] = style
            res["steps"].append({k: env.get(k) for k in ("url", "http_status", "ok", "error")})
            if env.get("ok") or env.get("http_status") not in (400, 403, 404):
                break
        if not env.get("ok"):
            if env.get("http_status") == 403:
                raise NotFoundError("Search Entities API returned 403 for every query style. If a CIN-based call on the same key "
                                    "and environment works, the search endpoint is not enabled for your plan: ask Probe42 support "
                                    "to enable 'Search Entities'. Otherwise check the key and the IP allowlist. "
                                    f"Probe42 said: {json.dumps((env.get('response') or {}).get('message'))}")
            raise NotFoundError(f"Entity search failed ({env.get('error')}). Try another query style in endpoints.json "
                                f"(search.entities.query_styles) or pass a CIN/LLPIN/PAN/BID.")
        data = env.get("data") or {}
        items = data.get("entities") or data.get("companies") or data.get("llps") or (data if isinstance(data, list) else [])
        if isinstance(data, dict) and not items:
            for v in data.values():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    items = v
                    break
        res["candidates"] = items
        if not items:
            raise NotFoundError(f"No entity found for name '{name}'")
        norm = lambda s_: re.sub(r"[^A-Z0-9]", "", (s_ or "").upper())
        exact = [i for i in items if norm(i.get("legal_name") or i.get("name")) == norm(name)]
        chosen = exact[0] if exact else items[0]
        ident = chosen.get("cin") or chosen.get("llpin") or chosen.get("identifier") or chosen.get("id")
        if ident and CIN_RE.match(str(ident)):
            res.update(entity_type="company", id=str(ident).upper(), identifier_type="CIN")
        elif ident and LLPIN_RE.match(str(ident)):
            res.update(entity_type="llp", id=str(ident).upper(), identifier_type="LLPIN")
        elif chosen.get("pan"):
            pan = str(chosen["pan"]).upper()
            res.update(entity_type=entity_type if entity_type != "auto" else PAN_TYPE.get(pan[3], "company"), id=pan, identifier_type="PAN")
        else:
            raise NotFoundError(f"Search hit carries no CIN/LLPIN/PAN: {chosen}")
        res.update(matched_name=chosen.get("legal_name") or chosen.get("name"),
                   match_quality="exact" if exact else "first_result", ambiguous=len(items) > 1 and not exact)

    # ---- blocks ----
    def fetch(self, key: str, entity: str, ident: str, id_type: str, extra: Optional[Dict[str, Any]] = None,
              group: str = "data") -> Dict[str, Any]:
        path, spec = self._path(key, group, entity, ident)
        params = {**self._id_params(id_type), **(extra or {})}
        env = self.c.report(path, params or None) if group == "reports" else self.c.data(spec["method"], path, params or None)
        env["description"] = spec.get("description")
        env["cost"] = spec.get("cost")
        return env

    def check_update_status(self, entity: str, ident: str, id_type: str, request_id: str) -> Dict[str, Any]:
        env = self.fetch("get_update_status", entity, ident, id_type, {"request_id": request_id})
        env["status"] = ((env.get("data") or {}).get("status") or "").upper() or None
        return env

    def wait_for_update(self, entity: str, ident: str, id_type: str, request_id: str,
                        poll_every: float, max_wait: float) -> Dict[str, Any]:
        """Poll get-update-status: REQUESTED -> keep polling, FULFILLED -> done, CANCELLED -> stop (inactive company)."""
        deadline = time.monotonic() + max_wait
        polls: List[Dict[str, Any]] = []
        last: Dict[str, Any] = {}
        while True:
            last = self.check_update_status(entity, ident, id_type, request_id)
            status = last.get("status")
            polls.append({"at": last["requested_at"], "http_status": last.get("http_status"), "status": status or last.get("error")})
            if status in ("FULFILLED", "CANCELLED"):
                break
            if last.get("http_status") in (403, 404, 422) and not status:
                break
            if self.c.dry_run or time.monotonic() >= deadline:
                break
            time.sleep(poll_every)
        last["polls"] = polls
        last["fulfilled"] = last.get("status") == "FULFILLED"
        last["cancelled"] = last.get("status") == "CANCELLED"
        return last

    # ---- summary ----
    @staticmethod
    def summarise(entity: str, sections: Dict[str, Any]) -> Dict[str, Any]:
        s: Dict[str, Any] = {"entity_type": entity}
        base = (sections.get("base_details") or {}).get("data") or {}
        comp = (sections.get("comprehensive_details") or {}).get("data") or {}
        core_key = {"company": "company", "llp": "llp", "pnp": "pnp"}.get(entity, "company")
        core = comp.get(core_key) or base.get(core_key) or {}
        for k in ("legal_name", "cin", "llpin", "pan", "status", "efiling_status", "active_compliance", "cirp_status",
                  "incorporation_date", "classification", "category", "sub_category", "class", "paid_up_capital",
                  "authorized_capital", "sum_of_charges", "total_obligation_of_contribution", "last_agm_date",
                  "last_filing_date", "last_annual_returns_filed_date", "last_financial_reporting_date",
                  "next_cin", "email", "website", "registered_address"):
            if core.get(k) is not None:
                s[k] = core[k]

        people = (comp.get("authorized_signatories") or comp.get("directors") or comp.get("owners")
                  or base.get("authorized_signatories") or base.get("directors") or base.get("owners") or [])
        s["active_signatories"] = [{"name": p.get("name"), "din": p.get("din"), "pan": p.get("pan"),
                                    "designation": p.get("designation"), "din_status": p.get("din_status"),
                                    "appointed": p.get("date_of_appointment")}
                                   for p in people if isinstance(p, dict) and not p.get("date_of_cessation")]
        s["signatories_total"] = len(people)

        charges = comp.get("open_charges") or base.get("open_charges") or []
        if isinstance(charges, list):
            s["open_charges_count"] = len(charges)
            s["open_charges_amount"] = sum(c.get("amount") or 0 for c in charges if isinstance(c.get("amount"), (int, float)))
            s["charge_holders"] = sorted({c.get("holder_name") for c in charges if c.get("holder_name")})

        if comp:
            s["key_indicators"] = comp.get("key_indicators")
            s["probe_financial_score"] = comp.get("probe_financial_score")
            s["filing_dates"] = comp.get("filing_dates")
            s["struck_off"] = comp.get("struckoff248_details")
            fins = comp.get("financials") or []
            if isinstance(fins, list) and fins:
                latest = max(fins, key=lambda f: str(f.get("year") or ""))
                s["latest_financials"] = {"year": latest.get("year"), "nature": latest.get("nature"),
                                          "filing_standard": latest.get("filing_standard"),
                                          "ratios": latest.get("ratios"),
                                          "pnl_subtotals": (latest.get("pnl") or {}).get("subTotals"),
                                          "bs_subtotals": (latest.get("bs") or {}).get("subTotals")}
                s["financial_years_available"] = sorted(str(f.get("year")) for f in fins)
            gst = comp.get("gst_details") or []
            if isinstance(gst, list):
                s["gst"] = {"registrations": len(gst),
                            "active": sum(1 for g in gst if str(g.get("status", "")).lower() == "active"),
                            "filing_timeliness": sorted({g.get("filing_timeliness") for g in gst if g.get("filing_timeliness")})}
            epfo = comp.get("establishments_registered_with_epfo") or []
            if isinstance(epfo, list):
                s["epfo"] = {"establishments": len(epfo),
                             "employees_latest": sum(e.get("no_of_employees") or 0 for e in epfo if isinstance(e.get("no_of_employees"), (int, float))),
                             "payment_timeliness": sorted({e.get("payment_timeliness") for e in epfo if e.get("payment_timeliness")})}
            legal = comp.get("legal_history") or []
            if isinstance(legal, list):
                s["legal"] = {"cases": len(legal),
                              "pending": sum(1 for l in legal if str(l.get("case_status", "")).lower() == "pending"),
                              "against_corporate": sum(1 for l in legal if "against" in str(l.get("case_type", "")).lower()),
                              "severe": sum(1 for l in legal if str(l.get("severity", "")).lower() in ("high", "severe"))}
            ratings = comp.get("credit_ratings") or []
            s["credit_ratings_count"] = len(ratings) if isinstance(ratings, list) else (1 if ratings else 0)
            for k in ("holding_entities", "subsidiary_entities", "associate_entities", "joint_ventures"):
                v = comp.get(k)
                if isinstance(v, dict):
                    s[k + "_count"] = sum(len(x) for x in (v.get("company"), v.get("llp"), v.get("others")) if isinstance(x, list))
            s["defaulter_list"] = comp.get("defaulter_list") or None
            s["msme_payment_delays"] = (comp.get("msme_supplier_payment_delays") or {}).get("trend")

        ds = (sections.get("data_status") or {}).get("data") or {}
        if ds.get("data_status"):
            s["data_freshness"] = ds["data_status"]
        s["sections_ok"] = [k for k, v in sections.items() if v.get("ok")]
        s["sections_failed"] = {k: v.get("error") for k, v in sections.items() if v.get("ok") is False}
        return s


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def public_ip() -> str:
    for url in ("https://api.ipify.org", "https://checkip.amazonaws.com", "https://ifconfig.me/ip"):
        try:
            r = requests.get(url, timeout=10)
            if r.ok:
                return r.text.strip()
        except requests.RequestException:
            continue
    return "unknown (no outbound access to IP echo services)"


def list_endpoints(reg: Dict[str, Any], env: str) -> None:
    print(f"x-api-version: {reg['api_version']}   env: {env}")
    for group in ("data", "reports"):
        base = reg["base_urls"][group][env]
        print(f"\n[{group.upper()}]  base {base}")
        for key, spec in reg[group].items():
            if key.startswith("_"):
                continue
            flag = "" if spec.get("enabled", True) else "  (disabled)"
            for ent in spec["entities"]:
                path = spec["path"].replace("{prefix}", reg["entity_prefix"].get(ent, "")).replace("{id}", "{identifier}")
                q = "?" + "&".join(f"{p}=" for p in spec.get("params", [])) if spec.get("params") else ""
                print(f"  {spec['method']:4} {base}{path}{q}   [{key} / {ent}]{flag}")
            print(f"       {spec.get('description', '')}")
    s = reg.get("search", {}).get("entities") or reg.get("search", {}).get("companies")
    if s:
        print(f"\n[SEARCH ENTITIES] ({s.get('status')})  GET {reg['base_urls']['data'][env]}{s['path']}?{'|'.join(s.get('query_styles', ['filters']))}=<name>&limit=&offset=")
    w = reg.get("workflow", {})
    if w:
        print(f"\n[WORKFLOW] base: update-basedata if last_base_updated > {w.get('base_max_age_days')} d, poll every {w.get('base_poll_seconds')} s; "
              f"comprehensive: update if last_details_updated > {w.get('details_max_age_days')} d or last_fin_year_end behind latest FY, wait mode {w.get('comprehensive_wait_mode')} (~2 h)")


def save_pdf(env: Dict[str, Any], dest: Path) -> None:
    blob = env.pop("_binary", None)
    if blob is None and env.get("ok") and isinstance(env.get("data"), (str, dict)):
        d = env["data"]
        b64 = d if isinstance(d, str) else (d.get("file") or d.get("base64") or d.get("content"))
        if isinstance(b64, str):
            try:
                blob = base64.b64decode(b64)
            except Exception:
                blob = None
    if blob:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        env["saved_to"] = str(dest)
        env["bytes"] = len(blob)
        env.pop("data", None)



def _days_since(date_str: Optional[str]) -> Optional[int]:
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return (datetime.now(timezone.utc).date() - datetime.strptime(date_str[:19], fmt).date()).days
        except ValueError:
            continue
    return None


def latest_expected_fy_end(today: Optional[datetime] = None, filing_lag_days: int = 213) -> str:
    """Most recent 31 March whose AOC-4 should already be on MCA (FY end + ~7 months filing window)."""
    d = (today or datetime.now(timezone.utc)).date()
    fy_end = d.replace(month=3, day=31)
    if fy_end > d:
        fy_end = fy_end.replace(year=fy_end.year - 1)
    if (d - fy_end).days < filing_lag_days:
        fy_end = fy_end.replace(year=fy_end.year - 1)
    return fy_end.isoformat()


def decide_base_update(ds: Dict[str, Any], max_age_days: int, force: bool) -> Tuple[bool, str]:
    """Annexure C, Base workflow: look at last_base_updated."""
    if force:
        return True, "forced by --refresh-base"
    lb = ds.get("last_base_updated")
    age = _days_since(lb)
    if lb is None:
        return True, "last_base_updated missing: base data never pulled"
    if age is not None and age > max_age_days:
        return True, f"last_base_updated={lb} is {age} days old (> {max_age_days})"
    return False, f"last_base_updated={lb} is {age} days old (<= {max_age_days}): fetch instantly"


def decide_comprehensive_update(ds: Dict[str, Any], max_age_days: int, force: bool, filing_lag_days: int) -> Tuple[bool, str]:
    """Annexure C, Comprehensive workflow: look at (1) last_details_updated and (2) last_fin_year_end."""
    if force:
        return True, "forced by --refresh"
    ld = ds.get("last_details_updated")
    lf = ds.get("last_fin_year_end")
    if ld is None:
        return True, "last_details_updated missing: entity not probed yet"
    age = _days_since(ld)
    if age is not None and age > max_age_days:
        return True, f"(1) last_details_updated={ld} is {age} days old (> {max_age_days})"
    expected = latest_expected_fy_end(filing_lag_days=filing_lag_days)
    if lf and lf < expected:
        return True, f"(2) last_fin_year_end={lf} is behind the latest filed FY ({expected})"
    return False, f"last_details_updated={ld} ({age} days), last_fin_year_end={lf} covers FY {expected}: fetch instantly"


def pending_state_path(output: Optional[Path], ident: str) -> Path:
    base = output.parent if output else Path(".")
    base.mkdir(parents=True, exist_ok=True)
    return base / f".probe42_pending_{ident}.json"


FLOW_STEPS = [
    # key, label, diagram box, which workflow step names / sections mark it as executed
    ("search",      "Search Entities API",            "GET /entities",                                   ["Search Entities"]),
    ("datastatus",  "Data Status API",                "GET {prefix}/{id}/datastatus",                     ["Data Status"]),
    ("base_q",      "Base: data update required?",    "last_base_updated vs threshold",                   ["Base update required?"]),
    ("base_upd",    "Update Base Details API",        "POST {prefix}/{id}/update-basedata",               ["Update Base Details"]),
    ("base_wait",   "Wait 1 minute / Get Update Status", "GET {prefix}/{id}/get-update-status",           ["Update Base Details"]),
    ("base",        "Base Details API",               "GET {prefix}/{id}/base-details",                   ["Base Details"]),
    ("comp_q",      "Comprehensive: data update required?", "last_details_updated, last_fin_year_end",    ["Comprehensive update required?", "Resume pending update"]),
    ("comp_upd",    "Update Comprehensive API",       "POST {prefix}/{id}/update",                        ["Update Comprehensive"]),
    ("comp_wait",   "Wait ~2 hours / Get Update Status", "GET {prefix}/{id}/get-update-status",           ["Get Update Status"]),
    ("comp",        "Comprehensive Details API",      "GET {prefix}/{id}/comprehensive-details",          ["Comprehensive Details"]),
    ("extras",      "Reports / documents / directors", "GET probe_reports/.../reports, reference-document", ["__extras__"]),
]


def _flow_state(report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Map each diagram box to executed / skipped / failed / not reached, using the workflow trace and sections."""
    wf = report.get("workflow") or []
    sections = report.get("sections") or {}
    by_step: Dict[str, Dict[str, Any]] = {}
    for w in wf:
        by_step.setdefault(w["step"], w)
    state: Dict[str, Dict[str, Any]] = {}
    def put(key, status, text=""):
        state[key] = {"status": status, "text": text}
    w = by_step.get("Search Entities")
    put("search", "skipped" if (w and w["decision"] == "skipped") else ("done" if w else "not reached"), w["reason"] if w else "")
    w = by_step.get("Data Status"); put("datastatus", "done" if w and w["decision"] == "ok" else ("failed" if w else "not reached"), w["reason"] if w else "")
    w = by_step.get("Base update required?")
    yes = bool(w and w["decision"].startswith("YES"))
    put("base_q", ("yes" if yes else "no") if w else "not reached", w["reason"] if w else "")
    put("base_upd", "done" if "base_update_request" in sections else ("skipped" if w else "not reached"), (by_step.get("Update Base Details") or {}).get("reason", ""))
    st = sections.get("base_update_status") or {}
    put("base_wait", ("done" if st.get("fulfilled") else "failed") if st else ("skipped" if w else "not reached"),
        f"{len(st.get('polls', []))} poll(s): " + ", ".join(p.get("status") or "?" for p in st.get("polls", [])) if st else "")
    w = by_step.get("Base Details"); put("base", "done" if w and w["decision"] == "ok" else ("failed" if w else "not reached"), w["reason"] if w else "")
    w = by_step.get("Comprehensive update required?") or by_step.get("Resume pending update")
    yes = bool(w and (w["decision"].startswith("YES") or w["step"] == "Resume pending update"))
    put("comp_q", ("yes" if yes else "no") if w else "not reached", w["reason"] if w else "")
    put("comp_upd", "done" if "update_request" in sections else ("skipped" if w else "not reached"), (by_step.get("Update Comprehensive") or {}).get("reason", ""))
    st = sections.get("update_status") or {}
    g = by_step.get("Get Update Status")
    put("comp_wait", ({"FULFILLED": "done", "CANCELLED": "failed", "REQUESTED": "pending"}.get(st.get("status") or (g or {}).get("decision"), "failed")) if (st or g) else ("skipped" if w else "not reached"),
        (f"{len(st.get('polls', []))} poll(s): " + ", ".join(p.get("status") or "?" for p in st.get("polls", []))) if st.get("polls") else ((g or {}).get("reason", "") or (st.get("status") or "")))
    w = by_step.get("Comprehensive Details"); c = sections.get("comprehensive_details") or {}
    put("comp", "done" if c.get("ok") else ("pending" if (w and w["decision"] == "deferred") else ("failed" if (w or c) else "not reached")), w["reason"] if w else "")
    ex = [k for k in ("report_pdf", "report_xls", "incorporation_documents", "reference_documents", "directors") if k in sections]
    put("extras", "done" if ex else "skipped", ", ".join(ex))
    return state


def _preview(obj: Any, limit: int = 2500) -> str:
    try:
        txt = json.dumps(obj, indent=1, ensure_ascii=False, default=str)
    except Exception:
        txt = str(obj)
    return txt if len(txt) <= limit else txt[:limit] + f"\n... ({len(txt) - limit} more characters, see JSON)"


def _section_rows(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for key, v in (report.get("sections") or {}).items():
        if not isinstance(v, dict):
            continue
        body = v.get("data")
        if body is None and v.get("saved_to"):
            body = {"saved_to": v.get("saved_to"), "bytes": v.get("bytes"), "content_type": v.get("content_type")}
        if body is None and "items" in v:
            body = {k2: {kk: vv for kk, vv in (val or {}).items() if kk in ("http_status", "ok", "saved_to", "bytes", "error", "url")} if isinstance(val, dict) else val
                    for k2, val in (v.get("items") or {}).items()}
        if body is None:
            body = v.get("response") or v.get("error")
        rows.append({"key": key, "url": v.get("url"), "method": v.get("method", "GET"), "status": v.get("http_status"), "ok": v.get("ok"),
                     "requested_at": v.get("requested_at"), "elapsed_ms": v.get("elapsed_ms"), "error": v.get("error"), "hint": v.get("hint"),
                     "metadata": v.get("metadata"), "polls": v.get("polls"), "body": body})
    return rows


def write_run_report(path: Path, report: Dict[str, Any]) -> None:
    """Markdown run report with a Mermaid flow diagram of the Annexure C path taken, timestamps and responses."""
    L: List[str] = []
    ent = report.get("entity") or {}
    st = report.get("stats") or {}
    L.append(f"# Probe42 run report: {ent.get('legal_name') or report.get('query')}")
    L.append("")
    L.append(f"- Generated: {report.get('generated_at')}")
    L.append(f"- Environment: {report.get('env')} ({report.get('base_urls', {}).get('data')})")
    L.append(f"- Query: `{report.get('query')}` -> {ent.get('type')} {ent.get('id')} ({ent.get('identifier_type')})")
    L.append(f"- Calls: {st.get('ok')}/{st.get('total_calls')} ok, {st.get('elapsed_ms')} ms total")
    if report.get("error"):
        L.append(f"- **Result: {report['error']}**")
    L.append("")
    L.append("## Flow (Annexure C) and path taken")
    L.append("")
    state = _flow_state(report)
    cls = {"done": "done", "yes": "done", "no": "no", "skipped": "skip", "failed": "fail", "pending": "pend", "not reached": "skip"}
    L.append("```mermaid")
    L.append("flowchart TD")
    L.append("  S[Search Entities API] --> ID{CIN / LLPIN / PAN}")
    L.append("  ID --> DS[Data Status API]")
    L.append("  DS --> BQ{Base data update required?}")
    L.append("  BQ -- Yes --> BU[Update Base Details API] --> BW[Wait 1 min / Get Update Status] --> BD[Base Details API]")
    L.append("  BQ -- No, fetch instantly --> BD")
    L.append("  BD --> CQ{Comprehensive update required?}")
    L.append("  CQ -- Yes --> CU[Update Comprehensive API] --> CW[Wait ~2 h / Get Update Status]")
    L.append("  CW -- Fulfilled --> CD[Comprehensive Details API]")
    L.append("  CW -- Requested --> CW")
    L.append("  CW -- Cancelled --> END((END))")
    L.append("  CQ -- No, fetch instantly --> CD")
    L.append("  CD --> EX[Reports / documents / directors]")
    L.append("  classDef done fill:#C6EFCE,stroke:#2E7D32,color:#000;")
    L.append("  classDef no fill:#FFEB9C,stroke:#B26A00,color:#000;")
    L.append("  classDef skip fill:#EEEEEE,stroke:#9E9E9E,color:#555;")
    L.append("  classDef fail fill:#FFC7CE,stroke:#C62828,color:#000;")
    L.append("  classDef pend fill:#FFF2CC,stroke:#B26A00,color:#000;")
    nodemap = {"search": "S", "datastatus": "DS", "base_q": "BQ", "base_upd": "BU", "base_wait": "BW", "base": "BD",
               "comp_q": "CQ", "comp_upd": "CU", "comp_wait": "CW", "comp": "CD", "extras": "EX"}
    for k, n in nodemap.items():
        L.append(f"  class {n} {cls.get(state.get(k, {}).get('status', 'not reached'), 'skip')};")
    L.append("```")
    L.append("")
    L.append("Legend: green = executed, amber = decision answered No (fetch instantly), light yellow = pending, red = failed or cancelled, grey = skipped or not reached.")
    L.append("")
    L.append("| Diagram box | Call | State | Detail |")
    L.append("|---|---|---|---|")
    for key, label, call, _ in FLOW_STEPS:
        stt = state.get(key, {})
        L.append(f"| {label} | `{call}` | {stt.get('status', '')} | {stt.get('text', '')} |")
    L.append("")
    L.append("## Decisions in order")
    L.append("")
    L.append("| # | Step | Decision | Reason |")
    L.append("|---|------|----------|--------|")
    for i, w in enumerate(report.get("workflow") or [], 1):
        L.append(f"| {i} | {w.get('step')} | {w.get('decision')} | {w.get('reason')} |")
    L.append("")
    L.append("## Timeline of calls")
    L.append("")
    L.append("| # | Requested at (UTC) | Method | HTTP | ms | URL |")
    L.append("|---|---|---|---|---|---|")
    secs = {v.get("url"): v for v in (report.get("sections") or {}).values() if isinstance(v, dict)}
    for i, c in enumerate(report.get("calls") or [], 1):
        ts = (secs.get(c.get("url")) or {}).get("requested_at") or ""
        L.append(f"| {i} | {ts} | {c.get('method')} | {c.get('http_status')} | {c.get('elapsed_ms')} | {c.get('url')} |")
    L.append("")
    L.append("## Responses obtained")
    L.append("")
    for row in _section_rows(report):
        L.append(f"### {row['key']}")
        L.append("")
        L.append(f"- {row['method']} `{row['url']}`")
        L.append(f"- Requested at: {row['requested_at']}  |  HTTP {row['status']}  |  {row['elapsed_ms']} ms  |  ok = {row['ok']}")
        if row.get("metadata"):
            L.append(f"- Metadata: `{json.dumps(row['metadata'], default=str)}`")
        if row.get("polls"):
            L.append("- Polls: " + "; ".join(f"{p.get('at')} -> {p.get('status')}" for p in row["polls"]))
        if row.get("error"):
            L.append(f"- Error: {row['error']}")
        if row.get("hint"):
            L.append(f"- Hint: {row['hint']}")
        L.append("")
        L.append("```json")
        L.append(_preview(row["body"]))
        L.append("```")
        L.append("")
    s_ = report.get("summary") or {}
    if s_:
        L.append("## Summary")
        L.append("")
        for k in ("legal_name", "cin", "llpin", "pan", "status", "efiling_status", "active_compliance", "incorporation_date", "paid_up_capital", "sum_of_charges",
                  "signatories_total", "open_charges_count", "open_charges_amount", "credit_ratings_count", "financial_years_available", "key_indicators", "probe_financial_score", "data_freshness", "sections_ok", "sections_failed"):
            if s_.get(k) is not None:
                L.append(f"- {k}: {json.dumps(s_[k], default=str)}")
        L.append("")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def write_html_report(path: Path, report: Dict[str, Any]) -> None:
    """Self-contained HTML run report: flow diagram with the path taken, timeline, responses. No external assets."""
    import html as _h
    ent = report.get("entity") or {}
    st = report.get("stats") or {}
    state = _flow_state(report)
    colors = {"done": ("#C6EFCE", "#2E7D32"), "yes": ("#C6EFCE", "#2E7D32"), "no": ("#FFEB9C", "#B26A00"), "skipped": ("#EEEEEE", "#9E9E9E"),
              "not reached": ("#EEEEEE", "#9E9E9E"), "failed": ("#FFC7CE", "#C62828"), "pending": ("#FFF2CC", "#B26A00")}
    def esc(x: Any) -> str:
        return _h.escape(str(x if x is not None else ""))
    boxes = []
    for i, (key, label, call, _) in enumerate(FLOW_STEPS):
        stt = state.get(key, {"status": "not reached", "text": ""}); bg, bd = colors.get(stt["status"], colors["skipped"])
        decision_word = {"yes": "YES - request an update", "no": "NO - fetch instantly"}.get(stt["status"], stt["status"])
        boxes.append(f'<div class="step" style="background:{bg};border-color:{bd}"><div class="n">{i+1}</div><div class="lbl">{esc(label)}</div>'
                     f'<div class="call">{esc(call)}</div><div class="st">{esc(decision_word)}</div><div class="txt">{esc(stt.get("text", ""))}</div></div>')
        if i < len(FLOW_STEPS) - 1:
            boxes.append('<div class="arrow">&#8595;</div>')
    wf_rows = "".join(f"<tr><td>{i}</td><td>{esc(w.get('step'))}</td><td>{esc(w.get('decision'))}</td><td>{esc(w.get('reason'))}</td></tr>"
                      for i, w in enumerate(report.get("workflow") or [], 1))
    secs = {v.get("url"): v for v in (report.get("sections") or {}).values() if isinstance(v, dict)}
    call_rows = "".join(f"<tr><td>{i}</td><td>{esc((secs.get(c.get('url')) or {}).get('requested_at') or '')}</td><td>{esc(c.get('method'))}</td>"
                        f"<td class=\"{'ok' if c.get('ok') else 'bad'}\">{esc(c.get('http_status'))}</td><td>{esc(c.get('elapsed_ms'))}</td><td class=\"url\">{esc(c.get('url'))}</td></tr>"
                        for i, c in enumerate(report.get("calls") or [], 1))
    resp = []
    for row in _section_rows(report):
        polls = ("<div><b>Polls:</b> " + "; ".join(f"{esc(p.get('at'))} &rarr; {esc(p.get('status'))}" for p in row["polls"]) + "</div>") if row.get("polls") else ""
        resp.append(f'<details {"open" if row["key"] in ("data_status", "base_details") else ""}><summary><span class="{"ok" if row["ok"] else "bad"}">HTTP {esc(row["status"])}</span> '
                    f'<b>{esc(row["key"])}</b> &nbsp; {esc(row["method"])} <span class="url">{esc(row["url"])}</span> &nbsp; <small>{esc(row["requested_at"])} &middot; {esc(row["elapsed_ms"])} ms</small></summary>'
                    f'{("<div><b>Metadata:</b> <code>" + esc(json.dumps(row["metadata"], default=str)) + "</code></div>") if row.get("metadata") else ""}{polls}'
                    f'{("<div class=err><b>Error:</b> " + esc(row["error"]) + "</div>") if row.get("error") else ""}'
                    f'{("<div class=err><b>Hint:</b> " + esc(row["hint"]) + "</div>") if row.get("hint") else ""}'
                    f'<pre>{esc(_preview(row["body"], 6000))}</pre></details>')
    s_ = report.get("summary") or {}
    sum_rows = "".join(f"<tr><td>{esc(k)}</td><td><code>{esc(json.dumps(s_[k], default=str))}</code></td></tr>"
                       for k in ("legal_name", "cin", "llpin", "pan", "status", "efiling_status", "active_compliance", "incorporation_date", "paid_up_capital", "authorized_capital", "sum_of_charges",
                                 "signatories_total", "open_charges_count", "open_charges_amount", "credit_ratings_count", "financial_years_available", "key_indicators", "probe_financial_score", "data_freshness", "sections_ok", "sections_failed")
                       if s_.get(k) is not None)
    html_doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Probe42 run report {esc(ent.get('id') or report.get('query'))}</title>
<style>
body{{font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#222;margin:24px;max-width:1200px}}
h1{{color:#1F3864;font-size:22px}} h2{{color:#1F3864;font-size:17px;margin-top:28px;border-bottom:2px solid #D9E1F2;padding-bottom:4px}}
.meta td{{padding:2px 12px 2px 0}} table{{border-collapse:collapse;width:100%;margin:8px 0}} th{{background:#1F3864;color:#fff;text-align:left;padding:6px}}
td{{border:1px solid #ddd;padding:5px;vertical-align:top}} tr:nth-child(even) td{{background:#F7F7F7}}
.ok{{color:#2E7D32;font-weight:bold}} .bad{{color:#C62828;font-weight:bold}} .url{{font-family:Consolas,monospace;font-size:12px;word-break:break-all}}
.flow{{display:flex;flex-direction:column;align-items:center;gap:0}} .step{{width:min(760px,95%);border:2px solid;border-radius:8px;padding:8px 12px;display:grid;grid-template-columns:28px 1fr;grid-column-gap:8px}}
.step .n{{font-weight:bold;grid-row:span 4}} .step .lbl{{font-weight:bold}} .step .call{{font-family:Consolas,monospace;font-size:12px;color:#444}} .step .st{{font-size:12px;text-transform:uppercase;letter-spacing:.3px}} .step .txt{{font-size:12px;color:#333}}
.arrow{{font-size:20px;line-height:22px;color:#777}} .legend span{{display:inline-block;padding:2px 8px;border-radius:4px;margin-right:6px;border:1px solid #999;font-size:12px}}
details{{border:1px solid #ddd;border-radius:6px;padding:6px 10px;margin:8px 0;background:#fff}} summary{{cursor:pointer}} pre{{background:#F4F6F8;padding:10px;overflow:auto;font-size:12px;max-height:420px}} .err{{color:#8a1c1c;margin:4px 0}}
.banner{{padding:10px 14px;border-radius:6px;margin:10px 0;background:{'#FFC7CE' if report.get('error') else '#C6EFCE'}}}
</style></head><body>
<h1>Probe42 run report: {esc(ent.get('legal_name') or report.get('query'))}</h1>
<table class="meta"><tr><td><b>Generated</b></td><td>{esc(report.get('generated_at'))}</td></tr>
<tr><td><b>Environment</b></td><td>{esc(report.get('env'))} &middot; {esc(report.get('base_urls', {}).get('data'))} &middot; reports {esc(report.get('base_urls', {}).get('reports'))}</td></tr>
<tr><td><b>Query</b></td><td><code>{esc(report.get('query'))}</code> &rarr; {esc(ent.get('type'))} <b>{esc(ent.get('id'))}</b> ({esc(ent.get('identifier_type'))})</td></tr>
<tr><td><b>Calls</b></td><td>{esc(st.get('ok'))}/{esc(st.get('total_calls'))} ok &middot; {esc(st.get('elapsed_ms'))} ms total &middot; api version {esc(report.get('api_version'))}</td></tr></table>
<div class="banner"><b>Result:</b> {esc(report.get('error') or 'completed')}</div>
<h2>1. Annexure C flow and the path taken</h2>
<p class="legend"><span style="background:#C6EFCE">executed</span><span style="background:#FFEB9C">decision: No, fetch instantly</span><span style="background:#FFF2CC">pending</span><span style="background:#FFC7CE">failed / cancelled</span><span style="background:#EEEEEE">skipped / not reached</span></p>
<div class="flow">{''.join(boxes)}</div>
<h2>2. Decisions in order</h2>
<table><tr><th>#</th><th>Step</th><th>Decision</th><th>Reason</th></tr>{wf_rows}</table>
<h2>3. Timeline of calls</h2>
<table><tr><th>#</th><th>Requested at (UTC)</th><th>Method</th><th>HTTP</th><th>ms</th><th>URL</th></tr>{call_rows}</table>
<h2>4. Responses obtained</h2>
{''.join(resp)}
<h2>5. Summary</h2>
<table><tr><th>Field</th><th>Value</th></tr>{sum_rows}</table>
<p><small>Generated by probe42_company_intel.py. Full payloads are in the JSON file next to this report.</small></p>
</body></html>"""
    path.write_text(html_doc, encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("query", nargs="?", help="CIN, LLPIN, PAN, BID, DIN or legal name")
    p.add_argument("--type", choices=["auto", "company", "llp", "pnp"], default="auto", help="Entity type (default: auto from identifier)")
    p.add_argument("--id-type", choices=["auto", "cin", "llpin", "pan", "bid", "din", "name"], default="auto")
    p.add_argument("--env", choices=["sandbox", "production"], default=os.getenv("PROBE42_ENV", "sandbox"))
    p.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    p.add_argument("--api-version", help="Override x-api-version")
    p.add_argument("--base-url", help="Override DATA base URL (testing)")
    p.add_argument("--reports-url", help="Override REPORTS base URL (testing)")
    p.add_argument("--mode", choices=["base", "full"], default="full",
                   help="base = base-details + datastatus only (no credits); full = also comprehensive-details")
    p.add_argument("--auto-update", action="store_true", help="(kept for compatibility; the workflow now always requests an update when data status says so)")
    p.add_argument("--refresh", action="store_true", help="Force POST /update (comprehensive) regardless of data status")
    p.add_argument("--refresh-base", action="store_true", help="Force POST /update-basedata regardless of data status")
    p.add_argument("--no-update", action="store_true", help="Never request updates; fetch whatever Probe42 holds")
    p.add_argument("--base-max-age-days", type=int, default=None, help="Request update-basedata if last_base_updated is older (default from endpoints.json workflow)")
    p.add_argument("--details-max-age-days", "--max-age-days", dest="details_max_age_days", type=int, default=None,
                   help="Request update if last_details_updated is older (default from endpoints.json workflow)")
    p.add_argument("--wait-mode", choices=["async", "poll", "none"], default=None,
                   help="How to wait for a comprehensive update: async = save request and exit 3, re-run to resume (default); poll = block and poll; none = submit and fetch whatever is there")
    p.add_argument("--base-poll-every", type=float, default=None, help="Seconds between polls for base updates (diagram: 1 minute)")
    p.add_argument("--base-max-wait", type=float, default=None, help="Max seconds to wait for a base update")
    p.add_argument("--poll-every", type=float, default=None, help="Seconds between polls for comprehensive updates in poll mode")
    p.add_argument("--max-wait", type=float, default=None, help="Max seconds to wait for a comprehensive update in poll mode (diagram: ~2 hours)")
    p.add_argument("--run-report", action="store_true", help="Also write a Markdown run report next to the JSON (on by default with -o)")
    p.add_argument("--no-run-report", action="store_true")
    p.add_argument("--directors", action="store_true", help="Also fetch director details + network for active signatories")
    p.add_argument("--max-directors", type=int, default=10)
    p.add_argument("--report", action="store_true", help="Download the curated report (reports API)")
    p.add_argument("--report-type", choices=["pdf", "xls", "both"], default="pdf", help="Report type for --report: pdf, xls or both (default pdf)")
    p.add_argument("--client-name", default=os.getenv("PROBE42_CLIENT_NAME", "evam"), help="client_name for the PDF report")
    p.add_argument("--unit", default="INR", help="Financial unit for the PDF report")
    p.add_argument("--inc-docs", help="Comma list of incorporation documents to download: AoA,MoA,CoI,INC20A (company) / CoI (LLP)")
    p.add_argument("--documents", type=int, default=0, metavar="N",
                   help="Download up to N MCA reference documents whose doc_id appears in comprehensive-details")
    p.add_argument("--no-datastatus", action="store_true")
    p.add_argument("-o", "--output", type=Path, help="Write JSON here (PDFs go to <output-stem>_files/)")
    p.add_argument("--compact", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="Print the URLs that would be called, call nothing")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--show-ip", action="store_true")
    p.add_argument("--list-endpoints", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def find_doc_ids(obj: Any, found: Optional[List[str]] = None) -> List[str]:
    found = found if found is not None else []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "doc_id" and isinstance(v, str) and v and v not in found:
                found.append(v)
            else:
                find_doc_ids(v, found)
    elif isinstance(obj, list):
        for it in obj:
            find_doc_ids(it, found)
    return found


# --------------------------------------------------------------------------- #
def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if (args.verbose or args.dry_run) else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)

    if args.show_ip:
        print(public_ip())
        print("Whitelist it at https://apiportal.probe42.in/v1/my-account/whitelisted-ips (may take up to 24h).", file=sys.stderr)
        return 0

    reg = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    api_version = args.api_version or reg["api_version"]
    data_base = args.base_url or reg["base_urls"]["data"][args.env]
    reports_base = args.reports_url or reg["base_urls"]["reports"][args.env]

    if args.list_endpoints:
        list_endpoints(reg, args.env)
        return 0
    if not args.query:
        print("error: query required (CIN / LLPIN / PAN / BID / DIN / name), or --show-ip / --list-endpoints", file=sys.stderr)
        return 1

    try:
        client = Probe42Client(os.getenv("PROBE42_API_KEY", ""), data_base, reports_base, api_version,
                               timeout=args.timeout, dry_run=args.dry_run)
    except AuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    intel = CompanyIntel(client, reg)
    t0 = time.monotonic()
    files_dir = (args.output.parent / f"{args.output.stem}_files") if args.output else Path("probe42_files")
    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(), "source": "Probe42", "api_version": api_version,
        "env": args.env, "base_urls": {"data": data_base, "reports": reports_base}, "query": args.query,
        "dry_run": args.dry_run,
    }
    sections: Dict[str, Any] = {}
    exit_code = 0

    try:
        id_type = CompanyIntel.classify(args.query, args.id_type)
        res = intel.resolve(args.query, id_type, args.type)
        report["resolution"] = res
        if res.get("ambiguous"):
            LOG.warning("Name search ambiguous; using '%s' (%s)", res.get("matched_name"), res["id"])

        # ---------- director-only mode ----------
        if res["entity_type"] == "director":
            sections["director_details"] = intel.fetch("director_details", "director", res["id"], "cin", {"identifier_type": "DIN"})
            path, spec = intel._path("director_network", "data", "director", "")
            env = client.data("GET", path, {"din": res["id"]})
            env.update(description=spec.get("description"), cost=spec.get("cost"))
            sections["director_network"] = env
            report["entity"] = {"type": "director", "id": res["id"]}
            report["sections"] = sections
            raise StopIteration

        entity, ident, idt = res["entity_type"], res["id"], res["identifier_type"]

        wf_cfg = reg.get("workflow", {})
        base_max_age = args.base_max_age_days if args.base_max_age_days is not None else int(wf_cfg.get("base_max_age_days", 30))
        details_max_age = args.details_max_age_days if args.details_max_age_days is not None else int(wf_cfg.get("details_max_age_days", 90))
        wait_mode = args.wait_mode or wf_cfg.get("comprehensive_wait_mode", "async")
        base_poll = args.base_poll_every if args.base_poll_every is not None else float(wf_cfg.get("base_poll_seconds", 60))
        base_max_wait = args.base_max_wait if args.base_max_wait is not None else float(wf_cfg.get("base_max_wait_seconds", 900))
        comp_poll = args.poll_every if args.poll_every is not None else float(wf_cfg.get("comprehensive_poll_seconds", 300))
        comp_max_wait = args.max_wait if args.max_wait is not None else float(wf_cfg.get("comprehensive_max_wait_seconds", 7200))
        filing_lag = int(wf_cfg.get("fy_filing_lag_days", 213))
        workflow: List[Dict[str, Any]] = report.setdefault("workflow", [])
        def wf(step: str, decision: str, reason: str) -> None:
            workflow.append({"step": step, "decision": decision, "reason": reason})
            LOG.info("workflow: %s -> %s (%s)", step, decision, reason)
        wf("Search Entities", "skipped" if id_type != "name" else "done",
           f"identifier supplied ({res['identifier_type']})" if id_type != "name" else f"matched {res.get('matched_name')} -> {ident}")

        # ---------- 1. Data Status API (first call in both Annexure C flows) ----------
        ds = intel.fetch("data_status", entity, ident, idt)
        if ds.get("http_status") == 404 and idt == "PAN" and args.type == "auto":
            for alt in [e for e in ("company", "llp", "pnp") if e != entity]:
                alt_env = intel.fetch("data_status", alt, ident, idt)
                if alt_env.get("ok"):
                    entity, ds = alt, alt_env
                    res["entity_type"] = alt
                    res["entity_type_note"] = f"PAN resolved under {alt} after {res.get('pan_holder_hint')} returned 404"
                    break
        if ds.get("http_status") == 422:
            m = NEW_CIN_RE.search(json.dumps(ds.get("response")))
            if m:
                res["cin_changed_to"] = m.group(1)
                ident, idt = m.group(1), "CIN"
                ds = intel.fetch("data_status", entity, ident, idt)
        sections["data_status"] = ds
        if ds.get("http_status") == 424:
            raise PendingError(ds["error"])
        if ds.get("http_status") == 403:
            raise AuthError(ds["error"])
        if ds.get("http_status") in (404, 422):
            raise NotFoundError(ds["error"])
        dsd = ((ds.get("data") or {}).get("data_status") or {}) if ds.get("ok") else {}
        if dsd.get("next_cin"):
            res["next_cin"] = dsd["next_cin"]
        wf("Data Status", "ok" if ds.get("ok") else "failed",
           f"last_base_updated={dsd.get('last_base_updated')}, last_details_updated={dsd.get('last_details_updated')}, last_fin_year_end={dsd.get('last_fin_year_end')}"
           if dsd else str(ds.get("error")))

        # ---------- 2. Base workflow: update-basedata if stale, else fetch instantly ----------
        need_base, why_base = decide_base_update(dsd, base_max_age, args.refresh_base)
        if args.no_update:
            need_base, why_base = False, "updates disabled by --no-update"
        wf("Base update required?", "YES - request an update" if need_base else "NO - fetch instantly", why_base)
        if need_base:
            upd = intel.fetch("update_basedata", entity, ident, idt)
            sections["base_update_request"] = upd
            rid = (upd.get("data") or {}).get("request_id")
            if upd.get("ok") and rid:
                st = intel.wait_for_update(entity, ident, idt, rid, base_poll, base_max_wait)
                sections["base_update_status"] = st
                wf("Update Base Details", st.get("status") or "unknown",
                   f"request_id={rid}, {len(st.get('polls', []))} poll(s) at {base_poll:.0f}s; {'proceeding' if st.get('fulfilled') else 'proceeding with existing base data'}")
            else:
                wf("Update Base Details", "request failed", str(upd.get("error")))

        base = intel.fetch("base_details", entity, ident, idt)
        if base.get("http_status") == 422:
            m = NEW_CIN_RE.search(json.dumps(base.get("response")))
            if m:
                res["cin_changed_to"] = m.group(1)
                ident, idt = m.group(1), "CIN"
                base = intel.fetch("base_details", entity, ident, idt)
        sections["base_details"] = base
        if base.get("http_status") == 424:
            raise PendingError(base["error"])
        if base.get("http_status") in (404, 422):
            raise NotFoundError(base["error"])
        core = (base.get("data") or {})
        core = core.get("company") or core.get("llp") or core.get("pnp") or {}
        real_id = core.get("cin") or core.get("llpin")
        if real_id and idt in ("PAN", "BID"):
            res["resolved_id"] = real_id
            ident, idt = real_id, ("CIN" if core.get("cin") else "LLPIN")
        report["entity"] = {"type": entity, "id": ident, "identifier_type": idt, "legal_name": core.get("legal_name"),
                            "bid": (base.get("metadata") or {}).get("bid")}
        wf("Base Details", "ok" if base.get("ok") else "failed", f"{core.get('legal_name')} status={core.get('status')} efiling={core.get('efiling_status')}" if base.get("ok") else str(base.get("error")))

        # ---------- 3. Comprehensive workflow ----------
        if args.mode == "full":
            inactive = str(core.get("efiling_status") or "").lower() not in ("", "active")
            state_file = pending_state_path(args.output, ident)
            pending: Optional[Dict[str, Any]] = None
            if state_file.exists():
                try:
                    pending = json.loads(state_file.read_text(encoding="utf-8"))
                except ValueError:
                    pending = None

            def submit_update() -> Optional[str]:
                upd = intel.fetch("update", entity, ident, idt)
                sections["update_request"] = upd
                rid_ = (upd.get("data") or {}).get("request_id")
                if upd.get("ok") and rid_:
                    return rid_
                wf("Update Comprehensive", "request failed", str(upd.get("error")))
                return None

            def resolve_pending(rid_: str, poll: bool) -> str:
                """Returns FULFILLED / CANCELLED / REQUESTED / ERROR and records the status section."""
                st = (intel.wait_for_update(entity, ident, idt, rid_, comp_poll, comp_max_wait) if poll
                      else intel.check_update_status(entity, ident, idt, rid_))
                sections["update_status"] = st
                status = st.get("status") or "ERROR"
                if status == "FULFILLED" or status == "CANCELLED":
                    state_file.unlink(missing_ok=True)
                return status

            comp_status: Optional[str] = None
            if pending and pending.get("request_id"):
                wf("Resume pending update", "checking", f"request_id={pending['request_id']} submitted {pending.get('submitted_at')}")
                comp_status = resolve_pending(pending["request_id"], poll=(wait_mode == "poll"))
                wf("Get Update Status", comp_status, f"request_id={pending['request_id']}")
            else:
                need_comp, why_comp = decide_comprehensive_update(dsd, details_max_age, args.refresh, filing_lag)
                if args.no_update:
                    need_comp, why_comp = False, "updates disabled by --no-update"
                if inactive and need_comp and not args.refresh:
                    need_comp, why_comp = False, f"company is {core.get('efiling_status')}: Probe42 cancels updates for in-active companies (use --refresh to request anyway)"
                wf("Comprehensive update required?", "YES - request an update" if need_comp else "NO - fetch instantly", why_comp)
                if need_comp:
                    rid = submit_update()
                    if rid:
                        state_file.write_text(json.dumps({"request_id": rid, "identifier": ident, "entity_type": entity,
                                                          "submitted_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
                        if wait_mode == "poll":
                            comp_status = resolve_pending(rid, poll=True)
                            wf("Get Update Status", comp_status, f"request_id={rid}, polled every {comp_poll:.0f}s up to {comp_max_wait:.0f}s")
                        elif wait_mode == "none":
                            comp_status = "REQUESTED"
                            wf("Get Update Status", "not awaited", f"request_id={rid} saved to {state_file.name}; fetching current data now")
                        else:
                            comp_status = resolve_pending(rid, poll=False)
                            wf("Get Update Status", comp_status, f"request_id={rid}; async mode: typically ~2 hours. Re-run this command to resume (state in {state_file.name})")

            if comp_status == "CANCELLED":
                wf("END", "cancelled", "Probe42 cancelled the update (company in-active); comprehensive data not fetched")
                report.setdefault("notes", []).append("comprehensive update CANCELLED by Probe42 (company in-active)")
                comp = {"ok": False, "http_status": None, "error": "update cancelled by Probe42 (company in-active)", "url": None}
                exit_code = 1
            elif comp_status == "REQUESTED" and wait_mode == "async":
                comp = {"ok": False, "http_status": None, "error": "update still REQUESTED; re-run this command to resume", "url": None,
                        "pending_state_file": str(state_file)}
                wf("Comprehensive Details", "deferred", "waiting for FULFILLED; exit code 3")
                exit_code = 3
            else:
                comp = intel.fetch("comprehensive_details", entity, ident, idt)
                msg = json.dumps(comp.get("response", "")).lower()
                if comp.get("http_status") == 404 and "not probed" in msg and comp_status is None and not args.no_update:
                    # data status gave no hint but the entity was never probed: request now (diagram: update -> wait -> fetch)
                    rid = submit_update()
                    if rid:
                        state_file.write_text(json.dumps({"request_id": rid, "identifier": ident, "entity_type": entity,
                                                          "submitted_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
                        if wait_mode == "poll":
                            st_ = resolve_pending(rid, poll=True)
                            wf("Get Update Status", st_, f"request_id={rid} (first probe)")
                            if st_ == "FULFILLED":
                                comp = intel.fetch("comprehensive_details", entity, ident, idt)
                            elif st_ == "CANCELLED":
                                exit_code = 1
                            else:
                                exit_code = 3
                        else:
                            comp["hint"] = f"first probe requested (request_id={rid}); re-run this command after ~2 hours to resume"
                            wf("Comprehensive Details", "deferred", "first probe requested; exit code 3")
                            exit_code = 3
                if comp.get("http_status") == 429:
                    comp["hint"] = "Comprehensive calls consume credits; top up on the platform or use --mode base."
                wf("Comprehensive Details", "ok" if comp.get("ok") else "failed", str(comp.get("error") or f"{len((comp.get('data') or {}))} blocks"))
            sections["comprehensive_details"] = comp
            comp_data = comp.get("data") or {}

            # ---------- 4. directors ----------
            if args.directors:
                people = (comp_data.get("authorized_signatories") or comp_data.get("directors")
                          or (base.get("data") or {}).get("authorized_signatories") or (base.get("data") or {}).get("directors") or [])
                active = [p for p in people if isinstance(p, dict) and not p.get("date_of_cessation") and (p.get("din") or p.get("pan"))]
                dsec: Dict[str, Any] = {}
                for p in active[: args.max_directors]:
                    key = p.get("din") or p.get("pan")
                    kind = "DIN" if p.get("din") else "PAN"
                    det = intel.fetch("director_details", "director", key, "cin", {"identifier_type": kind})
                    path, spec = intel._path("director_network", "data", "director", "")
                    net = client.data("GET", path, {"din": p["din"]} if p.get("din") else {"pan": p["pan"]})
                    net.update(description=spec.get("description"), cost=spec.get("cost"))
                    dsec[key] = {"name": p.get("name"), "designation": p.get("designation"), "details": det, "network": net}
                sections["directors"] = {"ok": True, "count": len(dsec), "skipped": max(0, len(active) - args.max_directors),
                                         "items": dsec, "url": "(multiple, see items)"}

            # ---------- 5. PDFs ----------
            if args.report:
                for rtype in (["pdf", "xls"] if args.report_type == "both" else [args.report_type]):
                    env = intel.fetch("report_pdf", entity, ident, idt,
                                      {"type": rtype, "client_name": args.client_name, "unit": args.unit}, group="reports")
                    blob = env.get("_binary") or b""
                    ext = "pdf" if rtype == "pdf" else ("xlsx" if blob[:2] == b"PK" else "xls")
                    save_pdf(env, files_dir / f"{ident}_report.{ext}")
                    sections[f"report_{rtype}"] = env
            if args.inc_docs:
                allowed = reg.get("incorporation_document_types", {}).get(entity, [])
                docs: Dict[str, Any] = {}
                for t in [x.strip() for x in args.inc_docs.split(",") if x.strip()]:
                    if allowed and t not in allowed:
                        docs[t] = {"ok": False, "error": f"{t} not available for {entity}; allowed: {allowed}"}
                        continue
                    env = intel.fetch("incorporation_document", entity, ident, idt, {"type": t}, group="reports")
                    save_pdf(env, files_dir / f"{ident}_{t}.pdf")
                    docs[t] = env
                sections["incorporation_documents"] = {"ok": any(d.get("ok") for d in docs.values()), "items": docs, "url": "(multiple, see items)"}
            if args.documents > 0:
                ids = find_doc_ids(comp_data)[: args.documents]
                docs = {}
                for i, doc_id in enumerate(ids, 1):
                    # live API expects 'doc-id' (hyphen) even though the spec writes doc_id
                    env = intel.fetch("document_by_id", entity, ident, idt, {"doc-id": doc_id}, group="reports")
                    save_pdf(env, files_dir / f"{ident}_doc{i}.pdf")
                    docs[doc_id] = env
                sections["reference_documents"] = {"ok": any(d.get("ok") for d in docs.values()), "available_doc_ids": find_doc_ids(comp_data),
                                                   "items": docs, "url": "(multiple, see items)"}

        report["summary"] = CompanyIntel.summarise(entity, sections)
        report["sections"] = sections

    except StopIteration:
        pass
    except AuthError as exc:
        report["error"] = str(exc); exit_code = 2
    except PendingError as exc:
        report["error"] = str(exc); exit_code = 3
    except NotFoundError as exc:
        report["error"] = str(exc); exit_code = 1
    except Probe42Error as exc:
        report["error"] = str(exc); exit_code = 1
    finally:
        report.setdefault("sections", sections)
        for sec in report["sections"].values():
            if isinstance(sec, dict):
                sec.pop("_binary", None)
        report["calls"] = client.calls
        report["stats"] = {"total_calls": len(client.calls), "ok": sum(1 for c in client.calls if c.get("ok")),
                           "failed": sum(1 for c in client.calls if c.get("ok") is False),
                           "elapsed_ms": round((time.monotonic() - t0) * 1000)}
        non_search = [c for c in client.calls if "/entities" not in str(c.get("url"))]
        if non_search and all(c.get("http_status") == 403 and "does not exist" not in str(c.get("error")) for c in non_search):
            report["error"] = ("All calls returned 403: check PROBE42_API_KEY and that this server's public IP "
                               "(--show-ip) is whitelisted on apiportal.probe42.in.")
            exit_code = 2

    text = json.dumps(report, indent=None if args.compact else 2, ensure_ascii=False, default=str)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        if (args.run_report or not args.no_run_report):
            rp = args.output.with_name(args.output.stem + "_report.md")
            write_run_report(rp, report)
            write_html_report(args.output.with_name(args.output.stem + "_report.html"), report)
            print(f"run report: {rp} and {rp.with_suffix('.html')}", file=sys.stderr)
        print(f"wrote {args.output} ({report['stats']['ok']}/{report['stats']['total_calls']} calls ok, exit {exit_code})", file=sys.stderr)
    elif args.run_report:
        stem = f"probe42_{(report.get('entity') or {}).get('id') or 'run'}_report"
        write_run_report(Path(stem + ".md"), report); write_html_report(Path(stem + ".html"), report)
    else:
        print(text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
