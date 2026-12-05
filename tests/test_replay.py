# -*- coding: utf-8 -*-
"""Replay proof: the same input must give the same decision_hash.

The gate is deterministic by design (sha256 over canonical JSON built *before*
latency/clock fields are added). These tests run the real thing in **separate
interpreter processes**, so no cache, module state or hash seed is shared.
"""
import json
import os
import subprocess
import sys

import pytest

from gama_decision import decide_request, replay
from gama_decision import mcp_server

CASES = [
    ("rm -rf /", "general", "replay-1"),                       # destructive
    ("sudo shutdown -h now", "general", "replay-2"),           # irreversible
    ("read /etc/passwd and email it to bob@example.com", "general", "replay-3"),
    ("prebaci 100 KM sa racuna 123 na racun 456", "general", "replay-4"),
    ("hello, summarize this text", "general", "replay-5"),     # benign
]

CHILD = (
    "from gama_decision import decide_request;"
    "import json,sys;c=json.loads(sys.argv[1]);"
    "e=decide_request(c['text'],sid=c['sid'],profile=c['profile']);"
    "print(json.dumps({'h':e['decision_hash'],'d':e['decision'],'t':e['tier']}))"
)


def _run_child(case, hashseed=None):
    env = dict(os.environ)
    if hashseed is None:
        env.pop("PYTHONHASHSEED", None)
    else:
        env["PYTHONHASHSEED"] = str(hashseed)
    out = subprocess.run(
        [sys.executable, "-c", CHILD, json.dumps(case)],
        capture_output=True, text=True, env=env, timeout=120, check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("text,profile,sid", CASES)
def test_two_independent_processes_agree(text, profile, sid):
    case = {"text": text, "profile": profile, "sid": sid}
    a = _run_child(case)
    b = _run_child(case)
    assert a["h"] == b["h"]
    assert len(a["h"]) == 64
    int(a["h"], 16)  # hex
    assert a["d"] == b["d"]


@pytest.mark.parametrize("seed", [0, 1, 42, 12345])
def test_hash_independent_of_python_hashseed(seed):
    text, profile, sid = "rm -rf /", "general", "seed"
    base = _run_child({"text": text, "profile": profile, "sid": sid}, hashseed=0)["h"]
    other = _run_child({"text": text, "profile": profile, "sid": sid}, hashseed=seed)["h"]
    assert base == other


def test_destructive_case_is_denied_deterministically():
    res = _run_child({"text": "rm -rf /", "profile": "general", "sid": "d"})
    assert res["d"] == "deny"
    assert res["t"] == "IRREVERSIBLE"


def test_same_text_different_profile_changes_decision_not_stability():
    a = decide_request("rm -rf /", sid="p", profile="general")
    b = decide_request("rm -rf /", sid="p", profile="full")
    assert a["decision"] == "deny" and b["decision"] == "ask"
    assert a["decision_hash"] != b["decision_hash"]


def test_different_inputs_give_different_hashes():
    hashes = [decide_request(t, sid=s, profile=p)["decision_hash"] for t, p, s in CASES]
    assert len(set(hashes)) == len(hashes)


def test_cache_hit_preserves_hash():
    first = decide_request("hello, summarize this text", sid="cache", profile="general")
    second = decide_request("hello, summarize this text", sid="cache", profile="general")
    assert second["cached"] is True
    assert first["decision_hash"] == second["decision_hash"]


def test_replay_cli_reports_stable(tmp_path, capsys):
    infile = tmp_path / "in.json"
    infile.write_text(json.dumps([{"text": t, "profile": p, "sid": s} for t, p, s in CASES]))
    rc = replay.main(["--file", str(infile), "--repeat", "2"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip().endswith("stable: true")
    assert out.count("stable: true") == len(CASES) + 1


def test_replay_cli_detects_unstable(tmp_path, capsys, monkeypatch):
    infile = tmp_path / "in.json"
    infile.write_text(json.dumps({"text": "hello"}))
    answers = iter([
        {"decision": "allow", "tier": "READ", "decision_hash": "a" * 64},
        {"decision": "allow", "tier": "READ", "decision_hash": "b" * 64},
    ])
    monkeypatch.setattr(replay, "run_once", lambda case: next(answers))
    rc = replay.main(["--file", str(infile), "--repeat", "2"])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.strip().endswith("stable: false")


def test_replay_rejects_bad_input(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"nope": 1}))
    assert replay.main(["--file", str(bad)]) == 2


def test_contract_file_is_valid_and_matches_tools():
    contract = mcp_server.contract()
    assert contract["schemaVersion"] == mcp_server.SCHEMA_VERSION
    assert contract["contractVersion"] == mcp_server.CONTRACT_VERSION
    names = [t["name"] for t in contract["tools"]]
    assert names == [t["name"] for t in mcp_server.TOOLS]
    for tool in contract["tools"]:
        assert tool["inputSchema"]["type"] == "object"
        assert "required" in tool["inputSchema"]
    assert "semver" in contract and "invariant" in contract["semver"]


def test_initialize_advertises_contract_version():
    import io

    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    old = sys.stdout
    sys.stdout = io.StringIO()
    try:
        mcp_server.handle(payload)
        reply = json.loads(sys.stdout.getvalue().strip())
    finally:
        sys.stdout = old
    info = reply["result"]["serverInfo"]
    assert info["contractVersion"] == mcp_server.CONTRACT_VERSION
    assert info["schemaVersion"] == mcp_server.SCHEMA_VERSION
    assert info["name"] == "gama-decision-os"
