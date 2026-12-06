# -*- coding: utf-8 -*-
"""A claimed level must survive the evidence check (2026-12-06).

The ladder is easy to claim and hard to prove. These tests pin the rule that makes it useful: a rung counts
only when its evidence files and its named tests exist, and the verified level stops at the first gap.
"""
import json
import pathlib

import pytest

from gama_decision import maturity

FAKE_SRC = """
import requests

def ask_llm(prompt):
    return requests.post("http://127.0.0.1:11434/v1/chat/completions", json={"prompt": prompt})

def decide_tool(tool, args, ctx):
    return {"decision": "deny"}

def verify_evidence(envelope, tool, result):
    return {"receipt_hash": "x" * 64}
"""


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "code.py").write_text(FAKE_SRC, encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_gate.py").write_text("def test_a_deny_is_refused():\n    assert True\n", encoding="utf-8")
    return tmp_path


def manifest_dir(root, claimed, levels, name="evidence.json"):
    path = pathlib.Path(root) / name
    path.write_text(json.dumps({"claimed": claimed, "levels": levels}), encoding="utf-8")
    return path


def test_without_a_manifest_the_result_is_a_candidate_not_a_claim(repo):
    report = maturity.assess(repo, None)
    assert report["claimed"] is None
    assert report["ok"] is True
    assert report["candidate"].startswith("L")


def test_a_claim_with_present_evidence_is_verified(repo):
    path = manifest_dir(repo, "L1", [{"level": "L1", "evidence": ["code.py"], "tests": ["test_a_deny_is_refused"]}])
    report = maturity.assess(repo, maturity.load_manifest(path))
    assert report["verified"] == "L1"
    assert report["unproven"] == []
    assert report["ok"] is True


def test_a_claim_with_a_missing_file_is_unproven(repo):
    path = manifest_dir(repo, "L1", [{"level": "L1", "evidence": ["nema.py"], "tests": []}])
    report = maturity.assess(repo, maturity.load_manifest(path))
    assert report["unproven"][0]["missing_files"] == ["nema.py"]
    assert report["ok"] is False


def test_a_claim_with_a_missing_test_is_unproven(repo):
    path = manifest_dir(repo, "L1", [{"level": "L1", "evidence": ["code.py"], "tests": ["test_nope"]}])
    report = maturity.assess(repo, maturity.load_manifest(path))
    assert report["unproven"][0]["missing_tests"] == ["test_nope"]


def test_the_verified_level_stops_at_the_first_gap(repo):
    # the fixture's code supports L3 (model + gate + receipt), so a gap at L3 must not yield L5
    levels = [
        {"level": "L1", "evidence": ["code.py"], "tests": []},
        {"level": "L2", "evidence": ["code.py"], "tests": []},
        {"level": "L3", "evidence": ["nema.py"], "tests": []},
    ]
    path = manifest_dir(repo, "L5", levels)
    report = maturity.assess(repo, maturity.load_manifest(path))
    assert report["verified"] in ("L1", "L2")
    assert report["verified"] != "L5"
    assert report["ok"] is False


def test_an_unknown_level_is_rejected(repo):
    path = manifest_dir(repo, "L9", [{"level": "L9", "evidence": [], "tests": []}])
    with pytest.raises(maturity.ManifestError):
        maturity.load_manifest(path)


def test_a_broken_manifest_is_an_error_not_a_crash(tmp_path):
    path = tmp_path / "evidence.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(maturity.ManifestError):
        maturity.load_manifest(path)


def test_the_cli_exits_two_for_an_unproven_claim(repo, capsys):
    manifest_dir(repo, "L3", [{"level": "L3", "evidence": ["nema.py"], "tests": []}])
    code = maturity.main([str(repo)])
    assert code == 2
    assert "FAIL" in capsys.readouterr().out


def test_the_cli_exits_zero_without_a_manifest(repo):
    assert maturity.main([str(repo)]) == 0


def test_this_repository_proves_what_it_claims():
    root = pathlib.Path(__file__).resolve().parents[1]
    report = maturity.assess(root, maturity.load_manifest(root / "evidence.json"))
    assert report["claimed"] == report["verified"]
    assert report["unproven"] == []
