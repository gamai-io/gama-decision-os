"""The version the code reports must match the version in pyproject.toml."""
import pathlib
import re

import gama_decision


def test_code_version_matches_pyproject():
    text = pathlib.Path(__file__).resolve().parents[1].joinpath("pyproject.toml").read_text(encoding="utf-8")
    declared = re.search(r'^version = "([^"]+)"', text, re.M).group(1)
    assert gama_decision.__version__ == declared
