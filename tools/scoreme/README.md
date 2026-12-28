# ScoreMe MCA report fetcher

Client for ScoreMe's **MCA API Gateway** (technical specification v1.2, 28 Dec 2026). ScoreMe is a
report-generation service: you search a company, obtain a reference id, wait while the report is
generated, then download it as PDF, Excel and JSON, optionally with a zip of the raw MCA documents.

## Setup

```bash
cd tools/scoreme
python3 -m pip install -r requirements.txt          # or reuse the probe42 virtualenv
export SCOREME_CLIENT_ID="..."                     # from ScoreMe; sandbox and production values differ
export SCOREME_CLIENT_SECRET="..."
export SCOREME_ENV=sandbox                          # quality-da.scoreme.in; production = da.scoreme.in
```

No IP allowlist is involved. Every call carries `clientId`, `clientSecret` and `Content-Type: application/json`
headers; a wrong pair returns HTTP 412 (gateway) or `EIC028` (application).

## Usage

```bash
python3 scoreme_mca_intel.py --list-endpoints
python3 scoreme_mca_intel.py U28993MH1932PLC001828 --search-only -o out/godrej.json -v   # step 1 only, no report cost
python3 scoreme_mca_intel.py U28993MH1932PLC001828 -o out/godrej.json -v                 # search -> reference id -> poll -> PDF + XLSX + JSON
python3 scoreme_mca_intel.py "GODREJ AND BOYCE" --raw -o out/godrej.json                 # by name, also the raw MCA documents zip
python3 scoreme_mca_intel.py U28993MH1932PLC001828 --wait-mode async -o out/godrej.json  # exit 3 while generating; re-run to resume
python3 scoreme_mca_intel.py --reference-id f4b5eb... -o out/x.json                      # fetch a report you already have an id for
python3 scoreme_mca_intel.py --download-url "https://quality-da.scoreme.in/mca/external/s3filedownload?file=<ref>/<name>.xlsx" -o out/x.json   # fetch presigned links directly
```

Outputs next to the JSON: `<stem>_files/<CIN>_MCA_Report.pdf|.xlsx|.json` (and `_MCA_raw.zip` with `--raw`),
plus `<stem>_report.html` and `<stem>_report.md` with the flow taken, every call, timestamps, response codes and files.

Exit codes: `0` ok · `1` no record / unable to process · `2` credentials · `3` still generating, re-run to resume ·
`4` reference id could not be created (see below).

## The call sequence

| step | URL | notes |
|---|---|---|
| 1 | `GET /mca/external/companySearch?value=<CIN \| name \| LLPIN \| FCRN \| FLLPIN>` | returns `[{cinLlpin, companyName, lastViewed}]`; exact CIN or name match preferred |
| 2 | **create reference id** | **not in the specification.** The script uses `--reference-id`, a `referenceId` found in the search response, a saved state file, or tries the candidates in `endpoints.json` → `initiate_candidates`. Ask support@scoreme.in for the real endpoint and put it first in that list |
| 3 | `GET /mca/external/getcompanyreport?referenceId=` | `RNP020` still processing (poll every 30 s), `ELT160` taking longer (poll every 120 s), `SRC001` with `pdfUrl/excelUrl/jsonUrl` ready, `EUP007`/`ENR029` stop |
| 4 | download `pdfUrl`, `excelUrl`, `jsonUrl` | presigned `s3filedownload` links; saved as `.pdf`, `.xlsx`, `.json` |
| 5 | `GET /mca/external/getrawdata?referenceId=` | `--raw`; zip of the raw MCA filings |

Polling defaults (`endpoints.json` → `workflow`): 30 s, 120 s after `ELT160`, up to 30 minutes.

## Webhook

ScoreMe can POST the same `{pdfUrl, excelUrl, jsonUrl, referenceId, responseCode, responseMessage}` payload to a
URL of ours when a report is ready. `scoreme_webhook_receiver.py` is a minimal receiver that stores each payload
under `webhooks/<referenceId>.json` and downloads the three files:

```bash
python3 scoreme_webhook_receiver.py --port 8089 --dir webhooks/     # expose behind HTTPS and register the URL with ScoreMe
```

## Response codes handled

`SRC001` success · `RNP020` in process · `ELT160` taking longer · `EUP007` no record / unable to process ·
`ENR029` no record · `EIC028` wrong credentials · `EPI022` payload incorrect · `EBF017` blank input · HTTP `412` headers rejected.

## Verified on the sandbox (28 Dec 2026)

- `companySearch` by CIN returns `{cinLlpin, companyName, lastViewed}` with `SRC001`.
- `getcompanyreport` serves only reports created under your own account: the specification's sample reference id answers `ENR029`.
- The presigned `s3filedownload` links accept the client headers and return `application/octet-stream`; the specification's sample files (PDF 306 KB, Excel 164 KB, JSON 102 KB for Zenith Drugs Limited) download directly.
- `/mca/external/companyReportRequest` exists (HTTP 406 for every shape tried so far); the four guessed creation endpoints return 404.

## What the report contains (from the sandbox sample, Zenith Drugs Limited)

JSON `companyInformationReport` with 26 blocks: snapshot (overview, NIC activity, HSN products), summaryOfCharges,
detailsOfCharges (rate, tenor, facility, property), sameAddress, detailsOfInstruments, balanceSheet and
profitAndLossStatement (3 years, standalone + consolidated, INR lakhs as strings), ratioAnalysis (34 ratios in 6 groups),
NBFC variants, legalSummary (counts by forum, year, status, severity), shareholdingPattern (equity and preference),
directorDetails (signatories, remuneration, changes), otherDrectorships, auditorDetails, auditorReport (26 CARO categories),
detailsOfPenaltiesImposed, creditRatingsDetails, relatedCompanies (with MCA flags), relatedDirectors (disqualification flags),
relatedPartyTransaction, otherRelatedTransaction, appendix1 (remuneration by year), appendix3 (satisfied charges).
Excel mirrors these in 28 sheets; the PDF is the same content formatted (67 pages). Not included: cash flow, GST, EPFO,
MSME, case-level litigation. Note: the PDF's charges statistics page did not reconcile with the JSON tables in the sample.

## Open points with ScoreMe

1. The endpoint that creates a reference id for a CIN (not in the document).
2. Whether the presigned download links require the client headers (the script sends them; harmless if not).
3. Report generation time and credit cost per report; whether `lastViewed` means a cached report can be re-fetched free.
4. Registration of our webhook URL for the sandbox.
