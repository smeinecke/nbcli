"""Sub command to preflight nbcli configuration and NetBox connectivity."""

import json
import os
import re
import time
from pathlib import Path

import requests
import urllib3
import yaml

from nbcli import __version__
from nbcli.commands.base import BaseSubCommand
from nbcli.core.config import Config, build_http_session
from nbcli.core.errors import EXIT_AUTH, EXIT_ERROR, EXIT_INVALID_INPUT
from nbcli.core.schema import SCHEMA_CACHE_VERSION, _auth_headers, _cache_key, _token_is_v2
from nbcli.core.utils import get_nbcli_dir

PROBE_TIMEOUT = 10


def _yaml_error_brief(exc):
    """Describe a YAML error by position and problem, never line content.

    PyYAML error strings echo the offending config line verbatim, which can
    disclose secrets such as tokens - report only the position instead.
    """
    problem = getattr(exc, "problem", None)
    mark = getattr(exc, "problem_mark", None)
    bits = []
    if problem:
        bits.append(str(problem))
    if mark is not None:
        bits.append("line %d, column %d" % (mark.line + 1, mark.column + 1))
    if bits:
        return "; ".join(bits)
    return type(exc).__name__


class Check:
    """One doctor check result."""

    def __init__(self, name, status, detail=""):
        """Initialize a check with a pass/warn/fail/skip status."""
        self.name = name
        self.status = status
        self.detail = detail

    def data(self):
        """Return the JSON-serializable form of this check."""
        return {"name": self.name, "status": self.status, "detail": self.detail}


class DoctorSubCommand(BaseSubCommand):
    """Check nbcli configuration, connectivity, and permissions.

    Runs a series of preflight checks against the configured NetBox
    instance (or a selected profile) and reports pass/warn/fail per check.
    """

    name = "doctor"
    parser_kwargs = dict(help="Preflight check config and NetBox connectivity.")

    def setup(self):
        """Add parser arguments for doctor subcommand."""
        self.parser.add_argument(
            "--json", action="store_true", help="Display results as a JSON envelope."
        )

    def create_session(self):
        """Skip session setup - doctor diagnoses configuration itself."""
        return None

    def run(self):
        """Run preflight checks.

        Usage Examples:

        - Check configuration and connectivity:
          $ nbcli doctor

        - Check a specific profile as JSON:
          $ nbcli doctor --profile prod --json
        """
        checks = []
        self._netbox_version = None
        conf, raw = self._check_config(checks)
        requested = getattr(self.args, "profile", None) or None
        url, token = self._check_pynetbox(checks, conf)
        self._probes(checks, conf, url, token)
        self._check_schema_cache(checks, conf, url)

        data = {
            "profile": getattr(conf, "profile", None) if conf else requested,
            "available_profiles": sorted((raw or {}).get("profiles") or {}),
            "url": url,
            "netbox_version": self._netbox_version,
            "checks": [check.data() for check in checks],
        }

        failed = [check for check in checks if check.status == "fail"]
        if self.args.json:
            if failed:
                self._fail(data, failed)
            self.emit_json(data)
            return
        self._print_table(checks)
        if failed:
            self._fail(data, failed)

    def _fail(self, data, failed):
        """Exit with the semantic code of the first failed check."""
        exit_by_check = {
            "config_file": EXIT_INVALID_INPUT,
            "profile": EXIT_INVALID_INPUT,
            "pynetbox_config": EXIT_INVALID_INPUT,
            "authentication": EXIT_AUTH,
        }
        exit_code = exit_by_check.get(failed[0].name, EXIT_ERROR)
        names = ", ".join(check.name for check in failed)
        self.fail(
            "doctor checks failed: %s",
            names,
            kind="doctor_failed",
            exit_code=exit_code,
            data=data,
        )

    def _print_table(self, checks):
        """Print human-readable check results."""
        width = max(len(check.name) for check in checks)
        for check in checks:
            line = "{}  {}".format(check.name.ljust(width), check.status.upper())
            if check.detail:
                line += "  - {}".format(check.detail)
            print(line)

    def _check_config(self, checks):
        """Validate the config file and active profile; return (conf, raw)."""
        conf = None
        raw = None
        config_path = Path(get_nbcli_dir()).joinpath("user_config.yml")
        try:
            raw = yaml.safe_load(config_path.read_text()) or {}
        except FileNotFoundError:
            checks.append(
                Check("config_file", "fail", "%s not found - run 'nbcli init'" % config_path)
            )
        except yaml.YAMLError as exc:
            checks.append(Check("config_file", "fail", "invalid YAML: %s" % _yaml_error_brief(exc)))
        else:
            if not isinstance(raw, dict):
                checks.append(Check("config_file", "fail", "user_config.yml is not a mapping"))
                raw = None
            elif raw.get("profiles") is not None and not isinstance(raw.get("profiles"), dict):
                checks.append(Check("config_file", "fail", "'profiles' is not a mapping"))
            else:
                checks.append(Check("config_file", "pass", str(config_path)))

        if checks[-1].status == "fail":
            checks.append(Check("profile", "skip", "prerequisite config_file failed"))
            return None, raw

        requested = getattr(self.args, "profile", None)
        try:
            conf = Config(init=False, profile=requested)
        except ValueError as exc:
            checks.append(Check("profile", "fail", str(exc)))
            return None, raw
        except Exception as exc:
            checks.append(Check("profile", "fail", "%s: %s" % (type(exc).__name__, exc)))
            return None, raw

        if conf.profile:
            checks.append(Check("profile", "pass", "using profile '%s'" % conf.profile))
        elif requested:
            checks.append(Check("profile", "fail", "profile '%s' not resolved" % requested))
            return None, raw
        elif getattr(conf, "profiles", None):
            checks.append(Check("profile", "pass", "no profile selected (base config)"))
        else:
            checks.append(Check("profile", "pass", "no profiles defined"))
        return conf, raw

    def _check_pynetbox(self, checks, conf):
        """Validate url/token presence; return (url, token)."""
        if conf is None:
            checks.append(Check("pynetbox_config", "skip", "prerequisite config failed"))
            return None, None
        pynb = getattr(conf, "pynetbox", {}) or {}
        url = pynb.get("url")
        token = pynb.get("token")
        if not url:
            checks.append(Check("pynetbox_config", "fail", "no pynetbox url configured"))
        elif not token:
            checks.append(Check("pynetbox_config", "warn", "no token configured"))
        else:
            fmt = "v2" if _token_is_v2(token) else "v1"
            env = " (env)" if "NBCLI_PYNETBOX_TOKEN" in os.environ else ""
            checks.append(
                Check("pynetbox_config", "pass", "url %s, %s token configured%s" % (url, fmt, env))
            )
        return url, token

    def _probes(self, checks, conf, url, token):
        """Run the network probes: reachability, auth, version, permissions, plugins."""
        self._netbox_version = None
        names = ("reachability", "authentication", "netbox_version", "write_permission", "plugins")
        if not url:
            for name in names:
                checks.append(Check(name, "skip", "prerequisite pynetbox_config failed"))
            return

        session = build_http_session(getattr(conf, "requests", {}) if conf else {})
        session.headers["User-Agent"] = f"nbcli/{__version__}"
        if session.verify is False:
            urllib3.disable_warnings()
        headers = {"Accept": "application/json"}
        headers.update(_auth_headers(token))
        status_url = url.rstrip("/") + "/api/status/"

        try:
            response = session.get(status_url, headers=headers, timeout=PROBE_TIMEOUT)
        except requests.RequestException as exc:
            checks.append(Check("reachability", "fail", str(exc)))
            for name in names[1:]:
                checks.append(Check(name, "skip", "prerequisite reachability failed"))
            return
        checks.append(Check("reachability", "pass", "%s reachable" % status_url))

        if response.status_code in (401, 403):
            checks.append(
                Check("authentication", "fail", "status %s - token rejected" % response.status_code)
            )
            for name in names[2:]:
                checks.append(Check(name, "skip", "prerequisite authentication failed"))
            return
        if response.status_code != 200:
            checks.append(
                Check("authentication", "fail", "unexpected status %s" % response.status_code)
            )
            for name in names[2:]:
                checks.append(Check(name, "skip", "prerequisite authentication failed"))
            return
        detail = "status 200" if token else "status 200 (no token configured)"
        checks.append(Check("authentication", "pass", detail))

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        version = payload.get("netbox-version")
        self._netbox_version = version
        if not version:
            checks.append(Check("netbox_version", "warn", "no netbox-version in status payload"))
        elif str(version).split(".")[0].isdigit() and int(str(version).split(".")[0]) < 4:
            checks.append(
                Check("netbox_version", "warn", "%s - nbcli targets NetBox 4.x" % version)
            )
        else:
            checks.append(Check("netbox_version", "pass", str(version)))

        self._check_write_permission(checks, session, headers, url, conf)
        self._check_plugins(checks, payload, conf)

    def _check_write_permission(self, checks, session, headers, url, conf):
        """Probe write permission via OPTIONS metadata on a write endpoint."""
        read_only = bool((getattr(conf, "nbcli", {}) or {}).get("read_only"))
        probe_url = url.rstrip("/") + "/api/ipam/ip-addresses/"
        try:
            response = session.options(probe_url, headers=headers, timeout=PROBE_TIMEOUT)
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            checks.append(Check("write_permission", "warn", "probe failed: %s" % exc))
            return
        if not isinstance(body, dict):
            checks.append(Check("write_permission", "warn", "unexpected OPTIONS response"))
            return
        writable = "POST" in (body.get("actions") or {})
        if writable:
            checks.append(Check("write_permission", "pass", "token may write (POST allowed)"))
        elif read_only:
            checks.append(
                Check("write_permission", "pass", "no write permission - read_only configured")
            )
        else:
            checks.append(
                Check("write_permission", "warn", "token lacks write permission (no POST)")
            )

    def _check_plugins(self, checks, payload, conf):
        """Compare configured nbcli plugins against the server's plugin list."""
        wanted = (getattr(conf, "nbcli", {}) or {}).get("plugins") or []
        if isinstance(wanted, str):
            wanted = [wanted]
        server = payload.get("plugins") if isinstance(payload, dict) else None
        server = server if isinstance(server, dict) else {}
        missing = [name for name in wanted if name not in server]
        if missing:
            checks.append(Check("plugins", "warn", "missing on server: %s" % ", ".join(missing)))
        elif wanted:
            detail = ", ".join("%s %s" % (name, server.get(name, "?")) for name in wanted)
            checks.append(Check("plugins", "pass", detail))
        else:
            checks.append(Check("plugins", "pass", "no plugins configured"))

    def _check_schema_cache(self, checks, conf, url):
        """Check schema cache presence, freshness, and version alignment."""
        if not url:
            checks.append(Check("schema_cache", "skip", "prerequisite pynetbox_config failed"))
            return
        nbcli_conf = getattr(conf, "nbcli", {}) if conf else {}
        if not self._conf_bool_value(nbcli_conf, "schema_cache", True):
            checks.append(Check("schema_cache", "pass", "schema cache disabled"))
            return
        ttl = nbcli_conf.get("schema_cache_ttl", 86400)
        try:
            ttl = max(0, int(ttl))
        except (TypeError, ValueError):
            ttl = 86400

        base_url = url.rstrip("/") + "/api"
        cache_path = (
            Path(get_nbcli_dir())
            .joinpath("cache")
            .joinpath("openapi-%s.json" % _cache_key(base_url))
        )
        try:
            wrapper = json.loads(cache_path.read_text())
        except (OSError, ValueError):
            checks.append(
                Check("schema_cache", "warn", "no cache yet - first schema use will fetch it")
            )
            return

        if wrapper.get("format") != SCHEMA_CACHE_VERSION or wrapper.get("base_url") != base_url:
            checks.append(
                Check(
                    "schema_cache",
                    "warn",
                    "cache incompatible with this nbcli version - schema use will refetch it",
                )
            )
            return

        fetched_at = wrapper.get("fetched_at")
        cached_version = wrapper.get("version")
        live_version = self._netbox_version
        detail_bits = []
        if cached_version:
            detail_bits.append("schema version %s" % cached_version)
        stale = not isinstance(fetched_at, (int, float)) or (time.time() - fetched_at) > ttl
        if isinstance(fetched_at, (int, float)):
            detail_bits.append("age %ds" % int(time.time() - fetched_at))

        # NetBox writes info.version like "4.7.8 (4.7)" or
        # "4.7.8-Docker-5.1.2 (4.7)" into the schema document while
        # /api/status/ reports plain "4.7.8" - compare only the leading
        # semver of the cached schema.
        cached_release = None
        if cached_version:
            match = re.match(r"\d+\.\d+\.\d+", str(cached_version))
            cached_release = match.group(0) if match else str(cached_version)
        if live_version and cached_release and cached_release != live_version:
            detail = "; ".join(detail_bits + ["server is %s" % live_version])
            checks.append(
                Check("schema_cache", "warn", "cached schema version differs - " + detail)
            )
        elif stale:
            checks.append(
                Check(
                    "schema_cache", "warn", "stale - " + "; ".join(detail_bits or ["no timestamp"])
                )
            )
        else:
            checks.append(Check("schema_cache", "pass", "; ".join(detail_bits) or "fresh"))

    @staticmethod
    def _conf_bool_value(nbcli_conf, key, default):
        """Minimal bool coercion for a config value (mirrors config_bool)."""
        value = nbcli_conf.get(key)
        if value is None:
            return default
        if isinstance(value, str):
            return value.casefold() not in ("0", "false", "no", "off", "")
        return bool(value)
