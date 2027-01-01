"""Unit tests for the info subcommand."""

import argparse
import logging
from unittest.mock import MagicMock

from nbcli.commands.info import InfoSubCommand


def test_detailed_info_masks_mixed_case_secret_env_names(capsys, monkeypatch):
    """Secret suffixes are masked even when the env var name is mixed case."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = InfoSubCommand(subparsers)
    command.args = parser.parse_args(["info", "--detailed"])
    command.netbox = MagicMock(name="netbox")
    command.netbox.version = "4.5.0"
    command.logger = logging.getLogger("nbcli.test")
    monkeypatch.setenv("NBCLI_pynetbox_token", "super-secret-value")

    command.run()

    out = capsys.readouterr().out
    assert "super-secret-value" not in out
    assert "NBCLI_pynetbox_token: ***" in out


def test_unknown_model_is_command_failure():
    """A specifically requested but unsupported model is invalid input."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = InfoSubCommand(subparsers)
    command.args = parser.parse_args(["info", "--models", "no-such-model"])
    command.netbox = MagicMock(name="netbox")
    command.netbox.nbcli.rm.get.return_value = None
    command.logger = logging.getLogger("nbcli.test")

    try:
        command.run()
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("unknown model unexpectedly succeeded")
