"""Integration tests that run against a live NetBox Docker instance."""

import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import pytest

NETBOX_URL = "http://localhost:8080"
NETBOX_TOKEN = "nbt_test.0123456789abcdef0123456789abcdef01234567"


def _netbox_ready(timeout: float = 5.0):
    """Return True if NetBox API is up and the token works."""
    try:
        req = urllib.request.Request(
            f"{NETBOX_URL}/api/",
            headers={"Authorization": f"Bearer {NETBOX_TOKEN}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


@pytest.fixture(scope="module", autouse=True)
def netbox_service():
    """Wait for NetBox to be ready; skip tests if it is not."""
    # Wait longer in CI where the workflow starts the NetBox container.
    ci = os.environ.get("CI")
    max_attempts = 100 if ci else 1
    timeout = 5.0 if ci else 1.0
    for _ in range(max_attempts):
        if _netbox_ready(timeout):
            break
        time.sleep(5)
    else:
        pytest.skip("NetBox is not reachable at localhost:8080")


@pytest.fixture
def nbcli_env(tmp_path_factory):
    """Provide an isolated nbcli directory for the test run."""
    nbcli_dir = tmp_path_factory.mktemp("nbcli")
    env = os.environ.copy()
    env["NBCLI_DIR"] = str(nbcli_dir)
    env["NBCLI_PYNETBOX_TOKEN"] = NETBOX_TOKEN
    # Initialize a default user_config so subsequent commands work.
    subprocess.run([sys.executable, "-m", "nbcli", "init"], env=env, check=True, capture_output=True, text=True)
    return env


def _api_get(path, params=None):
    """GET a NetBox API path with the test token and return decoded JSON."""
    query = ""
    if params:
        query = "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"{NETBOX_URL}/api/{path}{query}",
        headers={"Authorization": f"Bearer {NETBOX_TOKEN}"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def _run_nbcli(env, *args, check=True):
    """Run nbcli via the same interpreter used by pytest."""
    cmd = [sys.executable, "-m", "nbcli", *args]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if check:
        assert result.returncode == 0, (
            f"nbcli {' '.join(args)} failed:\n"
            f"STDOUT:\n{result.stdout}\n"
            f"STDERR:\n{result.stderr}"
        )
    return result


def test_init(nbcli_env):
    _run_nbcli(nbcli_env, "init")


def test_info(nbcli_env):
    _run_nbcli(nbcli_env, "info")


def test_create_region_and_site(nbcli_env):
    """Create test region and site, tolerating re-runs against the same NetBox instance."""
    for data_file in ("tests/integration/region.yml", "tests/integration/site.yml"):
        result = _run_nbcli(nbcli_env, "create", data_file, check=False)
        assert result.returncode == 0 or "already exists" in result.stderr, result.stderr


def test_search_and_filter(nbcli_env):
    result = _run_nbcli(nbcli_env, "search", "IntegrationSite", "--json")
    assert "IntegrationSite" in result.stdout or "integration-site" in result.stdout.lower()

    result = _run_nbcli(nbcli_env, "filter", "site", "IntegrationSite", "--json")
    assert "IntegrationSite" in result.stdout or "integration-site" in result.stdout.lower()


def test_create_ip_address_upsert_tags_and_choice_labels(nbcli_env, tmp_path):
    """Re-running create updates an address and accepts tags/display labels."""
    create_yml = tmp_path / "address.yml"

    def write(description):
        create_yml.write_text(
            f"""tag:
- name: IntegrationInternal
  slug: integration-internal
---
address:
- address: 10.30.30.30/25
  dns_name: integration.example.com
  description: {description}
  status: Active
  role: VIP
  tags:
  - IntegrationInternal
"""
        )

    write("initial create")
    _run_nbcli(nbcli_env, "create", str(create_yml))

    write("updated by create")
    _run_nbcli(nbcli_env, "create", str(create_yml))

    data = _api_get("ipam/ip-addresses/", {"address": "10.30.30.30/25"})
    assert data["count"] == 1
    obj = data["results"][0]
    assert obj["description"] == "updated by create"
    assert obj["status"]["value"] == "active"
    assert obj["role"]["value"] == "vip"
    assert [tag["name"] for tag in obj["tags"]] == ["IntegrationInternal"]


def test_schema_command_json(nbcli_env):
    """nbcli schema <model> --json returns dynamic filter/write metadata."""
    result = _run_nbcli(nbcli_env, "schema", "device", "--json")
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["output_version"] == 1
    data = payload["data"]
    assert data["model"] == "dcim.devices"
    assert data["available"] is True
    assert "name" in data["filters"]
    assert data["fields"]
    assert data["required_fields"]
    assert data["write_schema"]


def test_schema_list_json(nbcli_env):
    """nbcli schema --json lists all supported models with availability."""
    result = _run_nbcli(nbcli_env, "schema", "--json")
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    models = payload["data"]["models"]
    dev = next(m for m in models if m["model"] == "dcim.devices")
    assert dev["available"] is True
    assert dev["filter_count"] > 0


def test_invalid_filter_exits_7(nbcli_env):
    """device_role is not a valid ipam.ip_addresses filter - exits 7."""
    result = _run_nbcli(
        nbcli_env, "filter", "address", "device_role=x", "--json", check=False
    )
    assert result.returncode == 7, f"rc={result.returncode}: {result.stderr}"
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["errors"][0]["type"] == "filter_validation_error"
    assert payload["errors"][0]["exit_code"] == 7
    assert "device_role" in payload["errors"][0]["details"]["invalid_filters"]


def test_invalid_filter_no_validate_bypasses(nbcli_env):
    """--no-validate skips schema validation entirely."""
    result = _run_nbcli(
        nbcli_env, "filter", "address", "device_role=x", "--no-validate", check=False
    )
    # NetBox ignores the bad filter and returns every address - exit 0
    assert result.returncode == 0, result.stderr


def test_valid_filter_still_works(nbcli_env):
    """A valid filter passes validation and returns envelope-wrapped results."""
    result = _run_nbcli(nbcli_env, "filter", "site", "name=IntegrationSite", "--json")
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["data"]["model"] == "dcim.sites"
    assert payload["data"]["count"] >= 1
    assert payload["data"]["results"]


def test_create_json_operations_across_upserts(nbcli_env, tmp_path):
    """create --json reports created then unchanged/updated across re-runs."""
    create_yml = tmp_path / "op_addr.yml"
    create_yml.write_text(
        "address:\n- address: 10.30.31.30/25\n"
        "  dns_name: opcheck.example.com\n  status: active\n"
    )
    p1 = json.loads(_run_nbcli(nbcli_env, "create", str(create_yml), "--json").stdout)
    assert p1["ok"] is True
    assert p1["command"] == "create"
    s1 = p1["data"]["summary"]
    assert s1["created"] + s1["updated"] + s1["unchanged"] == 1
    assert p1["data"]["operations"][0]["model"] == "ipam.ip_addresses"

    p2 = json.loads(_run_nbcli(nbcli_env, "create", str(create_yml), "--json").stdout)
    s2 = p2["data"]["summary"]
    assert s2["unchanged"] + s2["updated"] == 1
    assert s2["created"] == 0
