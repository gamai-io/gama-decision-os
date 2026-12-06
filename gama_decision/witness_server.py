"""A public witness endpoint: it signs the hash you send and keeps a log.

    POST /witness  {"receipt_hash": "<64 hex>"}         -> one witness entry
    POST /witness  {"envelope": {...gamai.receipt/1...}} -> verifies, then signs
    GET  /log?limit=50                                   -> recent hashes and times
    GET  /health                                         -> key id, count, uptime

What it does not do: it does not vouch for the content, only that this hash existed at
this time under this key. That is the whole claim, and it is the one an auditor can check
later with the public key.

Run it with a key file and a log path:

    python3 -m gama_decision.witness_server --key /etc/gama/witness.key \
        --log /var/log/gama/witness.jsonl --port 8790
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .witness import (countersign, envelope_hash, generate_key, load_key,
                      verify_witnesses)

HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_BODY = 64 * 1024
RATE_LIMIT = 60  # requests per minute per address
START = time.time()


class State:
    def __init__(self, key_path: str, log_path: str, identity: str, public_key: str, key_id: str,
                 pq_key_path: Optional[str] = None):
        self.key_path = key_path
        self.log_path = log_path
        self.identity = identity
        self.public_key = public_key
        self.key_id = key_id
        self.pq_key_path = pq_key_path
        self.count = 0
        self._lock = threading.Lock()
        self._hits: Dict[str, list] = {}

    def allowed(self, addr: str) -> bool:
        now = time.time()
        with self._lock:
            hits = [t for t in self._hits.get(addr, []) if now - t < 60]
            if len(hits) >= RATE_LIMIT:
                self._hits[addr] = hits
                return False
            hits.append(now)
            self._hits[addr] = hits
            return True

    def append(self, record: Dict[str, Any]) -> None:
        with self._lock:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            self.count += 1

    def recent(self, limit: int) -> list:
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, encoding="utf-8") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
        return rows[-limit:]


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        server_version = "gama-witness/1"

        def _send(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):  # keep the journal quiet
            return

        def _read_body(self):
            """Content-Length or chunked (proxies use chunked for POST)."""
            te = (self.headers.get("transfer-encoding") or "").lower()
            if "chunked" in te:
                chunks, total = [], 0
                while True:
                    line = self.rfile.readline(1024).strip()
                    try:
                        size = int(line.split(b";")[0], 16)
                    except ValueError:
                        return None
                    if size == 0:
                        self.rfile.readline(1024)
                        break
                    total += size
                    if total > MAX_BODY:
                        return None
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline(1024)
                return b"".join(chunks)
            try:
                length = int(self.headers.get("content-length") or 0)
            except ValueError:
                return None
            if length <= 0 or length > MAX_BODY:
                return None
            return self.rfile.read(length)

        def do_GET(self):
            if self.path.startswith("/health"):
                self._send(200, {"ok": True, "key_id": state.key_id, "witnessed": state.count,
                                 "uptime_s": round(time.time() - START), "identity": state.identity,
                                 "alg": "ed25519+ml-dsa-65" if state.pq_key_path else "ed25519"})
                return
            if self.path.startswith("/log"):
                limit = 50
                m = re.search(r"limit=(\d+)", self.path)
                if m:
                    limit = max(1, min(500, int(m.group(1))))
                self._send(200, {"ok": True, "entries": state.recent(limit)})
                return
            self._send(404, {"ok": False, "err": "not_found"})

        def do_POST(self):
            if not self.path.startswith("/witness"):
                self._send(404, {"ok": False, "err": "not_found"})
                return
            addr = self.client_address[0]
            if not state.allowed(addr):
                self._send(429, {"ok": False, "err": "rate_limited"})
                return
            body = self._read_body()
            if body is None:
                self._send(400, {"ok": False, "err": "bad_length"})
                return
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                self._send(400, {"ok": False, "err": "bad_json"})
                return

            env = payload.get("envelope")
            # "digest" and "hash" are what people reach for first; accept them so a
            # documented one-liner is not a 400.
            digest = (payload.get("receipt_hash") or payload.get("digest")
                      or payload.get("hash"))
            if env is not None:
                if not isinstance(env, dict) or env.get("schema") != "gamai.receipt/1":
                    self._send(400, {"ok": False, "err": "not_an_envelope"})
                    return
                if not verify_witnesses(env) or envelope_hash(env) != env.get("receipt_hash"):
                    self._send(400, {"ok": False, "err": "envelope_invalid"})
                    return
                digest = env["receipt_hash"]
            if not isinstance(digest, str) or not HEX64.match(digest):
                self._send(400, {"ok": False, "err": "bad_hash"})
                return

            entry = countersign({"schema": "gamai.receipt/1", "receipt_hash": digest,
                                 "subject": {}, "hashes": {}, "issuer": {}},
                                state.key_path, state.identity,
                                pq_key_path=state.pq_key_path)["witnesses"][-1]
            record = {"receipt_hash": digest, "key_id": state.key_id,
                      "identity": state.identity, "at": entry["at"]}
            state.append(record)
            self._send(200, {"ok": True, "witness": entry, "receipt_hash": digest})

    return Handler


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="gama-witness")
    ap.add_argument("--key", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--identity", default="gama-witness")
    ap.add_argument("--generate-key", action="store_true")
    ap.add_argument("--pq-key", help="ML-DSA-65 private key; adds a PQ signature to every witness")
    a = ap.parse_args(argv)
    if a.generate_key and not os.path.exists(a.key):
        info = generate_key(a.key)
        print(json.dumps(info))
    key = load_key(a.key)
    from cryptography.hazmat.primitives import serialization
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    import base64, hashlib
    state = State(a.key, a.log, a.identity, base64.b64encode(pub).decode(),
                  hashlib.sha256(pub).hexdigest()[:16], pq_key_path=a.pq_key)
    srv = ThreadingHTTPServer((a.bind, a.port), make_handler(state))
    print(json.dumps({"ok": True, "listening": "%s:%d" % (a.bind, a.port),
                      "key_id": state.key_id}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
