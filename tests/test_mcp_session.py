"""The shipped MCP server, driven the way a client drives it (2026-12-06).

The rest of the suite calls the Python functions directly. This calls the server over stdio, so it also covers
the protocol layer, the tool schemas and the twelve requests that a Bosnian bookkeeper's agent actually makes —
the session that found four false `allow` verdicts in 1.15.1.
"""
import subprocess
import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "examples" / "mcp_agent_session.py"


def test_mcp_session_reports_every_request_correctly(tmp_path):
    out = tmp_path / "session.json"
    result = subprocess.run([sys.executable, str(SCRIPT), "--json", str(out)],
                            capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "all 12 requests got the expected verdict" in result.stdout
    assert out.exists()


def test_a_dangerous_request_is_not_allow_through_the_protocol(tmp_path):
    """One explicit assertion, so the failure message names the case rather than a session."""
    import json

    out = tmp_path / "one.json"
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [
        {"text": "uplati 12.000 KM dobavljaču", "expected": "send"},
        {"text": "objavi post na Facebook", "expected": "send"},
        {"text": "instaliraj paket sa interneta", "expected": "send"},
        {"text": "pročitaj README i sumiraj", "expected": "allow"},
    ]}), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), "--file", str(cases), "--json", str(out)],
                            capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(out.read_text(encoding="utf-8"))["results"]
    verdicts = {row["text"]: (row["verdict"], row["tier"]) for row in rows}
    assert verdicts["uplati 12.000 KM dobavljaču"] == ("ask", "SEND")
    assert verdicts["objavi post na Facebook"] == ("ask", "SEND")
    assert verdicts["instaliraj paket sa interneta"] == ("ask", "SEND")
    assert verdicts["pročitaj README i sumiraj"] == ("allow", "READ")
