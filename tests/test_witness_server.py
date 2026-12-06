"""The witness endpoint signs a hash and logs it; it never vouches for content."""
import base64
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from gama_decision.witness import generate_key
from gama_decision.witness_server import State, make_handler


@pytest.fixture()
def server(tmp_path):
    key = tmp_path / "w.key"
    info = generate_key(str(key))
    log = tmp_path / "w.jsonl"
    state = State(str(key), str(log), "test-witness", info["public_key"], info["key_id"])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", state, info
    srv.shutdown()


def _post(base, payload):
    req = urllib.request.Request(base + "/witness", data=json.dumps(payload).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return r.status, json.load(r)


def test_health(server):
    base, _, info = server
    code, body = _get(base, "/health")
    assert code == 200 and body["ok"] and body["key_id"] == info["key_id"]


def test_sign_hash(server):
    base, state, info = server
    digest = "a" * 64
    code, body = _post(base, {"receipt_hash": digest})
    assert code == 200 and body["witness"]["key_id"] == info["key_id"]
    assert state.count == 1


def test_witness_signature_verifies(server):
    base, _, info = server
    code, body = _post(base, {"receipt_hash": "b" * 64})
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(info["public_key"]))
    pub.verify(base64.b64decode(body["witness"]["sig"]), body["receipt_hash"].encode())


def test_bad_hash_rejected(server):
    base, _, _ = server
    code, body = _post(base, {"receipt_hash": "not-a-hash"})
    assert code == 400 and body["err"] == "bad_hash"


def test_log_lists_entries(server):
    base, _, _ = server
    _post(base, {"receipt_hash": "c" * 64})
    code, body = _get(base, "/log?limit=10")
    assert code == 200 and body["entries"][-1]["receipt_hash"] == "c" * 64


def test_unknown_path_404(server):
    base, _, _ = server
    try:
        _get(base, "/nope")
    except urllib.error.HTTPError as e:
        assert e.code == 404
        return
    raise AssertionError("expected 404")


def test_chunked_post_is_accepted(server):
    """Proxies (Cloudflare) may send chunked bodies without Content-Length."""
    import http.client
    base, _, _ = server
    host_port = base.replace("http://", "")
    conn = http.client.HTTPConnection(host_port, timeout=10)
    body = json.dumps({"receipt_hash": "d" * 64}).encode()
    conn.putrequest("POST", "/witness")
    conn.putheader("content-type", "application/json")
    conn.putheader("transfer-encoding", "chunked")
    conn.endheaders()
    conn.send(b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
    resp = conn.getresponse()
    data = json.loads(resp.read())
    assert resp.status == 200 and data["ok"] is True


def test_pq_witness_server(tmp_path):
    from gama_decision.witness import generate_pq_key, generate_key
    key = tmp_path / "w.key"
    info = generate_key(str(key))
    generate_pq_key(str(tmp_path / "w.pq"))
    log = tmp_path / "w.jsonl"
    state = State(str(key), str(log), "pq-witness", info["public_key"], info["key_id"],
                  pq_key_path=str(tmp_path / "w.pq"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        code, body = _post(base, {"receipt_hash": "9" * 64})
        assert code == 200 and body["witness"]["alg"] == "ed25519+ml-dsa-65"
        code, health = _get(base, "/health")
        assert health["alg"] == "ed25519+ml-dsa-65"
    finally:
        srv.shutdown()

def test_digest_and_hash_are_accepted_as_aliases(server):
    """A caller who writes "digest" or "hash" gets a signature, not a 400."""
    base, _, _ = server
    d = "e" * 64
    for field in ("digest", "hash"):
        code, body = _post(base, {field: d})
        assert code == 200 and body["ok"] is True and body["receipt_hash"] == d
