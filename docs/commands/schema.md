# nbcli schema

```
$ nbcli schema -h
usage: nbcli schema [-h] [-v] [-q] [--json] [--refresh | --no-cache] [model]

Display model, field, choice, relation, and filter metadata.

positional arguments:
  model        NetBox model to inspect.

options:
  -h, --help   show this help message and exit
  -v, --verbose  Show more logging messages
  -q, --quiet  Show fewer logging messages
  --json       Display schema metadata as a JSON envelope.
  --refresh    Refresh cached schema metadata.
  --no-cache   Do not read or write schema caches.
```

`nbcli schema` introspects the connected NetBox instance: it downloads the
instance's OpenAPI document (and OPTIONS metadata for a single-model query) and
merges it with nbcli's static resolve-reference table.

The first call downloads a multi-megabyte schema; it is cached under
`<nbcli_dir>/cache/` for `nbcli.schema_cache_ttl` seconds (default 86400). A
stale cache is used as a fallback if a refresh fails. `--refresh` forces a new
download, `--no-cache` bypasses the cache for one call.

## Without a model

Lists every statically supported model with dynamic availability, filter and
writable-field counts:

```
$ nbcli schema
Model                    Alias       Endpoint                 Available  Filters  Fields
dcim.devices             device      /api/dcim/devices/       true       369      31
...
```

## With a model

Shows full detail for one model: lookup key, endpoint, every valid GET filter
parameter, writable fields with types/required/nullable, choice values with
labels, and reference targets.

```
$ nbcli schema device --json
```

The JSON `data` object contains:

- `model`, `alias`, `lookup`, `endpoint`, `endpoint_url`, `available`
- `filters` — map of every valid GET parameter name to
  `{description, required, type, item_type, format, style, explode}`
- `fields` — writable fields with `{type, format, required, nullable,
  read_only, description, choices?, reference?}`
- `required_fields` — list of required write fields
- `references` — map of field name to `{model, lookup, type, list, source}`;
  `source` is `resolve_reference` (static table) or `openapi` (inferred);
  `type: "generic"` marks object_type/object_id references
- `literal` — fields declared literal in `resolve_reference.yml`
- `schema_stale` — true when the metadata came from an expired cache

For a full description of the JSON envelope see
[Machine Output](../reference/machine-output.md).
