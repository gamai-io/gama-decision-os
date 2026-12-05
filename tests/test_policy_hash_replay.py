#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Policy binding (policy_hash/bound_hash) and log replay tests."""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gama_decision import cli
from gama_decision.decision_l0 import decide_request
from gama_decision.decision_log import (
    canonical_json,
    entry_hash,
    log_decision,
    replay_log,
    verify_log,
)
from gama_decision.policy import (
    bound_hash,
    compute_policy_hash,
    evaluate_with_policy,
    load_policy,
    parse_policy,
)
from gama_decision.policy_cli import main as policy_main

PUBLISHED_HASH = "914e147333c4d931b361e92103cd524035db66f1c7a77291cd602b17c0a900df"

POLICY = """\
version: 1
rules:
  - id: ask-payments
    match: {tool: payments.send, amount_gt: 1000}
    decision: ask
    reason: "large payment needs approval"
default: allow
"""

POLICY_JSON = json.dumps({
    "version": 1,
    "rules": [
        {
            "id": "ask-payments",
            "match": {"tool": "payments.send", "amount_gt": 1000},
            "decision": "ask",
            "reason": "large payment needs approval",
        }
    ],
    "default": "allow",
})


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# policy_hash
# ---------------------------------------------------------------------------
def test_policy_hash_is_stable_sha256():
    first = parse_policy(POLICY)
    second = parse_policy(POLICY)
    assert first.policy_hash == second.policy_hash
    assert len(first.policy_hash) == 64
    int(first.policy_hash, 16)
    assert first.policy_hash == compute_policy_hash(json.loads(POLICY_JSON))


def test_policy_hash_same_for_yaml_and_json():
    from_yaml = parse_policy(POLICY)
    from_json = parse_policy(POLICY_JSON)
    assert from_yaml.policy_hash == from_json.policy_hash


def test_policy_hash_ignores_comments_and_whitespace():
    commented = (
        "# deployment policy\n"
        "version: 1\n"
        "\n"
        "rules:\n"
        "  - id: ask-payments   # approval gate\n"
        "    match: {tool: payments.send, amount_gt: 1000}\n"
        "    decision: ask\n"
        "    reason: \"large payment needs approval\"\n"
        "default: allow\n"
    )
    assert parse_policy(commented).policy_hash == parse_policy(POLICY).policy_hash


def test_policy_hash_changes_when_a_rule_changes():
    changed = POLICY.replace("amount_gt: 1000", "amount_gt: 2000")
    assert parse_policy(POLICY).policy_hash != parse_policy(changed).policy_hash


# ---------------------------------------------------------------------------
# bound_hash / evaluate_with_policy
# ---------------------------------------------------------------------------
def test_bound_hash_formula():
    dh = "a" * 64
    ph = "b" * 64
    assert bound_hash(dh, ph) == hashlib.sha256(("%s:%s" % (dh, ph)).encode()).hexdigest()
    assert bound_hash(None, ph) is None
    assert bound_hash(dh, None) is None


def test_evaluate_with_policy_returns_policy_and_bound_hash():
    policy = parse_policy(POLICY)
    result = evaluate_with_policy("payments.send", {"amount": 5000}, {}, policy)
    assert result["policy_hash"] == policy.policy_hash
    assert result["bound_hash"] == hashlib.sha256(
        ("%s:%s" % (result["decision_hash"], policy.policy_hash)).encode()
    ).hexdigest()
    assert result["decision_hash"] == result["l0_decision_hash"]


def test_changed_rule_moves_bound_hash_but_not_decision_hash():
    args = {"amount": 5000}
    a = evaluate_with_policy("payments.send", args, {}, parse_policy(POLICY))
    b = evaluate_with_policy(
        "payments.send", args, {}, parse_policy(POLICY.replace("1000", "2000"))
    )
    assert a["decision_hash"] == b["decision_hash"]
    assert a["policy_hash"] != b["policy_hash"]
    assert a["bound_hash"] != b["bound_hash"]


def test_decision_hash_without_policy_is_published_hash():
    result = evaluate_with_policy("shell", {"cmd": "rm -rf /"}, {}, None)
    assert result["policy_hash"] is None
    assert result["bound_hash"] is None
    assert decide_request("rm -rf /")["decision_hash"] == PUBLISHED_HASH
    assert result["decision_hash"] != PUBLISHED_HASH  # tool gate hash, not request hash


# ---------------------------------------------------------------------------
# policy hash CLI
# ---------------------------------------------------------------------------
def test_policy_hash_cli_prints_hash_and_rule_count(tmp_path, capsys):
    path = _write(tmp_path, "p.yaml", POLICY)
    assert policy_main(["hash", path]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"policy_hash": parse_policy(POLICY).policy_hash, "rules": 1}


def test_policy_hash_cli_rejects_broken_file(tmp_path, capsys):
    path = _write(tmp_path, "bad.yaml", "version: 1\nrules: [\n")
    assert policy_main(["hash", path]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------------------
# log_decision: policy binding + text handling
# ---------------------------------------------------------------------------
def _log(tmp_path, name, text, **kwargs):
    env = decide_request(text)
    return log_decision(env, tool="chat", path=str(tmp_path / name), **kwargs)


def test_log_records_policy_and_bound_hash(tmp_path):
    path = str(tmp_path / "a.jsonl")
    env = evaluate_with_policy("fs.read", {"path": "/tmp/x"}, {}, parse_policy(POLICY))
    record = log_decision(env, tool="fs.read", path=path)
    assert record["policy_hash"] == env["policy_hash"]
    assert record["bound_hash"] == env["bound_hash"]
    assert record["bound_hash"] == _sha("%s:%s" % (record["decision_hash"], record["policy_hash"]))
    assert verify_log(path)["ok"]


def test_store_text_default_false_keeps_text_off_disk(tmp_path):
    path = str(tmp_path / "b.jsonl")
    secret = "obrisi /tmp/TOPSECRET-ABC"
    record = _log(tmp_path, "b.jsonl", secret, replay_input=secret)
    assert record["text_sha256"] == _sha(secret)
    assert "text" not in record
    raw = open(path, encoding="utf-8").read()
    assert "TOPSECRET" not in raw


def test_store_text_true_writes_replayable_text(tmp_path):
    path = str(tmp_path / "c.jsonl")
    text = "rm -rf /"
    record = _log(tmp_path, "c.jsonl", text, replay_input=text, store_text=True)
    assert record["text"] == text
    assert record["text_sha256"] == _sha(text)
    assert verify_log(path)["ok"]


# ---------------------------------------------------------------------------
# replay_log
# ---------------------------------------------------------------------------
TEXTS = ["rm -rf /", "hello, summarize this text", "ls -la /tmp", "posalji mail", "select 1"]


def _clean_log(tmp_path, name="r.jsonl"):
    for text in TEXTS:
        _log(tmp_path, name, text, replay_input=text, store_text=True)
    return str(tmp_path / name)


def test_replay_five_entries_all_reproduce(tmp_path):
    path = _clean_log(tmp_path)
    report = replay_log(path)
    assert report["checked"] == 5
    assert report["diverged"] == 0
    assert report["skipped"] == 0
    assert report["first_divergence"] is None
    assert report["chain_ok"] is True


def test_replay_detects_manually_changed_entry(tmp_path):
    path = _clean_log(tmp_path)
    lines = open(path, encoding="utf-8").read().splitlines()
    entry = json.loads(lines[2])
    entry["decision"] = "allow" if entry["decision"] != "allow" else "deny"
    entry.pop("hash")
    entry["hash"] = entry_hash(entry)
    lines[2] = canonical_json(entry)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    report = replay_log(path)
    assert report["diverged"] == 1
    assert report["checked"] == 5
    assert report["first_divergence"]["line"] == 3
    assert "decision" in report["first_divergence"]["reasons"]


def test_replay_counts_entries_without_text_as_skipped(tmp_path):
    path = _clean_log(tmp_path, "mix.jsonl")
    env = decide_request("no text stored")
    log_decision(env, tool="chat", path=path)  # no replay_input -> no text
    report = replay_log(path)
    assert report["skipped"] == 1
    assert report["checked"] == 5
    assert report["diverged"] == 0


def test_replay_accepts_explicit_replay_input_field(tmp_path):
    path = _write(
        tmp_path,
        "manual.jsonl",
        canonical_json({"decision": "deny", "decision_hash": PUBLISHED_HASH, "replay_input": "rm -rf /"})
        + "\n",
    )
    report = replay_log(path)
    assert report["checked"] == 1
    assert report["diverged"] == 0


def test_replay_with_policy_matches_and_detects_other_policy(tmp_path):
    policy_path = _write(tmp_path, "p.yaml", POLICY)
    policy = load_policy(policy_path)
    log_path = str(tmp_path / "pol.jsonl")
    env = decide_request("plati 5000")
    log_decision(
        env,
        tool="chat",
        path=log_path,
        policy_hash=policy.policy_hash,
        replay_input="plati 5000",
        store_text=True,
    )
    ok = replay_log(log_path, policy=policy_path)
    assert ok["diverged"] == 0 and ok["checked"] == 1

    other = _write(tmp_path, "other.yaml", POLICY.replace("1000", "999999"))
    bad = replay_log(log_path, policy=other)
    assert bad["diverged"] == 1
    assert "policy_hash" in bad["first_divergence"]["reasons"]


def test_replay_skips_tool_gate_entries_with_text(tmp_path):
    log_path = str(tmp_path / "gate.jsonl")
    env = evaluate_with_policy("payments.send", {"amount": 5000}, {}, parse_policy(POLICY))
    log_decision(env, tool="payments.send", path=log_path, replay_input="plati 5000", store_text=True)
    report = replay_log(log_path)
    assert report["skipped"] == 1
    assert report["checked"] == 0
    assert report["diverged"] == 0


# ---------------------------------------------------------------------------
# replay CLI
# ---------------------------------------------------------------------------
def test_log_replay_cli_clean_log_exits_zero(tmp_path, capsys):
    path = _clean_log(tmp_path)
    assert cli.main(["log", "replay", path]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["checked"] == 5 and out["diverged"] == 0


def test_log_replay_cli_diverged_log_exits_one(tmp_path, capsys):
    path = _clean_log(tmp_path)
    lines = open(path, encoding="utf-8").read().splitlines()
    entry = json.loads(lines[0])
    entry["decision_hash"] = "0" * 64
    entry.pop("hash")
    entry["hash"] = entry_hash(entry)
    lines[0] = canonical_json(entry)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    assert cli.main(["log", "replay", path]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["diverged"] >= 1
    assert out["first_divergence"] is not None
