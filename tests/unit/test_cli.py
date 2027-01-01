"""Unit tests for nbcli."""

import argparse
import importlib
import logging
import sys

import pytest

import nbcli.cli
from nbcli.commands.search import SearchSubCommand
from nbcli.core.extend import load_extensions


def test_package_import():
    """Smoke test that the package imports cleanly."""
    assert nbcli.cli.main is not None


def test_search_subcommand_has_json_flag():
    """The search subcommand parser should accept --json."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    option_strings = [
        option
        for action in command.parser._actions
        for option in action.option_strings
    ]
    assert "--json" in option_strings


def test_search_subcommand_has_limit_option():
    """The search subcommand parser should accept --limit."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    option_strings = [
        option
        for action in command.parser._actions
        for option in action.option_strings
    ]
    assert "--limit" in option_strings


def test_load_extensions_restores_bytecode_flag_when_debug_reraises(tmp_path, monkeypatch):
    """A failing extension import must not leak sys.dont_write_bytecode=True."""
    module_name = "nbcli_failing_extension_test"
    tmp_path.joinpath(module_name + ".py").write_text("raise RuntimeError('boom')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path / "nbcli-home"))
    importlib.invalidate_caches()
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(nbcli.logger, "level", logging.DEBUG)

    with pytest.raises(RuntimeError, match="boom"):
        load_extensions()

    assert sys.dont_write_bytecode is False
    sys.modules.pop(module_name, None)


def test_decode_delim_keeps_unterminated_backslash_literal():
    """A single backslash is a valid delimiter, not a fatal unicode escape."""
    from nbcli.commands.base import decode_delim

    assert decode_delim("\\") == "\\"
    assert decode_delim("\\t") == "\t"
