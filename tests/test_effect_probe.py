"""The probe reads what changed, not what the action returned."""
import os
import sqlite3

from gama_decision.effect_probe import (ChainProbe, FileProbe, SQLiteProbe,
                                        run_probed, verify_receipt)


def test_change_inside_mandate_is_within(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    probe = FileProbe(roots=[str(out)])
    r = run_probed(probe, lambda: (out / "a.txt").write_text("hi"), {"paths": [str(out)]})
    assert r["within"] is True and r["changes"] == 1


def test_write_outside_mandate_is_caught(tmp_path):
    out, other = tmp_path / "out", tmp_path / "other"
    out.mkdir(); other.mkdir()
    probe = FileProbe(roots=[str(tmp_path)], allowed_prefixes=[str(out)])
    r = run_probed(probe, lambda: (other / "leak.txt").write_text("x"), {"paths": [str(out)]})
    assert r["within"] is False
    assert any("outside_mandate" in v for v in r["violations"])


def test_declared_read_but_written_is_caught(tmp_path):
    out = tmp_path / "out"; out.mkdir()
    probe = FileProbe(roots=[str(out)])
    r = run_probed(probe, lambda: (out / "x").write_text("changed"), {"paths": [], "max_changes": 0})
    assert r["within"] is False


def test_coverage_is_reported(tmp_path):
    out = tmp_path / "out"; out.mkdir(); (out / "a").write_text("1")
    probe = FileProbe(roots=[str(out)])
    r = run_probed(probe, lambda: None, {"paths": [str(out)]})
    assert r["coverage"]["files"] == 1 and r["coverage"]["truncated"] is False


def test_max_changes_limit(tmp_path):
    out = tmp_path / "out"; out.mkdir()
    probe = FileProbe(roots=[str(out)])
    def action():
        for i in range(3):
            (out / ("f%d" % i)).write_text("x")
    r = run_probed(probe, action, {"paths": [str(out)], "max_changes": 2})
    assert r["within"] is False and any("too_many_changes" in v for v in r["violations"])


def test_action_error_still_diffs(tmp_path):
    out = tmp_path / "out"; out.mkdir()
    probe = FileProbe(roots=[str(out)])
    def action():
        (out / "partial").write_text("x")
        raise RuntimeError("boom")
    r = run_probed(probe, action, {"paths": [str(out)]})
    assert r["error"].startswith("RuntimeError") and r["changes"] == 1


def test_sqlite_row_change_is_detected(tmp_path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db); con.execute("CREATE TABLE t (id INTEGER)"); con.commit(); con.close()
    probe = SQLiteProbe(str(db), ["t"])
    def action():
        c = sqlite3.connect(db); c.execute("INSERT INTO t VALUES (1)"); c.commit(); c.close()
    r = run_probed(probe, action, {"tables": ["t"], "max_rows_changed": 5})
    assert r["within"] is True and r["changes"] == 1


def test_sqlite_table_outside_mandate_is_caught(tmp_path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (id INTEGER)"); con.execute("CREATE TABLE secret (id INTEGER)")
    con.commit(); con.close()
    probe = SQLiteProbe(str(db), ["t", "secret"])
    def action():
        c = sqlite3.connect(db); c.execute("INSERT INTO secret VALUES (1)"); c.commit(); c.close()
    r = run_probed(probe, action, {"tables": ["t"]})
    assert r["within"] is False


def test_chain_probe_requires_all_within(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    chain = ChainProbe([FileProbe([str(a)]), FileProbe([str(b)])])
    r = run_probed(chain, lambda: (b / "x").write_text("1"), {"paths": [str(a)]})
    assert r["within"] is False


def test_receipt_verifies_and_tamper_fails(tmp_path):
    out = tmp_path / "out"; out.mkdir()
    r = run_probed(FileProbe([str(out)]), lambda: (out / "a").write_text("x"), {"paths": [str(out)]})
    assert verify_receipt(r) is True
    r["within"] = False
    assert verify_receipt(r) is False
