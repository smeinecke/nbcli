"""Tests for Config._load and get_session config handling."""

import os
import stat
from unittest.mock import MagicMock

import pytest
import requests

from nbcli.core.config import Config, get_session

CONFIG = """pynetbox:
  url: http://localhost:8080
  token: testtoken
"""


def _prepare(tmp_path, monkeypatch, config):
    """Write user_config.yml to tmp dir and isolate NBCLI_* env vars."""
    (tmp_path / "user_config.yml").write_text(config)
    for key in list(os.environ.keys()):
        if key.startswith("NBCLI_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))


def _session(tmp_path, monkeypatch, config):
    """Write user_config.yml to tmp dir and return a pynetbox session."""
    _prepare(tmp_path, monkeypatch, config)
    return get_session()


def test_nbcli_section_defaults_to_empty_dict(tmp_path, monkeypatch):
    """A minimal config without an 'nbcli' section must not crash callers."""
    nb = _session(tmp_path, monkeypatch, CONFIG)
    assert nb.nbcli.conf.nbcli == {}
    assert nb.nbcli.conf.nbcli.get("filter_limit", 50) == 50


def test_env_var_overrides_existing_section(tmp_path, monkeypatch):
    """NBCLI_NBCLI_* env vars override values in the nbcli section."""
    _prepare(tmp_path, monkeypatch, CONFIG)
    monkeypatch.setenv("NBCLI_NBCLI_FILTER_LIMIT", "10")
    nb = get_session()
    # auto_cast leaves numeric strings as strings; use-sites int() them
    assert nb.nbcli.conf.nbcli["filter_limit"] == "10"


def test_env_var_creates_missing_section(tmp_path, monkeypatch):
    """NBCLI_<SECTION>_<ATTR> can create a section absent from the file."""
    _prepare(tmp_path, monkeypatch, CONFIG)
    monkeypatch.setenv("NBCLI_REQUESTS_VERIFY", "false")
    nb = get_session()
    assert nb.http_session.verify is False


def test_env_only_pynetbox_config(tmp_path, monkeypatch):
    """pynetbox url/token can come entirely from env vars."""
    _prepare(tmp_path, monkeypatch, "nbcli:\n  plugins: []\n")
    monkeypatch.setenv("NBCLI_PYNETBOX_URL", "http://localhost:8080")
    monkeypatch.setenv("NBCLI_PYNETBOX_TOKEN", "envtoken")
    nb = get_session()
    assert nb.base_url == "http://localhost:8080/api"


def test_empty_config_file_raises_clear_error(tmp_path, monkeypatch):
    """An empty user_config.yml gets a clear error, not an AttributeError."""
    with pytest.raises(ValueError, match="url"):
        _session(tmp_path, monkeypatch, "")


def test_non_mapping_config_raises_clear_error(tmp_path, monkeypatch):
    """A scalar/list user_config.yml gets a clear error, not an AttributeError."""
    with pytest.raises(ValueError, match="mapping"):
        _session(tmp_path, monkeypatch, "just a string\n")


def _captured_verify(nb, monkeypatch):
    """Return the verify value requests would pass to its HTTPS adapter."""
    captured = {}

    class CaptureSend(Exception):
        pass

    def fake_send(self, request, **kwargs):
        captured.update(kwargs)
        raise CaptureSend

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)
    with pytest.raises(CaptureSend):
        nb.http_session.get("https://netbox.example")
    return captured["verify"]


def test_configured_verify_false_wins_over_ca_bundle_env(tmp_path, monkeypatch):
    """requests.verify=false must not be overridden by *_CA_BUNDLE env vars."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/does/not/exist.pem")
    nb = _session(tmp_path, monkeypatch, CONFIG + "requests:\n  verify: false\n")

    assert _captured_verify(nb, monkeypatch) is False


def test_unconfigured_verify_still_honors_ca_bundle_env(tmp_path, monkeypatch):
    """Without explicit requests.verify, CA bundle env vars keep their effect."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/env-ca-bundle.pem")
    nb = _session(tmp_path, monkeypatch, CONFIG + "requests: {}\n")

    assert _captured_verify(nb, monkeypatch) == "/env-ca-bundle.pem"


def test_init_user_config_is_not_world_readable(tmp_path, monkeypatch):
    """A config that will contain API tokens is created with owner-only permissions."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path / "nbcli-home"))

    Config(init=True)

    mode = stat.S_IMODE((tmp_path / "nbcli-home" / "user_config.yml").stat().st_mode)
    assert mode & 0o077 == 0


def test_obsolete_private_key_settings_are_not_passed_to_pynetbox(tmp_path, monkeypatch):
    """Legacy NetBox <=2.11 key settings must not crash modern pynetbox clients."""
    _prepare(
        tmp_path,
        monkeypatch,
        "pynetbox:\n"
        "  url: http://netbox.example\n"
        "  token: abc\n"
        "  private_key: legacy-key\n"
        "  private_key_file: /tmp/key\n",
    )
    create_api = MagicMock(return_value=MagicMock(name="api"))
    monkeypatch.setattr("nbcli.core.config.pynetbox.api", create_api)
    get_session()

    assert "private_key" not in create_api.call_args.kwargs
    assert "private_key_file" not in create_api.call_args.kwargs
