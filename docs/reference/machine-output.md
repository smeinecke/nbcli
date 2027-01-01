# Machine Output

Every command that accepts `--json` prints exactly one JSON document in a
uniform, versioned envelope:

```json
{
  "ok": true,
  "output_version": 1,
  "command": "filter",
  "data": {},
  "warnings": [],
  "errors": []
}
```

- `ok` — true on success. `output_version` starts at `1` and is part of the
  compatibility contract.
- `command` — the subcommand name.
- `data` — command-specific payload (shapes below).
- `warnings` — non-fatal log records emitted during the run:
  `{level, logger, message}`.
- `errors` — on failure, one `{type, message, exit_code, details?}` object.
- Logging stays on stderr, so stdout remains parseable JSON.

Argparse usage errors still exit `2` before command context exists and print
standard argparse text on stderr; runtime errors are emitted in the envelope.
On failure, `data` may contain partial results collected before the error.

## Read shape

`filter`, `search`, `ipblocks` (block mode), `schema` (model list):

```json
{
  "data": {
    "model": "dcim.devices",
    "count": 1200,
    "returned": 50,
    "limit": 50,
    "truncated": true,
    "results": [ ... ]
  }
}
```

- `count` — total objects matching the filter when a count query succeeded,
  otherwise `returned`.
- `truncated` — `true`/`false`, or `null` when the total is unknown.
- `filter --count` returns `{"model", "count"}` only.
- `search` adds `types` (per-model `count/returned/truncated/error` metadata)
  and tags each result record with `_nbcli_type`.
- `--cols` still projects `data.results` fields; `--sort` still orders them.

## Mutation shape

`create`, `filter --ud`, `filter -D`, `ipclaim`, `prefixclaim`:

```json
{
  "data": {
    "operations": [
      {
        "model": "ipam.ip_addresses",
        "id": 42,
        "display": "10.0.0.1/24",
        "lookup": "10.0.0.1/24",
        "action": "created",
        "error": null
      }
    ],
    "summary": {
      "created": 1, "updated": 0, "unchanged": 0, "deleted": 0, "failed": 0
    }
  }
}
```

Operations carry identity only — write payloads are never echoed, so secrets
cannot leak into output. On a mid-sequence failure the error document's `data`
contains the already-recorded operations.

### Dry-run

`create --dry-run` and `filter -D|--ud --dry-run` produce the same mutation
shape without writing anything:

- `data.dry_run` is `true`.
- Actions become `would_create`, `would_update`, `would_unchanged`, or
  `would_delete`; `data.summary` counts them under those keys.
- `would_update` operations include `diff`:
  `{field: {"current": <normalized current>, "new": <requested>}}` — resolved
  ids and choice values compare correctly on both sides.
- `would_create` operations include `resolved`: the (redacted) resolved write
  payload that would be sent.
- Objects nested under a `would_create` parent carry
  `"parent_resolution": "pending"` — the parent's id only exists after apply.

## Failure example

```json
{
  "ok": false,
  "output_version": 1,
  "command": "filter",
  "data": null,
  "warnings": [],
  "errors": [
    {
      "type": "filter_validation_error",
      "message": "invalid filter parameter(s) for address: 'device_role'",
      "exit_code": 7,
      "details": {
        "model": "address",
        "invalid_filters": ["device_role"],
        "valid_filters": ["q", "address", "parent", "..."]
      }
    }
  ]
}
```

`nbcli doctor --json` reports preflight results instead of mutation or read
data: `data.checks` is a list of `{name, status, detail}` entries with
`status` one of `pass`/`warn`/`fail`/`skip`, plus `profile`,
`available_profiles`, `url`, and `netbox_version`. Any `fail` check makes the
envelope `ok: false` with kind `doctor_failed`.

See [Exit Codes](exit-codes.md) for the meaning of `exit_code`.
