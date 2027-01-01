"""Unit tests for machine-readable output and semantic errors."""

import argparse
import json
import logging
import types
from unittest.mock import MagicMock

import pytest

from nbcli.commands.search import SearchSubCommand
from nbcli.core.errors import (
    EXIT_INVALID_INPUT,
    SchemaUnavailableError,
    exception_metadata,
)
from nbcli.core.output import LogCapture, OperationCollector, json_envelope, to_jsonable


def test_json_envelope_shape_and_jsonable():
    """The uniform envelope has the documented top-level contract."""
    collector = OperationCollector()
    obj = MagicMock()
    obj.id = 7
    collector.add("dcim.devices", "created", obj=obj, lookup="device-1")

    envelope = json_envelope(
        "create",
        data=collector.data(),
        warnings=[{"level": "WARNING", "message": "careful"}],
    )

    assert envelope["ok"] is True
    assert envelope["output_version"] == 1
    assert envelope["command"] == "create"
    assert envelope["errors"] == []
    assert envelope["data"]["summary"]["created"] == 1
    assert envelope["data"]["operations"][0]["lookup"] == "device-1"
    assert to_jsonable({"secret": "x"})["secret"] == "x"


def test_log_capture_includes_warning_but_not_critical():
    """Warnings are envelope metadata; central fatal errors remain separate."""
    capture = LogCapture()
    logger = logging.getLogger("nbcli.test-output")
    logger.addHandler(capture)
    try:
        logger.warning("watch out")
        logger.critical("fatal")
    finally:
        logger.removeHandler(capture)

    assert capture.entries() == [
        {"level": "WARNING", "logger": "nbcli.test-output", "message": "watch out"}
    ]


def test_pre_run_emits_json_error_envelope(monkeypatch, capsys):
    """Runtime command failures produce one structured JSON document."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SearchSubCommand(subparsers)
    args = parser.parse_args(["search", "term", "--json"])
    netbox = MagicMock(name="netbox")
    netbox.nbcli = types.SimpleNamespace()
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)

    def failed():
        command.logger.warning("before failure")
        command.fail(
            "bad input",
            kind="invalid_input",
            exit_code=EXIT_INVALID_INPUT,
            data={"results": []},
        )

    monkeypatch.setattr(command, "run", failed)
    with pytest.raises(SystemExit) as excinfo:
        command._pre_run_(args)

    assert excinfo.value.code == EXIT_INVALID_INPUT
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["command"] == "search"
    assert payload["data"] == {"results": []}
    assert payload["errors"][0]["type"] == "invalid_input"
    assert payload["errors"][0]["exit_code"] == EXIT_INVALID_INPUT
    assert payload["warnings"][0]["message"] == "before failure"


def test_exception_metadata_maps_schema_unavailable_to_generic_failure():
    """Schema loading failures degrade to a generic semantic command error."""
    kind, exit_code, details = exception_metadata(SchemaUnavailableError("missing"))

    assert kind == "schema_unavailable"
    assert exit_code == 1
    assert details["error"] == "missing"
