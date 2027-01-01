# nbcli info

```
$ nbcli info --help
usage: nbcli info [-h] [-v] [-q] [--detailed | --models [MODELS]] [--json]

View Information about nbcli instance.

optional arguments:
  -h, --help         show this help message and exit
  -v, --verbose      Show more logging messages
  -q, --quiet        Show fewer logging messages
  --detailed         Show more detailed info.
  --models [MODELS]  Display detailed info on given model.
  --json             Display information as a JSON envelope.

View Information about nblci instance.

Example Usage:

- Show version info
  $ nbcli info

- Show more detailed info
  $ nbcli info --detailed

- List all supported models
  $ nbcli info --models

- Show information of device model
  $ nbcli info --models device
```

## JSON output

`--json` prints the [uniform envelope](../reference/machine-output.md). `data`
contains `nbcli_version`, `netbox_version`, `pynetbox_version`; `--detailed`
adds `nbcli_dir` and `environment` (secret-looking `NBCLI_*` values are
masked). `--models` returns `{"models": [{alias, model, lookup, endpoint}]}`
or single-model detail `{model, alias, lookup, view_name, api_endpoint}`.
