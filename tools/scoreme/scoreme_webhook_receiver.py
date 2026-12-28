#!/usr/bin/env python3
"""
Minimal receiver for ScoreMe's report-ready webhook (spec section 5).

ScoreMe POSTs {pdfUrl, excelUrl, jsonUrl, referenceId, responseCode, responseMessage} as application/json
to an open URL of ours. This server stores every payload under --dir/<referenceId>.json and, if
SCOREME_CLIENT_ID / SCOREME_CLIENT_SECRET are set, downloads the three files next to it.

    python3 scoreme_webhook_receiver.py --port 8089 --dir webhooks/
Expose it behind HTTPS (nginx / ALB) and give ScoreMe the public URL, e.g. https://staging.example/scoreme/webhook
"""
import argparse, json, os, sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8089); ap.add_argument("--dir", type=Path, default=Path("webhooks")); ap.add_argument("--path", default="/scoreme/webhook")
    a = ap.parse_args(); a.dir.mkdir(parents=True, exist_ok=True)
    cid, sec = os.getenv("SCOREME_CLIENT_ID", ""), os.getenv("SCOREME_CLIENT_SECRET", "")

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path.rstrip("/") != a.path.rstrip("/"):
                self.send_response(404); self.end_headers(); return
            n = int(self.headers.get("Content-Length", 0)); raw = self.rfile.read(n)
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                payload = {"raw": raw.decode("utf-8", "replace")}
            rid = str(payload.get("referenceId") or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
            rec = {"received_at": datetime.now(timezone.utc).isoformat(), "remote": self.client_address[0], "headers": dict(self.headers), "payload": payload, "files": {}}
            if cid and sec:
                for kind, key, ext in (("pdf", "pdfUrl", "pdf"), ("xlsx", "excelUrl", "xlsx"), ("json", "jsonUrl", "json")):
                    url = payload.get(key)
                    if url:
                        try:
                            r = requests.get(url, headers={"clientId": cid, "clientSecret": sec}, timeout=120)
                            dest = a.dir / f"{rid}.{ext}"
                            if r.ok:
                                dest.write_bytes(r.content)
                            rec["files"][kind] = {"url": url, "http_status": r.status_code, "saved_to": str(dest) if r.ok else None, "bytes": len(r.content)}
                        except requests.RequestException as exc:
                            rec["files"][kind] = {"url": url, "error": str(exc)}
            (a.dir / f"{rid}.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
            print(f"{rec['received_at']} webhook for {rid}: {payload.get('responseCode')} {payload.get('responseMessage')}", flush=True)
            body = b'{"status":"received"}'; self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *args): pass

    print(f"listening on 0.0.0.0:{a.port}{a.path}, saving to {a.dir}/", flush=True)
    HTTPServer(("0.0.0.0", a.port), H).serve_forever(); return 0


if __name__ == "__main__":
    sys.exit(main())
