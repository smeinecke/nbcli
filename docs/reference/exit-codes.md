# Exit Codes

nbcli uses semantic exit codes so scripts and agents can distinguish failure
modes without parsing stderr.

| Code | Meaning |
| ---- | ------- |
| `0`  | Success |
| `1`  | Unexpected/internal error or unclassified command failure |
| `2`  | Invalid local input/usage (argparse errors also exit `2`) |
| `3`  | Authentication/authorization failure (HTTP 401/403) |
| `4`  | Requested object or endpoint not found (HTTP 404, missing object) |
| `5`  | Conflict or server-rejected state (HTTP 400/409, duplicate/claimed object, no usable resource, aborted update/delete) |
| `6`  | Partial failure — at least one mutation succeeded before the error |
| `7`  | Filter validation failure — a filter parameter was rejected by schema validation before the endpoint query ran |
| `130` | Interrupted (Ctrl-C) |

Notes for automation:

- With `--json`, the same code is also inside
  `errors[0].exit_code`, and `errors[0].type` gives the machine name
  (`invalid_input`, `authentication_error`, `not_found`, `conflict`,
  `partial_failure`, `filter_validation_error`, `interrupted`,
  `request_error`, `internal_error`, ...).
- Exit `7` never means "data missing" — when schema metadata is unavailable,
  validation is skipped with a warning and the command proceeds.
- Exit `6` implies `data.operations` in the error document contains the
  completed operations.
