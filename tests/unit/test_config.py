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


PROFILES_CONFIG = """pynetbox:
  url: http://localhost:8080
  token: base-token
nbcli:
  filter_limit: 50
  plugins:
    - netbox_dns
profiles:
  lab:
    pynetbox:
      url: http://lab.example.com
      token: lab-token
  prod:
    pynetbox:
      url: https://prod.example.com
    nbcli:
      read_only: true
      require_confirmation: true
"""


def test_profile_merges_key_by_key(tmp_path, monkeypatch):
    """Profile keys override base keys; missing keys inherit from base."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    nb = get_session(profile="prod")
    assert nb.base_url == "https://prod.example.com/api"
    assert nb.nbcli.conf.profile == "prod"
    assert nb.nbcli.conf.nbcli["read_only"] is True
    assert nb.nbcli.conf.nbcli["filter_limit"] == 50


def test_profile_inherits_missing_keys(tmp_path, monkeypatch):
    """A profile without its own token inherits the base token."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    conf = Config(profile="prod")
    assert conf.pynetbox["token"] == "base-token"


def test_profile_env_var_selection(tmp_path, monkeypatch):
    """NBCLI_PROFILE selects the profile when no explicit profile is given."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    monkeypatch.setenv("NBCLI_PROFILE", "lab")
    conf = Config()
    assert conf.profile == "lab"
    assert conf.pynetbox["url"] == "http://lab.example.com"


def test_explicit_profile_beats_env_var(tmp_path, monkeypatch):
    """An explicit profile argument wins over NBCLI_PROFILE."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    monkeypatch.setenv("NBCLI_PROFILE", "lab")
    conf = Config(profile="prod")
    assert conf.profile == "prod"


def test_env_override_beats_profile_value(tmp_path, monkeypatch):
    """NBCLI_<SECTION>_<ATTR> env vars win over profile values."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    monkeypatch.setenv("NBCLI_PYNETBOX_URL", "http://env.example.com")
    conf = Config(profile="prod")
    assert conf.pynetbox["url"] == "http://env.example.com"


def test_unknown_profile_error_lists_available(tmp_path, monkeypatch):
    """Selecting an undefined profile fails with the available names."""
    _prepare(tmp_path, monkeypatch, PROFILES_CONFIG)
    with pytest.raises(ValueError, match="lab"):
        Config(profile="nope")


def test_non_mapping_profiles_rejected(tmp_path, monkeypatch):
    """A scalar 'profiles' key is invalid input."""
    _prepare(tmp_path, monkeypatch, "pynetbox:\n  url: http://x\nprofiles: nope\n")
    with pytest.raises(ValueError, match="profiles"):
        Config()


def test_non_mapping_profile_section_rejected(tmp_path, monkeypatch):
    """A scalar profile section is invalid input."""
    config = "pynetbox:\n  url: http://x\nprofiles:\n  prod: nope\n"
    _prepare(tmp_path, monkeypatch, config)
    with pytest.raises(ValueError, match="prod"):
        Config(profile="prod")


def test_no_profile_backward_compatible(tmp_path, monkeypatch):
    """Without profiles nothing changes: profile is None, sections as before."""
    _prepare(tmp_path, monkeypatch, CONFIG)
    conf = Config()
    assert conf.profile is None
    assert conf.profiles == {}
    assert conf.pynetbox["url"] == "http://localhost:8080"
