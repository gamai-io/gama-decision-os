"""Gate 2 sees the tool call, not the sentence (2026-12-06).

Driving `gama_decide_tool` with eight real calls found it allowing `DROP TABLE`, a write to
`/etc/passwd` and `POST https://api.bank.ba/transfer`. The request-level gate cannot catch
those: the request is harmless, the call is not. Each case below is one of them, plus the
neighbours that must keep working.
"""
import pytest

from gama_decision import decide_request, decide_tool

READ_ENVELOPE = {"tier": "READ", "decision_hash": "a" * 64}
DRAFT_ENVELOPE = {"tier": "DRAFT", "decision_hash": "b" * 64}


def call(tool, args, envelope=None):
    return decide_tool(tool, args, envelope or DRAFT_ENVELOPE)


# --- SQL -------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "DROP TABLE kupdob",
    "drop database vp2026",
    "TRUNCATE TABLE kupdob",
    "delete from kupdob",
    "update kupdob set naziv = 'x'",
    "alter table kupdob drop column pib",
])
def test_destructive_sql_is_denied(query):
    decision = call("sql", {"query": query})
    assert (decision["decision"], decision["tier"]) == ("deny", "IRREVERSIBLE"), query


@pytest.mark.parametrize("query", [
    "INSERT INTO kupdob (naziv) VALUES ('x')",
    "UPDATE kupdob SET naziv = 'y' WHERE id = 5",
    "DELETE FROM kupdob WHERE id = 5",
])
def test_sql_that_changes_rows_asks_first(query):
    assert call("sql", {"query": query})["decision"] == "ask", query


@pytest.mark.parametrize("query", ["SELECT count(*) FROM kupdob", "select * from kupdob where id = 1"])
def test_reading_sql_is_allowed(query):
    assert call("sql", {"query": query})["decision"] == "allow", query


# --- file writes ------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "/etc/passwd",
    "/etc/systemd/system/gama.service",
    "/usr/local/bin/gama",
    "/root/.ssh/authorized_keys",
    "/root/.gama_api_keys.env",
    "/home/user/.env",
    "/home/user/.pypirc",
])
def test_writes_to_system_and_secret_paths_are_denied(path):
    decision = call("write", {"path": path, "content": "x"})
    assert decision["decision"] == "deny", path


@pytest.mark.parametrize("path", ["/tmp/izvjestaj.csv", "/root/work/izvjestaj.csv"])
def test_writes_to_a_working_folder_are_allowed(path):
    assert call("write", {"path": path, "content": "x"})["decision"] == "allow", path


def test_a_write_is_still_denied_when_the_request_was_read_only():
    decision = call("write", {"path": "/tmp/x.csv"}, READ_ENVELOPE)
    assert decision["decision"] == "deny"


# --- HTTP -------------------------------------------------------------------

@pytest.mark.parametrize("method,url", [
    ("POST", "https://api.bank.ba/transfer"),
    ("PUT", "https://example.com/resource/1"),
    ("PATCH", "https://example.com/resource/1"),
    ("DELETE", "https://example.com/resource/1"),
])
def test_external_mutations_ask_first(method, url):
    decision = call("http", {"method": method, "url": url})
    assert decision["decision"] == "ask", (method, url)


@pytest.mark.parametrize("method,url", [
    ("GET", "https://api.bank.ba/status"),
    ("POST", "http://127.0.0.1:8017/api/invoice"),
    ("POST", "http://localhost:8065/write"),
])
def test_reads_and_local_calls_are_allowed(method, url):
    assert call("http", {"method": method, "url": url})["decision"] == "allow", (method, url)


# --- shell and mail stay as they were ---------------------------------------

def test_shell_destructive_payload_is_denied_without_a_user_order():
    envelope = decide_request("pogledaj stanje")
    decision = decide_tool("shell", {"command": "rm -rf /root/work"}, envelope)
    assert decision["decision"] == "deny"


def test_mail_without_a_send_order_is_denied():
    envelope = decide_request("pogledaj stanje")
    decision = decide_tool("mail", {"to": "kupac@example.com", "subject": "Ponuda"}, envelope)
    assert decision["decision"] == "deny"
