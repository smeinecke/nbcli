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


def _api_post(path, payload):
    """POST to the NetBox API with the test token and return decoded JSON."""
    req = urllib.request.Request(
        f"{NETBOX_URL}/api/{path}",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {NETBOX_TOKEN}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def _api_delete(path):
    """DELETE a NetBox API object by path."""
    req = urllib.request.Request(
        f"{NETBOX_URL}/api/{path}",
        method="DELETE",
        headers={"Authorization": f"Bearer {NETBOX_TOKEN}"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def _delete_addresses(dns_name):
    """Remove any ip addresses with the given dns_name (test cleanup)."""
    for obj in _api_get("ipam/ip-addresses/", {"dns_name": dns_name})["results"]:
        _api_delete(f"ipam/ip-addresses/{obj['id']}/")


def _ensure_prefix(prefix, description=""):
    """Create the prefix if absent; tolerate reruns against the same NetBox."""
    existing = _api_get("ipam/prefixes/", {"prefix": prefix, "vrf_id": "null"})
    if existing["count"] == 0:
        _api_post("ipam/prefixes/", {"prefix": prefix, "status": "active",
                                     "description": description})


def test_ipclaim_reuse_existing_and_conflicts(nbcli_env):
    """ipclaim is idempotent with --reuse-existing and conflicts without it."""
    _ensure_prefix("10.77.0.0/24")
    _delete_addresses("itest1.example.com")

    first = _run_nbcli(nbcli_env, "ipclaim", "10.77.0.0/24", "itest1.example.com", "--json")
    data = json.loads(first.stdout)["data"]
    assert data["operations"][0]["action"] == "created"
    claimed_id = data["id"]

    # idempotent retry returns the same claim as unchanged
    again = _run_nbcli(
        nbcli_env, "ipclaim", "10.77.0.0/24", "itest1.example.com", "--reuse-existing", "--json"
    )
    again_data = json.loads(again.stdout)["data"]
    assert again_data["operations"][0]["action"] == "unchanged"
    assert again_data["id"] == claimed_id

    # without the flag it is a conflict
    conflict = _run_nbcli(
        nbcli_env, "ipclaim", "10.77.0.0/24", "itest1.example.com", "--json", check=False
    )
    assert conflict.returncode == 5
    err = json.loads(conflict.stdout)["errors"][0]
    assert err["details"]["reason"] == "fqdn_already_claimed"

    # mismatched --address under --reuse-existing is a distinct conflict
    mismatch = _run_nbcli(
        nbcli_env,
        "ipclaim", "10.77.0.0/24", "itest1.example.com",
        "--reuse-existing", "--address", "10.77.0.9",
        "--json", check=False,
    )
    assert mismatch.returncode == 5
    err = json.loads(mismatch.stdout)["errors"][0]
    assert err["details"]["reason"] == "address_mismatch"


def test_ipclaim_server_side_allocation_distinct(nbcli_env):
    """Two sequential claims get distinct addresses via server allocation."""
    _ensure_prefix("10.78.0.0/24")
    _delete_addresses("alloc-a.example.com")
    _delete_addresses("alloc-b.example.com")
    addresses = set()
    for name in ("alloc-a.example.com", "alloc-b.example.com"):
        result = _run_nbcli(
            nbcli_env, "ipclaim", "10.78.0.0/24", name, "--reuse-existing", "--json"
        )
        addresses.add(json.loads(result.stdout)["data"]["address"])
    assert len(addresses) == 2


def test_prefixclaim_allocate_and_reuse(nbcli_env):
    """prefixclaim allocates a child prefix and re-runs as unchanged."""
    _ensure_prefix("10.80.0.0/16")
    # remove leftover children from earlier runs so the create is fresh
    for child in _api_get("ipam/prefixes/", {"within": "10.80.0.0/16"})["results"]:
        _api_delete(f"ipam/prefixes/{child['id']}/")

    created = _run_nbcli(
        nbcli_env,
        "prefixclaim", "10.80.0.0/16",
        "--length", "24", "--description", "itest-dc1", "--json",
    )
    data = json.loads(created.stdout)["data"]
    assert data["operations"][0]["action"] == "created"
    prefix_id = data["id"]
    assert data["prefix"].endswith("/24")

    again = _run_nbcli(
        nbcli_env,
        "prefixclaim", "10.80.0.0/16",
        "--length", "24", "--description", "itest-dc1",
        "--reuse-existing", "--json",
    )
    again_data = json.loads(again.stdout)["data"]
    assert again_data["operations"][0]["action"] == "unchanged"
    assert again_data["id"] == prefix_id


def test_create_dry_run_writes_nothing(nbcli_env, tmp_path):
    """create --dry-run reports would_create and leaves NetBox untouched."""
    yml = tmp_path / "dryrun.yml"
    yml.write_text("site:\n- name: DryRunOnlySite\n  slug: dryrun-only-site\n")

    result = _run_nbcli(nbcli_env, "create", str(yml), "--dry-run", "--json")
    data = json.loads(result.stdout)["data"]
    assert data["dry_run"] is True
    assert data["operations"][0]["action"] == "would_create"

    check = _api_get("dcim/sites/", {"slug": "dryrun-only-site"})
    assert check["count"] == 0


def test_filter_update_dry_run_diffs_without_writing(nbcli_env):
    """filter --ud --dry-run reports diffs and does not update the object."""
    if _api_get("dcim/sites/", {"slug": "dryrun-filter-site"})["count"] == 0:
        _api_post(
            "dcim/sites/",
            {"name": "DryRunFilterSite", "slug": "dryrun-filter-site", "description": "orig"},
        )

    result = _run_nbcli(
        nbcli_env,
        "filter", "site", "name=DryRunFilterSite",
        "--ud", "description=changed", "--dry-run", "--json",
    )
    data = json.loads(result.stdout)["data"]
    assert data["dry_run"] is True
    assert data["operations"][0]["action"] == "would_update"
    assert data["operations"][0]["diff"]["description"] == {
        "current": "orig",
        "new": "changed",
    }

    obj = _api_get("dcim/sites/", {"slug": "dryrun-filter-site"})["results"][0]
    assert obj["description"] == "orig"


def test_filter_mutation_guards(nbcli_env):
    """--expect-count and --allow-all guard filter mutations."""
    result = _run_nbcli(
        nbcli_env,
        "filter", "site", "name=DryRunFilterSite",
        "-D", "-y", "--expect-count", "5", "--json", check=False,
    )
    assert result.returncode == 5
    assert json.loads(result.stdout)["errors"][0]["type"] == "guard_failed"

    # unfiltered delete requires --allow-all
    result = _run_nbcli(nbcli_env, "filter", "site", "-D", "--json", check=False)
    assert result.returncode == 5
    assert json.loads(result.stdout)["errors"][0]["type"] == "guard_failed"


def test_non_interactive_requires_yes(nbcli_env):
    """--non-interactive fails unconfirmed mutations with exit 2."""
    result = _run_nbcli(
        nbcli_env,
        "filter", "site", "name=DryRunFilterSite",
        "-D", "--non-interactive", "--json", check=False,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["errors"][0]["type"] == "confirmation_required"


def test_read_only_blocks_writes(nbcli_env):
    """NBCLI_NBCLI_READ_ONLY rejects writes but allows reads and dry-runs."""
    env = dict(nbcli_env)
    env["NBCLI_NBCLI_READ_ONLY"] = "true"

    result = _run_nbcli(
        env, "filter", "site", "name=DryRunFilterSite", "-D", "-y",
        "--json", check=False,
    )
    assert result.returncode == 5
    assert json.loads(result.stdout)["errors"][0]["type"] == "read_only"

    # reads still work
    result = _run_nbcli(env, "filter", "site", "name=DryRunFilterSite", "--json")
    assert json.loads(result.stdout)["ok"] is True

    # and so do dry-runs
    result = _run_nbcli(
        env, "filter", "site", "name=DryRunFilterSite",
        "-D", "--dry-run", "--json",
    )
    assert json.loads(result.stdout)["data"]["operations"][0]["action"] == "would_delete"

    # cleanup for other tests
    _run_nbcli(nbcli_env, "filter", "site", "name=DryRunFilterSite", "-D", "-y")


PROFILE_CONFIG = """pynetbox:
  url: http://localhost:8080
  token: {token}
nbcli:
  filter_limit: 50
profiles:
  lab:
    pynetbox:
      url: http://localhost:8080
  prod:
    pynetbox:
      url: http://localhost:8080
    nbcli:
      read_only: true
  confirm:
    pynetbox:
      url: http://localhost:8080
    nbcli:
      require_confirmation: true
"""


def _write_profile_config(env):
    """Replace the initialized user_config with a profile-enabled one."""
    from pathlib import Path

    config = Path(env["NBCLI_DIR"]) / "user_config.yml"
    config.write_text(PROFILE_CONFIG.format(token=NETBOX_TOKEN))
    # the env token override would defeat profile isolation - drop it
    env.pop("NBCLI_PYNETBOX_TOKEN", None)
    return env


def test_doctor_json_all_pass(nbcli_env):
    """doctor --json exits 0 with passing core checks against live NetBox."""
    result = _run_nbcli(nbcli_env, "doctor", "--json")
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    for name in ("config_file", "profile", "pynetbox_config", "reachability",
                 "authentication", "netbox_version", "write_permission"):
        assert statuses[name] == "pass", name
    assert payload["data"]["netbox_version"] is not None


def test_doctor_bad_token_exits_3(nbcli_env):
    """doctor with a rejected token exits 3."""
    env = dict(nbcli_env)
    env["NBCLI_PYNETBOX_TOKEN"] = "nbt_bad.deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    result = _run_nbcli(env, "doctor", "--json", check=False)
    assert result.returncode == 3
    payload = json.loads(result.stdout)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["authentication"] == "fail"


def test_doctor_unreachable_exits_1(nbcli_env):
    """doctor against a closed port exits 1."""
    env = dict(nbcli_env)
    env["NBCLI_PYNETBOX_URL"] = "http://localhost:9999"
    result = _run_nbcli(env, "doctor", "--json", check=False)
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    statuses = {c["name"]: c["status"] for c in payload["data"]["checks"]}
    assert statuses["reachability"] == "fail"


def test_profile_read_only_blocks_writes(nbcli_env):
    """--profile prod (read_only) blocks writes while lab can write."""
    env = _write_profile_config(dict(nbcli_env))

    existing = _api_get("dcim/sites/", {"slug": "profile-test-site"})
    if existing["count"] == 0:
        _api_post("dcim/sites/", {"name": "Profile Test", "slug": "profile-test-site",
                                  "status": "active"})

    # prod is read_only: mutation rejected with exit 5
    prod = _run_nbcli(
        env, "--profile", "prod", "filter", "site", "slug=profile-test-site",
        "--ud", "description=x", "-y", check=False,
    )
    assert prod.returncode == 5
    assert "read_only" in prod.stderr or "read_only" in prod.stdout

    # lab can write
    description = "lab-write-%s" % time.time_ns()
    lab = _run_nbcli(
        env, "--profile", "lab", "filter", "site", "slug=profile-test-site",
        "--ud", "description=%s" % description, "-y", "--json",
    )
    assert json.loads(lab.stdout)["data"]["summary"]["updated"] == 1

    # no profile uses the base config (also writable here)
    base = _run_nbcli(env, "filter", "site", "slug=profile-test-site",
                      "--ud", "description=%s" % description, "-y", check=False)
    assert base.returncode == 0


def test_profile_require_confirmation_blocks_scripted_yes(nbcli_env):
    """A require_confirmation profile ignores -y; without a tty the mutation aborts."""
    env = _write_profile_config(dict(nbcli_env))

    existing = _api_get("dcim/sites/", {"slug": "profile-test-site"})
    if existing["count"] == 0:
        _api_post("dcim/sites/", {"name": "Profile Test", "slug": "profile-test-site",
                                  "status": "active"})
    site_id = existing["results"][0]["id"] if existing["count"] else _api_get(
        "dcim/sites/", {"slug": "profile-test-site"})["results"][0]["id"]

    result = _run_nbcli(
        env, "--profile", "confirm", "filter", "site", "slug=profile-test-site",
        "--ud", "description=must-not-apply", "-y", check=False,
    )
    assert result.returncode != 0
    site = _api_get("dcim/sites/", {"slug": "profile-test-site"})["results"][0]
    assert site["description"] != "must-not-apply"
