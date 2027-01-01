"""Unit tests for the search subcommand."""

import argparse
import json
import logging
import types
from unittest.mock import MagicMock

from pynetbox.core.query import Request, RequestError
from pynetbox.core.response import Record, RecordSet

from nbcli.commands.search import SearchSubCommand


def test_search_default_limit_matches_filter_default():
    """Without a configured value, search uses the documented default of 50."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    command.args = parser.parse_args(["search", "term"])
    command.netbox = MagicMock(name="netbox")
    command.netbox.threading = False
    command.netbox.nbcli.conf = types.SimpleNamespace(nbcli={})
    command.logger = logging.getLogger("nbcli.test")
    command.search_model = lambda obj_type: {"obj_type": obj_type, "records": [], "result_str": ""}

    command.run()

    assert command.search_limit == 50


def _request_error():
    response = MagicMock(name="response")
    response.status_code = 500
    response.reason = "Server Error"
    response.url = "http://netbox.example/api/dcim/devices/"
    response.text = "error"
    response.request.body = None
    response.json.side_effect = ValueError("not json")
    return RequestError(response)


def test_count_failure_does_not_discard_search_results():
    """A failure in the supplementary count query must not hide found records."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    command.args = parser.parse_args(["search", "device", "term"])
    command.netbox = MagicMock(name="netbox")
    command.logger = logging.getLogger("nbcli.test")
    command.netbox.nbcli.rm.get.return_value.model = "dcim.devices"
    command.search_limit = 50
    command.nbprint = lambda records, string=False: "rendered"

    endpoint = command.netbox.dcim.devices
    request = Request(
        filters={"q": "term"},
        base="http://netbox.example/api/dcim/devices/",
        token="token",
        http_session=MagicMock(),
    )
    request.get = MagicMock(return_value=iter([{"id": 1, "name": "device-1"}]))
    endpoint.filter.return_value = RecordSet(endpoint, request)
    endpoint.count.side_effect = _request_error()

    result = command.search_model("device")

    assert len(result["records"]) == 1
    assert "rendered" in result["result_str"]


def test_explicit_object_type_search_error_is_command_failure():
    """A primary API failure for an explicitly requested type must not become empty success."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    command.args = parser.parse_args(["search", "device", "term"])
    command.netbox = MagicMock(name="netbox")
    command.netbox.threading = False
    command.netbox.nbcli.conf = types.SimpleNamespace(nbcli={})
    command.logger = logging.getLogger("nbcli.test")
    command.netbox.nbcli.rm.get.return_value.model = "dcim.devices"
    endpoint = command.netbox.dcim.devices
    endpoint.filter.side_effect = _request_error()

    try:
        command.run()
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("explicit endpoint failure unexpectedly succeeded")


def test_keyboard_interrupt_exits_nonzero(monkeypatch):
    """An interrupted command did not complete successfully and must not return 0."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    args = parser.parse_args(["search", "term"])
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: MagicMock(name="netbox"))

    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(command, "run", interrupted)

    try:
        command._pre_run_(args)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("interrupt did not terminate the command")


def test_search_json_emits_read_envelope(monkeypatch, capsys):
    """search --json returns typed records with per-model result metadata."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    args = parser.parse_args(["search", "device", "web", "--json"])
    netbox = MagicMock(name="netbox")
    netbox.threading = False
    netbox.nbcli.conf = types.SimpleNamespace(nbcli={"filter_limit": 0})
    netbox.nbcli.rm.get.return_value.model = "dcim.devices"
    netbox.nbcli.rm.get.return_value.literal = ()
    netbox.dcim.devices.filter.return_value = [
        Record({"id": 3, "name": "web-1"}, None, None)
    ]
    netbox.dcim.devices.count.return_value = 1
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)

    command._pre_run_(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "search"
    assert payload["data"]["count"] == 1
    assert payload["data"]["types"] == [
        {
            "model": "device",
            "count": 1,
            "returned": 1,
            "limit": None,
            "truncated": False,
            "error": None,
            "error_type": None,
        }
    ]
    assert payload["data"]["results"][0]["name"] == "web-1"
    assert payload["data"]["results"][0]["_nbcli_type"] == "device"


def test_search_unknown_type_json_exits_invalid_input(monkeypatch, capsys):
    """An explicitly requested unknown search type is structured invalid input."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    args = parser.parse_args(["search", "not-a-model", "web", "--json"])
    netbox = MagicMock(name="netbox")
    netbox.threading = False
    netbox.nbcli.conf = types.SimpleNamespace(nbcli={})
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)

    try:
        command._pre_run_(args)
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("unknown search type unexpectedly succeeded")

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"][0]["type"] == "invalid_input"
    assert payload["errors"][0]["exit_code"] == 2
    assert payload["data"]["types"][0]["error_type"] == "invalid_input"
