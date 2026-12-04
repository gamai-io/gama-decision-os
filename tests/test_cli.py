# -*- coding: utf-8 -*-
"""Tests for the `gama-decision` console entry point."""
import importlib

from gama_decision import __version__, cli


def test_version_flag(capsys):
    assert cli.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert __version__ in out


def test_help_lists_every_command(capsys):
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    for name in cli.COMMANDS:
        assert name in out


def test_no_arguments_prints_usage_and_fails(capsys):
    assert cli.main([]) == 2
    assert "Usage:" in capsys.readouterr().out


def test_unknown_command_is_an_error(capsys):
    assert cli.main(["nope"]) == 2
    err = capsys.readouterr().err
    assert "unknown command" in err


def test_mcda_runs_through_the_dispatcher(capsys):
    assert cli.main(["mcda", "example"]) == 0
    assert "Decision:" in capsys.readouterr().out


def test_every_command_target_is_importable_and_callable():
    for name, (_, dotted, style) in cli.COMMANDS.items():
        module = importlib.import_module(dotted)
        if style in ("argv", "sysargv"):
            assert callable(getattr(module, "main", None)), name
