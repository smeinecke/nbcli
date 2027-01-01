# nbcli ipclaim

```
$ nbcli ipclaim -h
usage: nbcli ipclaim [-h] [-v] [-q] [--non-interactive] [--address IP]
                     [--description DESCRIPTION] [--status STATUS]
                     [--reuse-existing] [--json]
                     prefix fqdn

Claim the next free (or a given) IP address within a NetBox prefix.

Creates an ipam.ip_addresses object carrying a dns_name; on NetBox
installations with netbox-dns IPAM coupling enabled, managed A/PTR
records are created automatically.

positional arguments:
  prefix                Prefix to claim the address in.
  fqdn                  DNS name (FQDN) for the address.

options:
  -h, --help            show this help message and exit
  -v, --verbose         Show more logging messages
  -q, --quiet           Show fewer logging messages
  --non-interactive     Never prompt; commands needing confirmation fail instead.
  --address IP          Specific IP to claim (default: server-side next available).
  --description DESCRIPTION
                        Description for the IP address.
  --status STATUS       IP address status (default: active).
  --reuse-existing      Return an existing matching claim as unchanged instead of
                        failing; conflicting claims still fail.
  --json                Display result as json string.

Usage Examples:

- Claim the next free address in a prefix:
  $ nbcli ipclaim 192.168.1.0/24 host1.example.com

- Claim a specific address:
  $ nbcli ipclaim 192.168.1.0/24 host2.example.com --address 192.168.1.10

- Claim with a description:
  $ nbcli ipclaim 192.168.1.0/24 host3.example.com --description "web server"

- Idempotent claim (unchanged on re-run):
  $ nbcli ipclaim 192.168.1.0/24 host3.example.com --reuse-existing
```

## Race-safe allocation

Without `--address`, allocation is delegated to the NetBox
`available-ips` endpoint, which takes a database lock server-side — concurrent
claims cannot receive the same address. With `--address`, the explicit create
is also protected by NetBox's allocation locks (v3.3.7+), and nbcli keeps its
client-side checks (`in prefix`, `usable host`, `not in use`) for clearer
errors.

## Idempotent claims

`--reuse-existing` makes `ipclaim` safe to retry (agent loops, CI jobs):

- The FQDN already has an address in the prefix (scoped to the prefix's VRF)
  → the existing object is returned as an `unchanged` operation, exit `0`.
- With `--address`, the existing claim must match the requested address;
  a mismatch is a conflict, exit `5`, with `details.reason` =
  `address_mismatch` plus `existing`/`requested` in the error details.
- Without `--reuse-existing`, an existing FQDN claim is a conflict, exit `5`,
  `details.reason` = `fqdn_already_claimed`; an occupied `--address` gives
  `reason` = `address_in_use`.

## JSON output

`--json` prints the [uniform envelope](../reference/machine-output.md) with the
mutation shape: `data.operations`/`data.summary` record `created` or
`unchanged`, plus top-level `id`, `address`, `dns_name`. Failures map to
semantic [exit codes](../reference/exit-codes.md) — invalid input `2`, prefix
not found `4`, FQDN/address already claimed `5`.
