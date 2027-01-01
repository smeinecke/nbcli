# nbcli doctor

```
$ nbcli doctor --help
usage: nbcli doctor [-h] [-v] [-q] [--non-interactive] [--profile NAME] [--json]

Check nbcli configuration, connectivity, and permissions.

optional arguments:
  -h, --help          show this help message and exit
  -v, --verbose       Show more logging messages
  -q, --quiet         Show fewer logging messages
  --non-interactive   Never prompt; commands needing confirmation fail instead.
  --profile NAME      Use the named profile from user_config.yml (or NBCLI_PROFILE).
  --json              Display results as a JSON envelope.
```

`nbcli doctor` preflights everything an automation run depends on, without
needing a working configuration (it never builds a NetBox session, so it can
diagnose broken setups).

## Checks

| check | meaning |
| ----- | ------- |
| `config_file` | `user_config.yml` exists, parses, and is a mapping |
| `profile` | the selected `--profile`/`NBCLI_PROFILE` exists |
| `pynetbox_config` | url and token are configured (token format v1/v2, never the token itself) |
| `reachability` | the instance answers HTTP at all |
| `authentication` | `/api/status/` returns 200 with the token |
| `netbox_version` | server version reported; warns below NetBox 4.x |
| `write_permission` | OPTIONS metadata on `/api/ipam/ip-addresses/` allows `POST` (passes trivially when `read_only` is set) |
| `plugins` | configured `nbcli.plugins` exist on the server |
| `schema_cache` | cached OpenAPI schema is fresh and matches the server version |

Every check reports `pass`, `warn`, `fail`, or `skip` (when a prerequisite
failed). Warnings never affect the exit code.

Note that `write_permission` is a heuristic: NetBox permissions are per model,
so the probe against the IPAM ip-address endpoint can pass although the token
may not write elsewhere (or the reverse).

## Example output

```
$ nbcli doctor
config_file      PASS  - /home/user/.nbcli/user_config.yml
profile          PASS  - using profile 'prod'
pynetbox_config  PASS  - url https://netbox.example.com, v2 token configured
reachability     PASS  - https://netbox.example.com/api/status/ reachable
authentication   PASS  - status 200
netbox_version   PASS  - 4.7.0
write_permission PASS  - token may write (POST allowed)
plugins          PASS  - netbox_dns 1.2.3
schema_cache     WARN  - no cache yet - first schema use will fetch it
```

## JSON output and exit codes

`nbcli doctor --json` reports `data.checks` plus `profile`,
`available_profiles`, `url`, and `netbox_version`. Exit code is `0` when no
check fails; otherwise the semantic code of the first failed check
(`2` config problems, `3` authentication, `1` anything else) with kind
`doctor_failed` - so agents can gate mutation runs on
`nbcli doctor --json` exiting 0.

```bash
nbcli doctor --profile prod --json || exit 1
nbcli --profile prod create objects.yml --json
```
