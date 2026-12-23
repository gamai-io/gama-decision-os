"""Two witnesses, or the receipt is not witnessed (2026-12-06).

An envelope with an empty witness list used to verify: the loop had nothing to check, so
"witnessed" meant "nobody checked". These tests pin the count, the distinctness and the
backwards-compatible default of one.
"""
import pytest

from gama_decision.witness import countersign, envelope_hash, generate_key, verify_witnesses


@pytest.fixture()
def envelope(tmp_path):
    env = {"schema": "gamai.receipt/1", "subject": {"invoice": "22/11"},
           "hashes": {"file": "b" * 64}, "issuer": {"agent": "test"}}
    env["receipt_hash"] = envelope_hash(env)
    return env


def keys(tmp_path, count):
    return [generate_key(str(tmp_path / ("k%d" % i))) for i in range(count)]


def test_an_envelope_nobody_witnessed_does_not_verify(envelope):
    assert verify_witnesses(envelope) is False


def test_one_witness_satisfies_the_default_and_not_two(envelope, tmp_path):
    key = generate_key(str(tmp_path / "k0"))
    countersign(envelope, key["private_key"], "witness-a")
    assert verify_witnesses(envelope) is True
    assert verify_witnesses(envelope, min_witnesses=2) is False


def test_two_distinct_witnesses_satisfy_min_two(envelope, tmp_path):
    keys(tmp_path, 2)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    countersign(envelope, str(tmp_path / "k1"), "witness-b")
    assert verify_witnesses(envelope, min_witnesses=2) is True


def test_the_same_key_twice_is_one_witness_not_two(envelope, tmp_path):
    keys(tmp_path, 2)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    countersign(envelope, str(tmp_path / "k0"), "witness-b")
    assert verify_witnesses(envelope, min_witnesses=2) is False
    assert verify_witnesses(envelope, min_witnesses=2, require_distinct_identities=False) is True


def test_a_tampered_signature_fails_whatever_the_count(envelope, tmp_path):
    keys(tmp_path, 2)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    countersign(envelope, str(tmp_path / "k1"), "witness-b")
    envelope["witnesses"][0]["sig"] = envelope["witnesses"][1]["sig"]
    assert verify_witnesses(envelope, min_witnesses=2) is False


def test_a_changed_payload_fails_even_with_two_valid_signatures(envelope, tmp_path):
    keys(tmp_path, 2)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    countersign(envelope, str(tmp_path / "k1"), "witness-b")
    envelope["subject"]["invoice"] = "23/11"
    assert verify_witnesses(envelope, min_witnesses=2) is False


# --- verifying a bare digest, and two real servers -------------------------------------------

def test_a_bare_digest_verifies_against_the_witnesses_that_signed_it(tmp_path):
    from gama_decision.witness import verify_witnesses_for_digest

    env = {"schema": "gamai.receipt/1", "subject": {}, "hashes": {}, "issuer": {}}
    env["receipt_hash"] = envelope_hash(env)
    generate_key(str(tmp_path / "k0"))
    countersign(env, str(tmp_path / "k0"), "witness-a")
    assert verify_witnesses_for_digest(env["receipt_hash"], env["witnesses"]) is True
    assert verify_witnesses_for_digest(env["receipt_hash"], []) is False
    assert verify_witnesses_for_digest("0" * 64, env["witnesses"]) is False


def test_collect_records_a_failure_instead_of_guessing(tmp_path):
    import importlib.util
    import pathlib

    spec = importlib.util.spec_from_file_location(
        "dual_witness", pathlib.Path(__file__).resolve().parents[1] / "examples" / "dual_witness.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def broken(url, payload, timeout=10.0):
        raise OSError("connection refused")

    report = module.collect({"receipt_hash": "a" * 64}, ["http://127.0.0.1:1/witness"], post=broken)
    assert report["answers"] == []
    assert report["failures"][0]["url"] == "http://127.0.0.1:1/witness"


def test_two_real_servers_counter_sign_one_hash(tmp_path):
    """The whole path: two independent keys, two HTTP endpoints, one hash, two signatures that verify."""
    import importlib.util
    import json as _json
    import pathlib
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from gama_decision.witness import verify_witnesses_for_digest
    from gama_decision.witness_server import State, make_handler

    spec = importlib.util.spec_from_file_location(
        "dual_witness_real", pathlib.Path(__file__).resolve().parents[1] / "examples" / "dual_witness.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    servers, endpoints = [], []
    for name in ("one", "two"):
        key = tmp_path / (name + ".key")
        info = generate_key(str(key))
        state = State(str(key), str(tmp_path / (name + ".jsonl")), "witness-" + name,
                      info["public_key"], info["key_id"])
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        endpoints.append("http://127.0.0.1:%d/witness" % srv.server_address[1])

    def real_post(url, payload, timeout=10.0):
        request = urllib.request.Request(url, data=_json.dumps(payload).encode(), method="POST",
                                         headers={"content-type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return _json.loads(response.read().decode("utf-8"))

    try:
        digest = "c" * 64
        envelope = {"schema": "gamai.receipt/1", "subject": {}, "hashes": {}, "issuer": {},
                    "receipt_hash": digest}
        report = module.collect(envelope, endpoints, post=real_post)
        assert len(report["answers"]) == 2 and report["failures"] == []
        assert len({answer["key_id"] for answer in report["answers"]}) == 2
        assert verify_witnesses_for_digest(digest, envelope["witnesses"], min_witnesses=2) is True
        assert verify_witnesses_for_digest(digest, envelope["witnesses"][:1], min_witnesses=2) is False
    finally:
        for srv in servers:
            srv.shutdown()


# --- distinctness is decided on the key, not on a self-declared id (22 Dec 2026 report) -------

def test_same_key_with_a_different_key_id_is_still_one_witness(envelope, tmp_path):
    import copy

    keys(tmp_path, 1)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    second = dict(copy.deepcopy(envelope["witnesses"][0]), key_id="0" * 16)
    envelope["witnesses"].append(second)
    assert verify_witnesses(envelope, min_witnesses=2) is False
    assert verify_witnesses(envelope, min_witnesses=1) is False  # the forged key_id is itself a failure


def test_a_key_id_that_does_not_match_the_public_key_is_rejected(envelope, tmp_path):
    keys(tmp_path, 1)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    envelope["witnesses"][0]["key_id"] = "0" * 16
    assert verify_witnesses(envelope) is False
    assert verify_witnesses(envelope, require_distinct_identities=False) is True


def test_a_missing_key_id_is_still_accepted(envelope, tmp_path):
    keys(tmp_path, 1)
    countersign(envelope, str(tmp_path / "k0"), "witness-a")
    envelope["witnesses"][0]["key_id"] = None
    assert verify_witnesses(envelope) is True


# --- non-canonical Ed25519 encodings (23 Dec 2026, Konrad Gruszka on cryptography 50.0.0) ------

def test_non_canonical_ed25519_key_encodings_are_rejected():
    import base64
    from gama_decision.witness import _ed25519_pubkey_canonical

    P = 2 ** 255 - 19

    def enc(n):
        return n.to_bytes(32, "little")

    assert _ed25519_pubkey_canonical(enc(1)) is True              # y = 1, canonical
    assert _ed25519_pubkey_canonical(enc(1 + P)) is False          # y >= p
    assert _ed25519_pubkey_canonical(enc(1 | (1 << 255))) is False  # x = 0, sign bit set
    assert _ed25519_pubkey_canonical(enc(P)) is False              # y = p
    assert _ed25519_pubkey_canonical(b"short") is False
    # a real key is canonical
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    raw = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert _ed25519_pubkey_canonical(raw) is True


def test_witness_with_non_canonical_encoding_cannot_count_twice():
    import base64
    from gama_decision.witness import verify_witnesses_for_digest

    digest = "ab" * 32
    P = 2 ** 255 - 19

    def entry(n):
        return {"public_key": base64.b64encode(n.to_bytes(32, "little")).decode(),
                "sig": base64.b64encode(bytes(64)).decode()}

    # the same curve point in two encodings must not count as two witnesses
    two = [entry(1), entry(1 + P)]
    assert verify_witnesses_for_digest(digest, two, min_witnesses=2) is False
    # any non-canonical encoding is refused outright
    assert verify_witnesses_for_digest(digest, [entry(1 + P)]) is False
    assert verify_witnesses_for_digest(digest, [entry(1 | (1 << 255))]) is False
