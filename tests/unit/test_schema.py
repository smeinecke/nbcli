"""Unit tests for cached schema metadata and filter validation."""

import argparse
import json
import logging
import types
from unittest.mock import MagicMock

import pytest

from nbcli.commands.schema import SchemaSubCommand
from nbcli.core.schema import FilterValidationError, SchemaCatalog, validate_endpoint_filters
from nbcli.core.utils import ResMgr


class _Response:
    """Minimal successful requests.Response stand-in."""

    ok = True
    status_code = 200
    reason = "OK"
    text = ""
    url = "http://netbox.example/api/schema/"
    request = types.SimpleNamespace(body=None)

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def _openapi():
    """Return a compact OpenAPI document covering one model and its relations."""
    return {
        "openapi": "3.0.3",
        "info": {"version": "4.7.0"},
        "paths": {
            "/api/dcim/devices/": {
                "get": {
                    "parameters": [
                        {
                            "name": "q",
                            "in": "query",
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "name",
                            "in": "query",
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "site_id",
                            "in": "query",
                            "schema": {"type": "array", "items": {"type": "integer"}},
                        },
                    ],
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PaginatedDeviceList"
                                    }
                                }
                            }
                        }
                    },
                },
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "oneOf": [
                                        {
                                            "$ref": "#/components/schemas/WritableDeviceRequest"
                                        },
                                        {
                                            "type": "array",
                                            "items": {
                                                "$ref": "#/components/schemas/WritableDeviceRequest"
                                            },
                                        },
                                    ]
                                }
                            }
                        }
                    },
                    "responses": {},
                },
            },
            "/api/dcim/sites/": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PaginatedSiteList"
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "/api/dcim/device-roles/": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PaginatedDeviceRoleList"
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "/api/extras/tags/": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/PaginatedTagList"
                                    }
                                }
                            }
                        }
                    }
                }
            },
        },
        "components": {
            "schemas": {
                "PaginatedDeviceList": {
                    "type": "object",
                    "properties": {
                        "results": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Device"},
                        }
                    },
                },
                "Device": {"type": "object"},
                "PaginatedSiteList": {
                    "type": "object",
                    "properties": {
                        "results": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Site"},
                        }
                    },
                },
                "Site": {"type": "object"},
                "PaginatedDeviceRoleList": {
                    "type": "object",
                    "properties": {
                        "results": {
                            "type": "array",
                            "items": {
                                "$ref": "#/components/schemas/DeviceRole"
                            },
                        }
                    },
                },
                "DeviceRole": {"type": "object"},
                "PaginatedTagList": {
                    "type": "object",
                    "properties": {
                        "results": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Tag"},
                        }
                    },
                },
                "Tag": {"type": "object"},
                "BriefSiteRequest": {"type": "object"},
                "BriefDeviceRoleRequest": {"type": "object"},
                "NestedTagRequest": {"type": "object"},
                "WritableDeviceRequest": {
                    "type": "object",
                    "required": ["name", "site"],
                    "properties": {
                        "name": {"type": "string"},
                        "site": {
                            "oneOf": [
                                {"type": "integer"},
                                {"$ref": "#/components/schemas/BriefSiteRequest"},
                            ]
                        },
                        "role": {
                            "oneOf": [
                                {"type": "integer"},
                                {
                                    "$ref": "#/components/schemas/BriefDeviceRoleRequest"
                                },
                            ]
                        },
                        "status": {
                            "type": "string",
                            "enum": ["active", "offline"],
                            "description": "* `active` - Active\n* `offline` - Offline",
                        },
                        "tags": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/NestedTagRequest"},
                        },
                        "termination": {
                            "$ref": "#/components/schemas/GenericObjectRequest"
                        },
                    },
                },
            }
        },
    }


def _netbox(schema=None, nbcli_conf=None):
    """Build a lightweight NetBox-like object for schema tests."""
    netbox = types.SimpleNamespace()
    netbox.base_url = "http://netbox.example/api"
    netbox.token = "token"
    netbox.http_session = MagicMock(name="http_session")
    if schema is not None:
        netbox.http_session.get.return_value = _Response(schema)
    netbox.nbcli = types.SimpleNamespace(
        conf=types.SimpleNamespace(nbcli=nbcli_conf or {}),
        logger=logging.getLogger("nbcli.test-schema"),
    )
    netbox.nbcli.rm = ResMgr(
        **{
            "dcim.devices": {
                "alias": "device",
                "dcim.sites": {"alias": "site"},
                "dcim.device_roles": {"alias": "role"},
            },
            "dcim.sites": {},
            "dcim.device_roles": {},
            "extras.tags": {},
        }
    )
    return netbox


def test_schema_catalog_extracts_filters_fields_and_references(tmp_path, monkeypatch):
    """OpenAPI/OPTIONS metadata is merged into stable model metadata."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    netbox = _netbox(_openapi())
    catalog = SchemaCatalog(netbox)

    metadata = catalog.model_metadata(netbox.nbcli.rm.get("device"), include_options=False)

    assert metadata["available"] is True
    assert set(metadata["filters"]) == {"q", "name", "site_id"}
    assert metadata["required_fields"] == ["name", "site"]
    assert metadata["write_schema"] == "WritableDeviceRequest"
    assert metadata["fields"]["site"]["reference"] == {
        "model": "dcim.sites",
        "lookup": "name",
        "type": "object",
        "list": False,
        "source": "resolve_reference",
    }
    assert metadata["fields"]["role"]["reference"]["model"] == "dcim.device_roles"
    assert metadata["fields"]["tags"]["reference"]["model"] == "extras.tags"
    assert metadata["fields"]["termination"]["reference"]["type"] == "generic"
    assert metadata["fields"]["status"]["choices"] == [
        {"value": "active", "label": "Active"},
        {"value": "offline", "label": "Offline"},
    ]
    netbox.http_session.get.assert_called_once_with(
        "http://netbox.example/api/schema/?format=json",
        headers={"Accept": "application/json", "Authorization": "Token token"},
    )
    cache_file = tmp_path.joinpath("cache").glob("openapi-*.json")
    assert len(list(cache_file)) == 1


def test_schema_catalog_uses_cache_and_can_bypass_it(tmp_path, monkeypatch):
    """A second catalog can reuse the cached schema, or bypass cache explicitly."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    netbox = _netbox(_openapi())
    SchemaCatalog(netbox).openapi()

    cached_netbox = _netbox()
    cached = SchemaCatalog(cached_netbox).openapi()
    assert cached["info"]["version"] == "4.7.0"
    cached_netbox.http_session.get.assert_not_called()

    cached_netbox.http_session.get.return_value = _Response(_openapi())
    bypassed = SchemaCatalog(cached_netbox).openapi(use_cache=False)
    assert bypassed["info"]["version"] == "4.7.0"
    cached_netbox.http_session.get.assert_called_once()


def test_schema_catalog_falls_back_to_stale_cache(tmp_path, monkeypatch):
    """A fresh-fetch failure can reuse an expired but structurally valid cache."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    schema = _openapi()
    netbox = _netbox(schema, nbcli_conf={"schema_cache_ttl": "0"})
    SchemaCatalog(netbox).openapi()

    failing = _netbox(schema, nbcli_conf={"schema_cache_ttl": "0"})
    failing.http_session.get.side_effect = OSError("offline")
    catalog = SchemaCatalog(failing)

    assert catalog.openapi() == schema
    assert catalog.stale is True


def test_filter_validation_errors_and_exemptions(tmp_path, monkeypatch):
    """Validation is strict when metadata is available, with cf_* exempt."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    netbox = _netbox(_openapi())

    assert validate_endpoint_filters(
        netbox, "device", {"site_id": 1, "cf_owner": "ops"}, args=["term"]
    )
    with pytest.raises(FilterValidationError) as excinfo:
        validate_endpoint_filters(netbox, "device", {"site": "dc1"})

    assert excinfo.value.invalid_filters == ["site"]
    assert "site" not in excinfo.value.valid_filters
    assert "site_id" in excinfo.value.valid_filters


def test_filter_validation_skips_when_schema_unavailable(tmp_path, monkeypatch):
    """Metadata failures warn once and do not reject otherwise valid filters."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    netbox = _netbox()
    netbox.http_session.get.side_effect = OSError("offline")

    assert validate_endpoint_filters(netbox, "device", {"anything": "x"}) is False
    assert validate_endpoint_filters(netbox, "device", {"other": "x"}) is False
    assert netbox.http_session.get.call_count == 2


def test_schema_command_json_includes_options_metadata(tmp_path, monkeypatch, capsys):
    """The schema command emits model metadata with writable OPTIONS fields."""
    monkeypatch.setenv("NBCLI_DIR", str(tmp_path))
    netbox = _netbox(_openapi())
    options_request = MagicMock(name="options_request")
    options_request.options.return_value = {
        "actions": {
            "POST": {
                "rack": {
                    "type": "field",
                    "required": False,
                    "read_only": False,
                    "label": "Rack",
                    "help_text": "Rack name",
                    "choices": [],
                }
            }
        }
    }
    monkeypatch.setattr("nbcli.core.schema.Request", lambda **kwargs: options_request)
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = SchemaSubCommand(subparsers)
    command.args = parser.parse_args(["schema", "device", "--json"])
    command.netbox = netbox

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "schema"
    data = payload["data"]
    assert data["model"] == "dcim.devices"
    assert data["fields"]["rack"]["description"] == "Rack name"
    assert data["filters"]["site_id"]["item_type"] == "integer"
