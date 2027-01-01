"""Cached NetBox schema introspection and filter metadata."""

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

import requests
from pynetbox.core.query import ContentError, Request, RequestError

from nbcli.core.errors import FilterValidationError, SchemaUnavailableError
from nbcli.core.utils import get_nbcli_dir, options_action_fields

SCHEMA_CACHE_VERSION = 1
DEFAULT_SCHEMA_TTL = 86400
_TOKEN_PREFIX = "nbt_"  # nosec B105 - NetBox v2 token format prefix, not a secret
_CHOICE_LABEL = re.compile(r"`([^`]+)`\s+-\s+([^\n]+)")
_REQUEST_PREFIXES = ("Patched", "Writable", "Brief", "Nested")


def _token_is_v2(token):
    """Return whether token uses NetBox's v2 nbt_<id>.<secret> format."""
    return bool(token and token.startswith(_TOKEN_PREFIX) and "." in token[len(_TOKEN_PREFIX) :])


def _auth_headers(token):
    """Build authentication headers matching pynetbox's token handling."""
    if not token:
        return {}
    scheme = "Bearer" if _token_is_v2(token) else "Token"
    return {"Authorization": f"{scheme} {token}"}


def _cache_key(value):
    """Return a safe cache filename component for a URL or model."""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def _ref_name(schema):
    """Return a component name for a direct $ref schema."""
    ref = schema.get("$ref") if isinstance(schema, dict) else None
    return ref.rsplit("/", 1)[-1] if isinstance(ref, str) else None


def _ref_candidates(schema):
    """Yield component names referenced by a schema, including nested forms."""
    if not isinstance(schema, dict):
        return
    direct = _ref_name(schema)
    if direct:
        yield direct
    for key in ("oneOf", "anyOf", "allOf"):
        for item in schema.get(key) or []:
            yield from _ref_candidates(item)
    items = schema.get("items")
    if isinstance(items, dict):
        yield from _ref_candidates(items)


def _schema_types(schema):
    """Collect primitive JSON schema types from a possibly composed schema."""
    found = set()

    def visit(item):
        if not isinstance(item, dict):
            return
        schema_type = item.get("type")
        if isinstance(schema_type, str):
            found.add(schema_type)
        elif isinstance(schema_type, list):
            found.update(str(part) for part in schema_type)
        for key in ("oneOf", "anyOf", "allOf"):
            for child in item.get(key) or []:
                visit(child)
        visit(item.get("items"))

    visit(schema)
    return sorted(found)


def _component_request_name(name):
    """Normalize a request component name to its response component name."""
    normalized = name
    if normalized.endswith("Request"):
        normalized = normalized[: -len("Request")]
    changed = True
    while changed:
        changed = False
        for prefix in _REQUEST_PREFIXES:
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix) :]
                changed = True
    return normalized


def _enum_choices(schema):
    """Return enum values with labels parsed from NetBox's enum descriptions."""
    values = schema.get("enum") if isinstance(schema, dict) else None
    if not isinstance(values, list):
        return []
    description = schema.get("description") or ""
    labels = {value: label.strip() for value, label in _CHOICE_LABEL.findall(description)}
    return [
        {"value": value, "label": labels.get(str(value)) or labels.get(value)} for value in values
    ]


def _options_choices(choices):
    """Normalize OPTIONS choice metadata to value/label dictionaries."""
    if isinstance(choices, dict):
        if "value" in choices or "label" in choices:
            choices = [choices]
        else:
            normalized_choices = []
            for value, item in choices.items():
                if isinstance(item, dict):
                    choice = {"value": value}
                    choice.update(item)
                else:
                    choice = {"value": value, "label": item}
                normalized_choices.append(choice)
            choices = normalized_choices
    if not isinstance(choices, list):
        return []
    normalized = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        normalized.append(
            {
                "value": choice.get("value"),
                "label": choice.get("label") or choice.get("display_name"),
            }
        )
    return normalized


class SchemaCatalog:
    """Load, cache, and interpret schema metadata for one NetBox instance."""

    def __init__(self, netbox, logger=None):
        """Initialize a lazy catalog for a pynetbox API object."""
        self.netbox = netbox
        self.logger = logger or getattr(getattr(netbox, "nbcli", None), "logger", None)
        if self.logger is None:
            self.logger = logging.getLogger("nbcli.schema")
        self.base_url = getattr(netbox, "base_url", None)
        self.cache_dir = Path(get_nbcli_dir()).joinpath("cache")
        self._openapi = None
        self._openapi_stale = False
        self._model_cache = {}
        self._component_endpoints = None
        self._options_cache = {}

    @property
    def stale(self):
        """Return whether the active OpenAPI payload came from stale cache."""
        return self._openapi_stale

    def _nbcli_conf(self):
        """Return the nbcli config dictionary when available."""
        conf = getattr(getattr(self.netbox, "nbcli", None), "conf", None)
        values = getattr(conf, "nbcli", {})
        return values if isinstance(values, dict) else {}

    def _conf_bool(self, name, default):
        """Read a boolean nbcli configuration value."""
        value = self._nbcli_conf().get(name, default)
        if isinstance(value, str):
            return value.casefold() not in ("0", "false", "no", "off")
        return bool(value)

    def _conf_ttl(self):
        """Read the schema cache TTL in seconds."""
        try:
            return max(0, int(self._nbcli_conf().get("schema_cache_ttl", DEFAULT_SCHEMA_TTL)))
        except (TypeError, ValueError):
            self._warn("Invalid nbcli.schema_cache_ttl; using %s seconds", DEFAULT_SCHEMA_TTL)
            return DEFAULT_SCHEMA_TTL

    def _warn(self, message, *args):
        """Log a warning when a logger is available."""
        warning = getattr(self.logger, "warning", None)
        if callable(warning):
            warning(message, *args)

    def _cache_path(self, prefix, model=None):
        """Return the cache path for an OpenAPI or OPTIONS payload."""
        suffix = _cache_key(self.base_url)
        if model:
            filename = f"{prefix}-{suffix}-{model.replace('.', '_')}.json"
        else:
            filename = f"{prefix}-{suffix}.json"
        return self.cache_dir.joinpath(filename)

    def _read_cache(self, path):
        """Read and validate a versioned JSON cache document."""
        try:
            wrapper = json.loads(path.read_text())
        except (OSError, ValueError):
            return None, False
        if not isinstance(wrapper, dict):
            return None, False
        wrong_format = wrapper.get("format") != SCHEMA_CACHE_VERSION
        wrong_base = wrapper.get("base_url") != self.base_url
        if wrong_format or wrong_base:
            return None, False
        payload = wrapper.get("payload")
        fetched_at = wrapper.get("fetched_at")
        fresh = isinstance(fetched_at, (int, float)) and (
            time.time() - fetched_at <= self._conf_ttl()
        )
        return payload, fresh

    def _write_cache(self, path, payload, version=None):
        """Atomically write a versioned cache document."""
        tmp_path = None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            wrapper = {
                "format": SCHEMA_CACHE_VERSION,
                "base_url": self.base_url,
                "fetched_at": time.time(),
                "version": version,
                "payload": payload,
            }
            with tempfile.NamedTemporaryFile(
                "w",
                dir=str(self.cache_dir),
                prefix=path.name + ".",
                delete=False,
                encoding="utf-8",
            ) as tmp:
                json.dump(wrapper, tmp)
                tmp_path = tmp.name
            os.replace(tmp_path, path)
        except (OSError, TypeError, ValueError) as exc:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            self._warn("Could not write schema cache %s: %s", path, exc)

    def _fetch_openapi(self):
        """Fetch the OpenAPI document with authentication headers."""
        if not isinstance(self.base_url, str) or not self.base_url:
            raise SchemaUnavailableError("NetBox base URL is unavailable")
        url = self.base_url.rstrip("/") + "/schema/?format=json"
        headers = {"Accept": "application/json"}
        headers.update(_auth_headers(getattr(self.netbox, "token", None)))
        try:
            response = self.netbox.http_session.get(url, headers=headers)
        except (AttributeError, requests.RequestException) as exc:
            raise SchemaUnavailableError(f"Could not fetch OpenAPI schema: {exc}") from exc
        if not response.ok:
            raise RequestError(response)
        try:
            schema = response.json()
        except ValueError as exc:
            raise SchemaUnavailableError("OpenAPI response is not valid JSON") from exc
        if not isinstance(schema, dict) or not isinstance(schema.get("paths"), dict):
            raise SchemaUnavailableError("OpenAPI response does not contain path metadata")
        return schema

    def openapi(self, refresh=False, use_cache=True, allow_stale=True):
        """Return the OpenAPI document, using persistent cache when enabled."""
        if self._openapi is not None and not refresh:
            return self._openapi

        cache_enabled = use_cache and self._conf_bool("schema_cache", True)
        cached = None
        fresh = False
        if cache_enabled:
            cached, fresh = self._read_cache(self._cache_path("openapi"))
        if not isinstance(cached, dict) or not isinstance(cached.get("paths"), dict):
            cached = None
        if cached is not None and fresh and not refresh:
            self._openapi = cached
            return cached

        try:
            schema = self._fetch_openapi()
        except Exception:
            if cached is not None and allow_stale:
                self._warn("Could not refresh NetBox schema; using stale cache")
                self._openapi = cached
                self._openapi_stale = True
                return cached
            raise

        if cache_enabled:
            version = (schema.get("info") or {}).get("version")
            self._write_cache(self._cache_path("openapi"), schema, version=version)
        self._openapi = schema
        self._openapi_stale = False
        return schema

    @staticmethod
    def _model_tail(model):
        """Return the URL path tail for a canonical model location."""
        parts = model.split(".")
        if len(parts) >= 3 and parts[0] == "plugins":
            tail = "/".join([parts[0], *parts[1:]])
        else:
            tail = "/".join(parts)
        return tail.replace("_", "-")

    def api_path(self, model):
        """Return the canonical NetBox API list path for a model."""
        return "/api/" + self._model_tail(model) + "/"

    def endpoint_url(self, model):
        """Return the absolute endpoint URL for a canonical model."""
        if not isinstance(self.base_url, str) or not self.base_url:
            return None
        return self.base_url.rstrip("/") + "/" + self._model_tail(model) + "/"

    def _openapi_path(self, model):
        """Return the OpenAPI path item for a model, if present."""
        paths = self.openapi().get("paths", {})
        return paths.get(self.api_path(model))

    def _json_schema(self, content):
        """Return the application/json schema object from an OpenAPI content map."""
        content = content if isinstance(content, dict) else {}
        media = content.get("application/json") or next(iter(content.values()), {})
        return media.get("schema") if isinstance(media, dict) else None

    def _deref(self, schema):
        """Resolve a top-level component reference."""
        components = self.openapi().get("components", {}).get("schemas", {})
        name = _ref_name(schema)
        if name:
            resolved = components.get(name)
            return name, resolved if isinstance(resolved, dict) else None
        return None, schema if isinstance(schema, dict) else None

    def _component_endpoints_map(self):
        """Build a response-component to model-location map lazily."""
        if self._component_endpoints is not None:
            return self._component_endpoints
        mapping = {}
        schema = self.openapi()
        components = schema.get("components", {}).get("schemas", {})
        for path, item in (schema.get("paths") or {}).items():
            if not isinstance(path, str) or not path.startswith("/api/") or "{" in path:
                continue
            tail = path[len("/api/") :].strip("/")
            model = tail.replace("-", "_").replace("/", ".")
            get = item.get("get", {}) if isinstance(item, dict) else {}
            response = (get.get("responses") or {}).get("200", {})
            list_schema = self._json_schema(response.get("content"))
            list_name, list_component = self._deref(list_schema)
            if not isinstance(list_component, dict):
                continue
            results = (list_component.get("properties") or {}).get("results")
            item_name = next(iter(_ref_candidates(results or {})), None)
            if item_name and item_name in components:
                mapping.setdefault(item_name, model)
            if list_name:
                mapping.setdefault(list_name, model)
        self._component_endpoints = mapping
        return mapping

    def _filters(self, path_item):
        """Extract GET filter parameter metadata from a path item."""
        parameters = (path_item.get("get", {}) or {}).get("parameters") or []
        filters = {}
        for parameter in parameters:
            if not isinstance(parameter, dict) or parameter.get("in") != "query":
                continue
            name = parameter.get("name")
            if not name:
                continue
            schema = parameter.get("schema") or {}
            item_schema = schema.get("items") or {}
            filters[name] = {
                "description": parameter.get("description"),
                "required": bool(parameter.get("required")),
                "type": schema.get("type") or item_schema.get("type"),
                "item_type": item_schema.get("type"),
                "format": item_schema.get("format") or schema.get("format"),
                "style": parameter.get("style"),
                "explode": parameter.get("explode"),
            }
        return filters

    def _write_schema(self, path_item):
        """Return the preferred writable request component for a path item."""
        components = self.openapi().get("components", {}).get("schemas", {})
        for verb in ("post", "put"):
            operation = path_item.get(verb, {}) if isinstance(path_item, dict) else {}
            body = operation.get("requestBody") or {}
            schema = self._json_schema(body.get("content"))
            name, component = self._deref(schema)
            if name and isinstance(component, dict):
                return name, component
            for candidate in _ref_candidates(schema or {}):
                component = components.get(candidate)
                if isinstance(component, dict):
                    return candidate, component
        return None, None

    def _static_reference(self, res, key):
        """Return a static resolve entry for a model-scoped or global field."""
        scoped = res.get(key) if res else None
        if scoped:
            return scoped
        return self.netbox.nbcli.rm.get(key)

    def _reference_component(self, name):
        """Resolve a request component name to a canonical model location."""
        if name == "GenericObjectRequest":
            return None, "generic"
        mapping = self._component_endpoints_map()
        candidates = [name, _component_request_name(name)]
        for candidate in candidates:
            if candidate in mapping:
                return mapping[candidate], "object"
        for candidate, model in mapping.items():
            if candidate in candidates or _component_request_name(candidate) in candidates:
                return model, "object"
        return None, "unresolved"

    def _reference(self, res, key, schema):
        """Return relation metadata for a writable field schema."""
        static = self._static_reference(res, key)
        list_value = schema.get("type") == "array"
        inner = schema.get("items") if list_value else schema
        candidates = list(_ref_candidates(inner or {}))
        if static:
            return {
                "model": static.model,
                "lookup": static.lookup,
                "type": "object",
                "list": list_value,
                "source": "resolve_reference",
            }
        for candidate in candidates:
            model, kind = self._reference_component(candidate)
            if kind != "unresolved":
                return {"model": model, "type": kind, "list": list_value, "source": "openapi"}
        return None

    def _field(self, res, key, schema, required):
        """Extract metadata for one writable field."""
        field = {
            "type": _schema_types(schema),
            "format": schema.get("format"),
            "required": key in required,
            "nullable": bool(schema.get("nullable")),
            "read_only": bool(schema.get("readOnly")),
            "description": schema.get("description"),
        }
        choices = _enum_choices(schema)
        if choices:
            field["choices"] = choices
        reference = self._reference(res, key, schema)
        if reference:
            field["reference"] = reference
        return field

    def _write_fields(self, res, component):
        """Extract writable fields from a request component schema."""
        required = set(component.get("required") or [])
        fields = {}
        for key, schema in (component.get("properties") or {}).items():
            if isinstance(schema, dict):
                fields[key] = self._field(res, key, schema, required)
        return fields, sorted(required)

    def _options(self, res, refresh=False, use_cache=True):
        """Return cached OPTIONS metadata for one endpoint."""
        if res.model in self._options_cache and not refresh:
            return self._options_cache[res.model]

        cache_enabled = use_cache and self._conf_bool("schema_cache", True)
        cached = None
        fresh = False
        path = self._cache_path("options", res.model)
        if cache_enabled:
            cached, fresh = self._read_cache(path)
        if cached is not None and fresh and not refresh:
            self._options_cache[res.model] = cached
            return cached

        url = self.endpoint_url(res.model)
        try:
            options = Request(
                base=url,
                token=getattr(self.netbox, "token", None),
                http_session=self.netbox.http_session,
            ).options()
        except (AttributeError, ContentError, RequestError, ValueError, requests.RequestException):
            if cached is not None:
                self._warn(
                    "Could not refresh OPTIONS metadata for %s; using stale cache",
                    res.model,
                )
                self._options_cache[res.model] = cached
                return cached
            raise
        if not isinstance(options, dict):
            raise SchemaUnavailableError(f"OPTIONS response for {res.model} is not a mapping")
        if cache_enabled:
            self._write_cache(path, options)
        self._options_cache[res.model] = options
        return options

    def _merge_options_fields(self, fields, res, refresh=False, use_cache=True):
        """Merge cached OPTIONS field metadata into OpenAPI write fields."""
        try:
            options = self._options(res, refresh=refresh, use_cache=use_cache)
        except Exception as exc:
            self._warn("Could not load OPTIONS metadata for %s: %s", res.model, exc)
            return fields
        option_fields = options_action_fields(options) or {}
        for key, meta in option_fields.items():
            if not isinstance(meta, dict):
                continue
            field = fields.setdefault(
                key,
                {
                    "type": [],
                    "format": None,
                    "required": False,
                    "nullable": False,
                    "read_only": False,
                    "description": None,
                },
            )
            field["required"] = bool(meta.get("required", field["required"]))
            field["read_only"] = bool(meta.get("read_only", field["read_only"]))
            if meta.get("type") and meta["type"] not in field["type"]:
                field["type"].append(meta["type"])
            field["description"] = (
                field["description"] or meta.get("help_text") or meta.get("label")
            )
            choices = _options_choices(meta.get("choices"))
            if choices:
                field["choices"] = choices
        return fields

    def model_metadata(self, res, include_options=True, refresh=False, use_cache=True):
        """Return merged static/OpenAPI/OPTIONS metadata for one model."""
        cache_key = (res.model, include_options)
        if cache_key in self._model_cache and not refresh:
            return self._model_cache[cache_key]

        self.openapi(refresh=refresh, use_cache=use_cache)
        path_item = self._openapi_path(res.model)
        data = {
            "model": res.model,
            "alias": res.alias,
            "lookup": res.lookup,
            "endpoint": self.api_path(res.model),
            "endpoint_url": self.endpoint_url(res.model),
            "available": path_item is not None,
            "literal": list(res.literal),
            "filters": {},
            "fields": {},
            "required_fields": [],
            "references": {},
            "schema_stale": self._openapi_stale,
        }
        if path_item is None:
            return data

        data["filters"] = self._filters(path_item)
        component_name, component = self._write_schema(path_item)
        if component_name:
            data["write_schema"] = component_name
        if isinstance(component, dict):
            fields, required = self._write_fields(res, component)
            data["fields"] = fields
            data["required_fields"] = required
        if include_options:
            data["fields"] = self._merge_options_fields(
                data["fields"],
                res,
                refresh=refresh,
                use_cache=use_cache,
            )
        data["references"] = {
            key: field["reference"]
            for key, field in data["fields"].items()
            if isinstance(field.get("reference"), dict)
        }
        self._model_cache[cache_key] = data
        return data

    def model_summary(self, res, refresh=False, use_cache=True):
        """Return compact schema metadata for one statically known model."""
        try:
            data = self.model_metadata(
                res,
                include_options=False,
                refresh=refresh,
                use_cache=use_cache,
            )
        except Exception:
            raise
        return {
            "model": data["model"],
            "alias": data["alias"],
            "lookup": data["lookup"],
            "endpoint": data["endpoint"],
            "available": data["available"],
            "filter_count": len(data["filters"]),
            "field_count": len(data["fields"]),
            "schema_stale": data["schema_stale"],
        }

    def models(self, refresh=False, use_cache=True):
        """Return compact schema summaries for every statically supported model."""
        self.openapi(refresh=refresh, use_cache=use_cache)
        return [
            self.model_summary(res, refresh=False, use_cache=use_cache)
            for res in self.netbox.nbcli.rm
        ]

    def valid_filters(self, model):
        """Return filter names for a model, or None when schema is unavailable."""
        res = self.netbox.nbcli.rm.get(model)
        if not res:
            return None
        path_item = self._openapi_path(res.model)
        if path_item is None:
            return None
        return set(self._filters(path_item))

    def validate_filters(self, model, kwargs, args=None):
        """Validate GET filter names for a model against OpenAPI metadata."""
        valid = self.valid_filters(model)
        if valid is None:
            return False
        args = list(args or [])
        invalid = [name for name in kwargs if not name.startswith("cf_") and name not in valid]
        if args and "q" not in valid:
            invalid.append("q")
        if invalid:
            raise FilterValidationError(model, invalid, sorted(valid))
        return True


def get_schema_catalog(netbox):
    """Return the lazy schema catalog attached to a pynetbox session."""
    catalog = getattr(getattr(netbox, "nbcli", None), "schema_catalog", None)
    if not isinstance(catalog, SchemaCatalog) or catalog.base_url != getattr(
        netbox, "base_url", None
    ):
        catalog = SchemaCatalog(netbox)
        netbox.nbcli.schema_catalog = catalog
    return catalog


def validate_endpoint_filters(netbox, model, kwargs, args=None, logger=None):
    """Validate endpoint filters when schema metadata can be loaded."""
    catalog = get_schema_catalog(netbox)
    try:
        return catalog.validate_filters(model, kwargs, args=args)
    except FilterValidationError:
        raise
    except (
        AttributeError,
        ContentError,
        OSError,
        RequestError,
        SchemaUnavailableError,
        ValueError,
        requests.RequestException,
    ) as exc:
        nbcli = getattr(netbox, "nbcli", None)
        if nbcli is not None and not getattr(nbcli, "_schema_validation_warned", False):
            nbcli._schema_validation_warned = True
            warning = getattr(logger, "warning", None)
            if callable(warning):
                warning("Schema metadata unavailable; skipping filter validation: %s", exc)
        return False
