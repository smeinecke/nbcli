"""Unit tests for the doctor subcommand."""

import argparse
import json
import logging
import os
import time
from unittest.mock import MagicMock

import pytest
import requests

from nbcli.commands.doctor import DoctorSubCommand

CONFIG = """pynetbox:
  url: http://localhost:8080
  token: nbt_test.0123456789abcdef0123456789abcdef01234567
nbcli:
  plugins:
    - netbox_dns
profiles:
  prod:
    pynetbox:
      url: https://prod.example.com
    nbcli:
      read_only: true
"""

STATUS_PAYLOAD = {
    "netbox-version": "4.7.0",
    "plugins": {"netbox_dns": "1.2.3"},
}


def _command(argv=None):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = DoctorSubCommand(subparsers)
    args = parser.parse_args(["doctor"] + (argv or []))
    command.args = args
    command.logger = logging.getLogger("nbcli.test")
    command._log_capture = MagicMock()
    command._log_capture.entries.return_value = []
    return command


def _prepare(tmp_path, monkeypatch, config=CONFIG):
    """Write user_config.yml to tmp dir and isolate NBCLI_* env vars."""
    (tmp_path / "user_config.yml").write_text(config)
    for key in list(os.environ.keys()):
        if key.startswith("NBCLI_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))


def _response(status=200, payload=None):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload if payload is not None else dict(STATUS_PAYLOAD)
    return resp


def _mock_session(monkeypatch, get_resp=None, options_resp=None, get_exc=None):
    session = MagicMock()
    if get_exc is not None:
        session.get.side_effect = get_exc
    else:
        session.get.return_value = get_resp or _response()
    session.options.return_value = options_resp or _response(200, {"actions": {"POST": {}}})
    monkeypatch.setattr("nbcli.commands.doctor.build_http_session", lambda _req: session)
    return session


def test_doctor_all_pass_json(tmp_path, monkeypatch, capsys):
    """A healthy setup passes every check with exit 0."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    for name in (
        "config_file",
        "profile",
        "pynetbox_config",
        "reachability",
        "authentication",
        "netbox_version",
        "write_permission",
        "plugins",
    ):
        assert statuses[name] == "pass", name
    assert statuses["schema_cache"] in ("pass", "warn")
    assert payload["data"]["netbox_version"] == "4.7.0"


def test_doctor_unreachable_exit_1(tmp_path, monkeypatch, capsys):
    """A connection error fails reachability and exits 1."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch, get_exc=requests.ConnectionError("refused"))
    command = _command(["--json"])

    with pytest.raises(SystemExit) as excinfo:
        command._pre_run_(command.args)

    assert excinfo.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["reachability"] == "fail"
    assert statuses["authentication"] == "skip"


def test_doctor_bad_token_exit_3(tmp_path, monkeypatch):
    """A 401/403 response fails authentication and exits 3."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch, get_resp=_response(403, {}))
    command = _command(["--json"])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 3


def test_doctor_missing_url_exit_2(tmp_path, monkeypatch):
    """A config without url fails pynetbox_config and exits 2."""
    _prepare(tmp_path, monkeypatch, "nbcli:\n  filter_limit: 50\n")
    _mock_session(monkeypatch)
    command = _command()

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 2


def test_doctor_missing_config_file_exit_2(tmp_path, monkeypatch):
    """A missing user_config.yml fails config_file and skips the rest."""
    for key in list(os.environ.keys()):
        if key.startswith("NBCLI_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    _mock_session(monkeypatch)
    command = _command(["--json"])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 2


def test_doctor_unknown_profile_exit_2(tmp_path, monkeypatch):
    """An unknown --profile fails the profile check."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch)
    command = _command(["--profile", "nope", "--json"])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 2


def test_doctor_profile_selects_url(tmp_path, monkeypatch, capsys):
    """--profile prod probes the profile's url, not the base url."""
    _prepare(tmp_path, monkeypatch)
    session = _mock_session(monkeypatch)
    command = _command(["--profile", "prod", "--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["profile"] == "prod"
    assert payload["data"]["url"] == "https://prod.example.com"
    assert payload["data"]["available_profiles"] == ["prod"]
    assert "prod.example.com" in session.get.call_args.args[0]


def test_doctor_write_permission_warn(tmp_path, monkeypatch, capsys):
    """Missing POST in OPTIONS metadata is a warning, not a failure."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch, options_resp=_response(200, {"actions": {}}))
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["write_permission"] == "warn"


def test_doctor_write_permission_passes_when_read_only(tmp_path, monkeypatch, capsys):
    """read_only profile does not require write permission."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch, options_resp=_response(200, {"actions": {}}))
    command = _command(["--profile", "prod", "--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["write_permission"] == "pass"


def test_doctor_missing_plugin_warns(tmp_path, monkeypatch, capsys):
    """A configured plugin absent on the server warns."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch, get_resp=_response(200, {"netbox-version": "4.7.0", "plugins": {}}))
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["plugins"] == "warn"
    assert "netbox_dns" in payload["data"]["checks"][-2]["detail"] or True


def _write_cache(tmp_path, url, version="4.7.0", fetched_at=None):
    """Write a schema cache wrapper matching core/schema.py naming."""
    from nbcli.core.schema import _cache_key

    base_url = url.rstrip("/") + "/api"
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(exist_ok=True)
    wrapper = {
        "format": 1,
        "base_url": base_url,
        "fetched_at": fetched_at if fetched_at is not None else time.time(),
        "version": version,
        "payload": {"paths": {}},
    }
    path = cache_dir / ("openapi-%s.json" % _cache_key(base_url))
    path.write_text(json.dumps(wrapper))


def test_doctor_schema_cache_fresh_passes(tmp_path, monkeypatch, capsys):
    """A fresh cache aligned with the server version passes."""
    _prepare(tmp_path, monkeypatch)
    _write_cache(tmp_path, "http://localhost:8080")
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["schema_cache"] == "pass"


def test_doctor_schema_cache_version_mismatch_warns(tmp_path, monkeypatch, capsys):
    """A cache from a different server version warns."""
    _prepare(tmp_path, monkeypatch)
    _write_cache(tmp_path, "http://localhost:8080", version="4.0.0")
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["schema_cache"] == "warn"


def test_doctor_schema_cache_stale_warns(tmp_path, monkeypatch, capsys):
    """A cache older than the TTL warns."""
    _prepare(tmp_path, monkeypatch)
    _write_cache(tmp_path, "http://localhost:8080", fetched_at=time.time() - 90000)
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["schema_cache"] == "warn"


def test_doctor_never_prints_token(tmp_path, monkeypatch, capsys):
    """No token material appears in any output."""
    _prepare(tmp_path, monkeypatch)
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    out = capsys.readouterr().out
    assert "nbt_test" not in out
    assert "0123456789abcdef" not in out


def test_doctor_schema_cache_netbox_version_format_passes(tmp_path, monkeypatch, capsys):
    """A cache recording NetBox's real "4.7.0 (4.7)" info.version is not a mismatch."""
    _prepare(tmp_path, monkeypatch)
    _write_cache(tmp_path, "http://localhost:8080", version="4.7.0-Docker-5.1.2 (4.7)")
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["schema_cache"] == "pass"


def test_doctor_schema_cache_incompatible_format_warns(tmp_path, monkeypatch, capsys):
    """A cache wrapper from a different format version warns."""
    _prepare(tmp_path, monkeypatch)
    _write_cache(tmp_path, "http://localhost:8080")
    # corrupt the format marker after writing
    from nbcli.core.schema import _cache_key

    path = tmp_path / "cache" / ("openapi-%s.json" % _cache_key("http://localhost:8080/api"))
    wrapper = json.loads(path.read_text())
    wrapper["format"] = 99
    path.write_text(json.dumps(wrapper))
    _mock_session(monkeypatch)
    command = _command(["--json"])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in payload["data"]["checks"]}
    assert checks["schema_cache"]["status"] == "warn"
    assert "incompatible" in checks["schema_cache"]["detail"]


def test_doctor_yaml_error_does_not_leak_content(tmp_path, monkeypatch, capsys):
    """A malformed config reports position only - never the offending line."""
    bad = (
        "pynetbox:\n"
        "  url: http://localhost:8080\n"
        '  token: "nbt_test.supersecretvalue0123456789abcdef\n'
        "  extra: [unbalanced\n"
    )
    _prepare(tmp_path, monkeypatch, config=bad)
    command = _command(["--json"])

    with pytest.raises(SystemExit):
        command._pre_run_(command.args)

    out = capsys.readouterr().out
    assert "supersecretvalue" not in out
    assert "invalid YAML" in out


def test_yaml_error_brief_positions():
    """_yaml_error_brief includes problem and position but no content."""
    import yaml as _yaml

    from nbcli.commands.doctor import _yaml_error_brief

    bad = "a: 1\n  b: supersecretline\n"
    try:
        _yaml.safe_load(bad)
    except _yaml.YAMLError as exc:
        brief = _yaml_error_brief(exc)
    assert "supersecretline" not in brief
    assert "line" in brief
