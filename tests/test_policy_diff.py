"""Reviewing a policy change without reading two YAML files side by side (2026-12-06).

A policy can only tighten L0, but a change *between versions* can still loosen: remove an `ask`,
delete a path rule, widen a regex. The diff shows both the rule edits and the calls whose verdict
changed, and exits 2 when any call became easier to run, so CI can refuse it.
"""
import json

import pytest

from gama_decision.policy import diff_policies, parse_policy

BASE = """
version: 1
default: allow
rules:
  - id: pay-big
    match: {tool: payments.send, amount_gte: 10000}
    decision: ask
  - id: no-ssh
    match: {tool: write, path_prefix: /root/.ssh}
    decision: deny
  - id: prod-shell
    match: {tool: shell, command_regex: "rm -rf /srv/prod"}
    decision: deny
"""


def policy(rules_yaml_block):
    return parse_policy("version: 1\ndefault: allow\nrules:\n" + rules_yaml_block)


def test_removing_a_rule_that_changes_a_verdict_is_a_loosening():
    old = parse_policy(BASE)
    new = policy("""  - id: no-ssh
    match: {tool: write, path_prefix: /root/.ssh}
    decision: deny
  - id: prod-shell
    match: {tool: shell, command_regex: "rm -rf /srv/prod"}
    decision: deny
""")
    report = diff_policies(old, new)
    assert report["removed_rules"] == ["pay-big"]
    assert report["loosening"] is True
    assert [(f["tool"], f["before"], f["after"]) for f in report["loosened"]] == [("payments.send", "ask", "allow")]


def test_adding_a_rule_is_a_tightening_and_not_a_loosening():
    old = parse_policy(BASE)
    new = policy("""  - id: pay-big
    match: {tool: payments.send, amount_gte: 10000}
    decision: ask
  - id: no-ssh
    match: {tool: write, path_prefix: /root/.ssh}
    decision: deny
  - id: prod-shell
    match: {tool: shell, command_regex: "rm -rf /srv/prod"}
    decision: deny
  - id: no-etc
    match: {tool: write, path_prefix: /etc}
    decision: deny
""")
    report = diff_policies(old, new)
    assert report["added_rules"] == ["no-etc"]
    assert report["loosening"] is False
    assert any(f["tool"] == "write" and f["after"] == "deny" for f in report["tightened"])


def test_ask_downgraded_to_allow_is_caught_even_with_the_same_rule_id():
    old = parse_policy(BASE)
    new = parse_policy(BASE.replace("amount_gte: 10000}\n    decision: ask",
                                    "amount_gte: 10000}\n    decision: allow"))
    report = diff_policies(old, new)
    assert report["changed_rules"] == ["pay-big"]
    assert report["loosening"] is True


def test_identical_policies_produce_no_flips():
    report = diff_policies(parse_policy(BASE), parse_policy(BASE))
    assert report["flips"] == [] and report["loosening"] is False
    assert report["old_hash"] == report["new_hash"]


def test_custom_probes_replace_the_builtin_set():
    old = parse_policy(BASE)
    new = policy("""  - id: no-ssh
    match: {tool: write, path_prefix: /root/.ssh}
    decision: deny
""")
    report = diff_policies(old, new, probes=[("shell", {"command": "ls"})])
    assert report["probes"] == 1
    assert report["loosening"] is False          # nothing in this probe set was loosened
    assert report["flips"] == []


def test_a_removed_rule_that_no_probe_reaches_is_reported_but_not_a_flip():
    old = parse_policy(BASE)
    new = policy("""  - id: pay-big
    match: {tool: payments.send, amount_gte: 10000}
    decision: ask
  - id: no-ssh
    match: {tool: write, path_prefix: /root/.ssh}
    decision: deny
""")
    report = diff_policies(old, new)
    assert report["removed_rules"] == ["prod-shell"]
    assert report["loosening"] is False


def test_the_cli_exits_two_on_a_loosening(tmp_path, capsys):
    from gama_decision import policy_cli

    old = tmp_path / "old.yaml"
    new = tmp_path / "new.yaml"
    old.write_text(BASE, encoding="utf-8")
    new.write_text(BASE.replace("""  - id: pay-big
    match: {tool: payments.send, amount_gte: 10000}
    decision: ask
""", ""), encoding="utf-8")
    code = policy_cli.main(["diff", str(old), str(new), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 2
    assert out["loosening"] is True and out["removed_rules"] == ["pay-big"]


def test_the_cli_exits_zero_when_nothing_loosened(tmp_path, capsys):
    from gama_decision import policy_cli

    path = tmp_path / "same.yaml"
    path.write_text(BASE, encoding="utf-8")
    assert policy_cli.main(["diff", str(path), str(path)]) == 0
    assert "no probe became easier to run" in capsys.readouterr().out


def test_the_cli_reports_a_broken_file_as_json(tmp_path, capsys):
    from gama_decision import policy_cli

    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nrules: {oops\n", encoding="utf-8")
    assert policy_cli.main(["diff", str(bad), str(bad), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
