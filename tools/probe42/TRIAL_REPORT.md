# Probe42 API trial: workflow executed, expected versus observed

Period: 2 November to 24 December 2026. Executed from the staging server (private IP 172.31.14.112, public egress IP 13.205.30.174) with the Probe42 API key issued on apiportal.probe42.in. Tool: `tools/probe42/probe42_company_intel.py`.

## 1. Outcome in one paragraph

Every Probe42 capability tested on the **sandbox** behaved as documented once the correct paths and parameters were known: data status, base details, comprehensive details, the asynchronous update workflow, the PDF and Excel reports, and the incorporation documents. Two items could not be completed: **production access**, which returns 403 for every call with the same key that works on sandbox, and **name search**, whose endpoint path is now known but whose query parameter is undocumented and which could not be tested because production is blocked.

## 2. Steps executed, in order

| # | Step | What we expected | What we got | Status |
|---|------|------------------|-------------|--------|
| 1 | Whitelist the staging server IP on the portal | Whitelisting 172.31.14.112 would be enough | 172.31.14.112 is the private VPC address; Probe42 sees the public egress address. `--show-ip` printed 13.205.30.174 and that was whitelisted | Resolved |
| 2 | Install dependencies on Ubuntu | `pip install -r requirements.txt` | System Python had no pip; created a virtualenv with `python3 -m venv .venv` and installed `requests` | Resolved |
| 3 | Name search on sandbox (`/companies?filters=...`, path taken from the public probe-py client) | A list of matching companies | 403 "Missing Authentication Token": the gateway's wording for a path that does not exist on `probe_pro_sandbox` | Wrong path; learned later from Annexure C that search is `GET /entities` |
| 4 | Godrej & Boyce by CIN on sandbox, base mode | base-details and datastatus 200 | Both 200. Key and allowlist confirmed working | Met |
| 5 | Godrej full run on sandbox | comprehensive-details, PDF report, AoA, MoA, CoI, 5 MCA documents | comprehensive-details 200 with 40 blocks (34 populated); report PDF 279 pages; AoA, MoA, CoI downloaded; the 5 document-by-id calls returned 400 "doc-id is a mandatory parameter" | Met except documents; fixed by sending `doc-id` (hyphen) instead of the spec's `doc_id` |
| 6 | Pinnacle Lithium Power by CIN on sandbox | Same flow as Godrej | 404 "Unsupported parameter(s) passed to the Sandbox API": the sandbox serves a fixed sample set only | Expected sandbox limitation; real companies need production |
| 7 | Compare the Probe42 platform PDF for Pinnacle with the API model | Current data | The platform report printed 5 Nov 2026 had been probed 18 Aug 2025; eight sections empty and one statement wrong. Cause: no update requested after the FY25 filings | Led to the Annexure C realignment of the tool |
| 8 | Realign the tool to Annexure C (Data Status first, update-basedata with 1-minute polling, comprehensive update with the ~2-hour wait, Cancelled handling, `/entities` search) | Script follows the published workflow | Implemented and verified against a mock of the spec: fresh entity = 3 calls; stale entity = base update then comprehensive update with async resume on the next run; never-probed entity = update then fetch; in-active entity = Cancelled then END | Met on mock; production verification pending |
| 9 | Godrej by CIN on **production**, base mode | datastatus 200 | 403 on the first call | Not met; production not enabled for this key or IP |
| 10 | Godrej by name on production (`/entities`) | A CIN back | 403 | Not testable while production is blocked |
| 11 | Godrej on sandbox with `--report --report-type both` | PDF and Excel reports | Both downloaded: `U28993MH1932PLC001828_report.pdf` and `U28993MH1932PLC001828_report.xlsx` | Met |

## 3. What worked

- Authentication by `x-api-key` plus `x-api-version: 1.3` and the IP allowlist, on sandbox.
- `GET .../datastatus`, `GET .../base-details`, `GET .../comprehensive-details` for a sandbox sample CIN.
- Reports API: `GET .../reports?type=pdf|xls&client_name=&unit=INR` returns `application/octet-stream`; both formats saved.
- Incorporation documents: `GET .../reference-document?type=AoA|MoA|CoI`.
- MCA reference documents: `GET .../get-reference-document-by-id?doc-id=...` after the parameter-name fix.
- The error catalogue in the spec: 403, 404 variants, 422 changed CIN, 424 PAN mapping, 429 credits.

## 4. What did not work, and why

| Item | Observation | Cause | Who resolves |
|------|-------------|-------|--------------|
| Production access | 403 on `probe_pro` for a plain datastatus call by CIN | Key not activated for production, or allowlist not applied to production | Probe42 |
| Name search | Path confirmed as `/entities` only from the workflow diagram; query parameter not in the spec bundle | Specification not supplied | Probe42, once production is open the tool tries `filters` and `name` styles and records which one works |
| Document download parameter | Spec says `doc_id`, API requires `doc-id` | Spec defect | Fixed in tool |
| Sandbox coverage | Only sample CINs served | Sandbox design | Use production for real companies |
| Data staleness on the platform report | Comprehensive data only as fresh as the last probe | Workflow discipline | Fixed in tool: datastatus decides, updates requested automatically |

## 5. Exact commands used

```bash
# environment
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
export PROBE42_API_KEY="..."
python3 probe42_company_intel.py --show-ip                       # -> 13.205.30.174 (whitelisted)

# sandbox, worked
python3 probe42_company_intel.py U28993MH1932PLC001828 --env sandbox --mode base -v
python3 probe42_company_intel.py U28993MH1932PLC001828 --env sandbox --report --inc-docs AoA,MoA,CoI --documents 5 -o out/godrej_full.json
python3 probe42_company_intel.py U28993MH1932PLC001828 --env sandbox --report --report-type both -o out/godrej.json -v

# sandbox, limitation
python3 probe42_company_intel.py U46909TZ2023PTC029215 --env sandbox --auto-update -o out/pinnacle.json -v   # 404 sandbox sample set

# production, blocked
python3 probe42_company_intel.py U28993MH1932PLC001828 --env production --mode base -o out/godrej_base.json -v            # 403
python3 probe42_company_intel.py "GODREJ AND BOYCE MANUFACTURING COMPANY LIMITED" --env production --mode base -v        # 403
```

## 6. Asks to Probe42

1. Enable production (`probe_pro` and `probe_reports`) for the API key and confirm that the whitelisted IP 13.205.30.174 applies to production.
2. Share the Search Entities specification: query parameter name, response fields, limits.
3. Share the detailed-financials specification referenced in the document endpoints.
4. Confirm credit consumption per endpoint (comprehensive-details, update, reports) and a quote for the expected monthly volume.

## 7. Next steps on our side

1. When production is enabled: run the CIN data-status check, then the name search, then the full Godrej run, and attach the `_report.md` files produced by the tool.
2. Run Pinnacle on production to exercise the two-hour comprehensive update end to end (first run exits 3, second run resumes).
3. Fix the freshness thresholds for credit decisions in `endpoints.json` (defaults 30 days base, 90 days comprehensive).
