# nbcli create

```
$ nbcli create -h
usage: nbcli create [-h] [-v] [-q] [--json] file

Create and/or Update objects defined in YAML file.

positional arguments:
  file           YAML file.

optional arguments:
  -h, --help     show this help message and exit
  -v, --verbose  Show more logging messages
  -q, --quiet    Show fewer logging messages
  --json         Display mutation results as a JSON envelope.

Run command.

See documentation and reference examples.
https://nbcli.codeberg.page/latest/commands/create/
https://nbcli.codeberg.page/latest/reference/create-examples/

Usage Examples:

- Create/Update objects defined in YAML file
  $ nbcli create file.yml
```

## YAML file format

Each top-level key names an object type (alias or model, e.g. `address` or
`ipam.ip_addresses`). The value is either a list of objects or a mapping of
fields. When an object contains its lookup field (`address` in this example),
nbcli first looks for a matching existing object and updates it; otherwise it
creates a new object. The lookup is expected to identify at most one object;
ambiguous matches abort with an error.

```yaml
address:
- address: 10.0.0.1/24
  dns_name: host1.example.com
  status: active
```

YAML documents and object entries must be mappings. Duplicate keys in the same
mapping are rejected instead of silently overwriting earlier data.

A field whose value is another object's lookup value is resolved to that
object automatically (`site: DC 1` on a device resolves to the site named
"DC 1"). Resolution is scoped to the object's model — `role` on a `device`
or `virtual_machine` looks up `dcim.device_roles`, on a `rack`
`dcim.rack_roles`, on a `prefix` or `vlan` `ipam.roles`. A lookup value that
matches multiple objects is not guessed; the reference is skipped and a warning
is printed. Numeric reference values are treated as already-known object IDs
(`site: 7`), so no lookup query is needed.

A field that names the object's own model — `address` on an
`address`, `prefix` on a `prefix` — is always treated as a literal value,
never as a reference. The same applies to fields declared `literal` in
`resolve_reference.yml` for the model — e.g. `role` on an `address` is a
plain choice field (`role: vip` sets the value `vip`), not a reference to
an ipam role object.

Tag names or slugs in the universal `tags` list are resolved to tag IDs before
the object is sent to NetBox:

```yaml
address:
- address: 10.0.0.1/24
  tags:
  - Internal
  - production
```

For choice fields, both API values (`active`, `vip`) and display labels
(`Active`, `VIP`) are accepted when the NetBox instance exposes choice metadata
through its OPTIONS API. Labels are matched case-insensitively and converted to
the corresponding API value.

### Upsert form

`model:lookup_value:` creates the object if no existing object matches the
lookup value, or updates it otherwise.

```yaml
address:10.0.0.1/24:
  dns_name: host1.example.com
```

### Nested objects

A `model:lookup:` key inside an object creates a child object. The parent
contributes its reply fields to the child's existence check and to the
created data (e.g. an `address` nested under a `prefix` is looked up with
NetBox's `parent=` filter). Appending `^` to the lookup value
(`address:10.0.0.1/24^`) skips the parent's contribution to the existence
check.

```yaml
prefix:10.0.9.0/24:
  status: active
  address:10.0.9.1/24:
    dns_name: host2.example.com
```

### JSON output

`nbcli create file.yml --json` prints the uniform
[machine-output envelope](../reference/machine-output.md) with the mutation
shape: `data.operations` lists every object action
(`created`/`updated`/`unchanged`/`failed` with `model`, `id`, `display`,
`lookup`) and `data.summary` counts them. Write payloads are never echoed.

If a document fails mid-sequence, the error document's `data` contains the
already-recorded operations and the exit code is `6` (partial failure) when at
least one mutation completed. See [Exit Codes](../reference/exit-codes.md).

### --dry-run

`--dry-run` resolves references and decides create/update/unchanged for every
object without writing anything:

```
$ nbcli create objects.yml --dry-run --json
```

In the [mutation shape](../reference/machine-output.md) the operations carry
`would_create`, `would_update`, or `would_unchanged` actions, `data.dry_run`
is `true`, `would_update` entries include a per-field `diff`
(`{field: {current, new}}` on resolved values), and `would_create` entries
include the resolved write payload under `resolved`. Objects nested under a
`would_create` parent are marked `"parent_resolution": "pending"` because the
parent id only exists after apply.

`--dry-run` also works while `nbcli.read_only` is enabled, making it the
safe preview for protected instances.
