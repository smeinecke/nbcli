# Environment Variables

nbcli reads configuration from `$NBCLI_DIR/user_config.yml`
(default `~/.nbcli/user_config.yml`). Every value in that file can also be
set or overridden with an environment variable of the form
`NBCLI_<SECTION>_<ATTR>`.

For example:

```bash
export NBCLI_PYNETBOX_URL="http://localhost:8080"
export NBCLI_PYNETBOX_TOKEN="0123456789abcdef0123456789abcdef01234567"
export NBCLI_NBCLI_FILTER_LIMIT=10
export NBCLI_REQUESTS_VERIFY=false   # disable TLS verification
```

A section that does not exist in `user_config.yml` is created from env vars,
so `pynetbox` can be configured entirely from the environment (useful in CI).
Environment variables win over file values.

## Profiles

`user_config.yml` may define named `profiles` for switching between NetBox
instances. Select one with `--profile NAME` or `NBCLI_PROFILE` (the CLI flag
wins). Profile sections merge key-by-key over the base sections - keys a
profile does not set (for example a shared token) are inherited - and
environment variables win over both.

```yaml
profiles:
  lab:
    pynetbox:
      url: http://lab.example.com
      token: lab-token
  prod:
    pynetbox:
      url: https://netbox.example.com
      token: prod-token
    nbcli:
      read_only: true
      require_confirmation: true
```

`nbcli doctor --json` reports the active profile and all available profiles.

Strings `true`, `false`, and `none` (any case) are converted to `True`,
`False`, and `None`; JSON lists/objects in `[...]`/`{...}` are parsed as such.
Everything else stays a string — use sites convert numeric values themselves.

## Special variables

| Variable          | Effect                                          |
| ----------------- | ----------------------------------------------- |
| `NBCLI_DIR`       | Path of the nbcli config dir (default `~/.nbcli`) |
| `NBCLI_PROFILE`   | Name of the config profile to activate (overridden by `--profile`) |
| `NBCLI_LOGLEVEL`  | Python logging level for nbcli (e.g. `DEBUG`)    |

`nbcli info --detailed` prints the currently active `NBCLI_*` variables;
values containing `TOKEN`, `KEY`, `SECRET`, or `PASSWORD` are masked.

## nbcli section variables

| Variable | Default | Effect |
| -------- | ------- | ------ |
| `NBCLI_NBCLI_FILTER_LIMIT` | `50` | Result cap for filter/search (`0` disables) |
| `NBCLI_NBCLI_VALIDATE_FILTERS` | `true` | Validate `nbcli filter` params against the instance's OpenAPI schema; invalid filters exit `7` |
| `NBCLI_NBCLI_NON_INTERACTIVE` | `false` | Never prompt; mutations needing confirmation fail with `confirmation_required`, exit `2` |
| `NBCLI_NBCLI_READ_ONLY` | `false` | Reject all NetBox writes (`read_only`, exit `5`); reads and `--dry-run` still work |
| `NBCLI_NBCLI_REQUIRE_CONFIRMATION` | `false` | Filter mutations prompt even with `-y` (in non-interactive mode they always fail) |
| `NBCLI_NBCLI_SCHEMA_CACHE` | `true` | Persist OpenAPI/OPTIONS metadata under `<nbcli_dir>/cache/` |
| `NBCLI_NBCLI_SCHEMA_CACHE_TTL` | `86400` | Schema cache lifetime in seconds; stale cache is a fallback |
| `NBCLI_NBCLI_MAX_WORKERS` | `4` | Thread pool size when `pynetbox.threading` is on |
