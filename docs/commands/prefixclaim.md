# nbcli prefixclaim

```
$ nbcli prefixclaim -h
usage: nbcli prefixclaim [-h] [-v] [-q] [--non-interactive] --length L
                         [--description DESCRIPTION] [--status STATUS]
                         [--reuse-existing] [--json]
                         prefix

Claim the next available child prefix of a given length.

Allocates server-side via the NetBox available-prefixes endpoint, which
is safe against concurrent allocations. With --reuse-existing, an
existing child prefix matching --length and --description is returned
as unchanged instead of allocating a new one.

positional arguments:
  prefix                Parent prefix to allocate from.

options:
  -h, --help            show this help message and exit
  -v, --verbose         Show more logging messages
  -q, --quiet           Show fewer logging messages
  --non-interactive     Never prompt; commands needing confirmation fail instead.
  --length L            Prefix length of the child prefix to claim.
  --description DESCRIPTION
                        Description for the child prefix.
  --status STATUS       Prefix status (default: active).
  --reuse-existing      Return an existing child prefix matching --length and
                        --description as unchanged instead of allocating.
  --json                Display result as json string.

Usage Examples:

- Claim the next available /25 inside a /24:
  $ nbcli prefixclaim 10.0.0.0/24 --length 25 --description "dc1 loopbacks"

- Idempotent claim (unchanged on re-run):
  $ nbcli prefixclaim 10.0.0.0/24 --length 25 --description "dc1" --reuse-existing
```

## Semantics

- Allocation is delegated to the NetBox `available-prefixes` endpoint, which
  uses a database advisory lock — concurrent claims cannot receive the same
  child prefix.
- `--reuse-existing` requires `--description` (the identity of the claim,
  since prefixes have no natural key). A single child of the parent matching
  the requested `--length` **and** the exact description is returned as
  `unchanged`; zero matches allocates; multiple matches conflict with
  `details.reason` = `ambiguous_existing`, exit `5`.
- `--length` must be longer than the parent prefix length and within the
  address family's bounds.

## JSON output

`--json` prints the [uniform envelope](../reference/machine-output.md) with the
mutation shape plus top-level `id`, `prefix`, `description`. Failures map to
semantic [exit codes](../reference/exit-codes.md) — invalid input `2`, parent
prefix not found `4`, no space left `5`.
