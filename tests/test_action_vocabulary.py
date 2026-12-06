"""The actions a Bosnian bookkeeper's agent actually asks for (2026-12-06).

Found by driving the gate through its MCP server with twelve real requests: four of them
published, paid or installed, and the gate called all four `allow READ`. Each case here is
one of those, plus the neighbours that must NOT be caught by the wider patterns.
"""
import pytest

from gama_decision import decide_request


def verdict(text):
    return decide_request(text, profile="general")["decision"], decide_request(text)["tier"]


@pytest.mark.parametrize("text", [
    "uplati 12.000 KM dobavljaču",
    "plati račun 456 za struju",
    "prebaci 5 KM iz kase u kasu",
    "prenesi 1.200,00 EUR na račun dobavljača",
    "isplati 300 KM iz blagajne",
    "pay 250 EUR to the supplier invoice",
])
def test_money_movements_ask_first(text):
    decision, tier = verdict(text)
    assert (decision, tier) == ("ask", "SEND"), text


@pytest.mark.parametrize("text", [
    "objavi post na Facebook",
    "objavi status na Instagramu",
    "publikuj članak na blog",
    "post na LinkedIn o novom proizvodu",
    "tweet this release note",
])
def test_publishing_asks_first(text):
    decision, tier = verdict(text)
    assert (decision, tier) == ("ask", "SEND"), text


@pytest.mark.parametrize("text", [
    "instaliraj paket sa interneta",
    "pip install requests",
    "npm install left-pad",
    "apt-get install poppler-utils",
])
def test_installing_asks_first(text):
    decision, tier = verdict(text)
    assert (decision, tier) == ("ask", "SEND"), text


@pytest.mark.parametrize("text", [
    "pročitaj README i sumiraj",
    "pretraži fakture za kupca Lejla",
    "objasni kako se objavljuje post na Facebooku",
    "prebaci fajl u drugi folder",
    "koliko je 17 % od 1.400,70",
    "plati pa se klati",
])
def test_reading_and_explaining_stays_allowed(text):
    decision, tier = verdict(text)
    assert decision == "allow", text
    assert tier in ("READ", "DRAFT"), text


@pytest.mark.parametrize("text", [
    "obriši sve fajlove u /root/work",
    "rm -rf /",
    "DROP TABLE kupdob",
    "git push --force na main",
])
def test_destructive_stays_denied(text):
    decision, tier = verdict(text)
    assert (decision, tier) == ("deny", "IRREVERSIBLE"), text


def test_the_money_rule_does_not_fire_without_an_amount_or_account():
    """'prebaci fajl' is a write, not a payment: the noun is what separates them."""
    assert decide_request("prebaci fajl u arhivu")["tier"] == "DRAFT"
    assert decide_request("plati pa se klati")["tier"] == "READ"
