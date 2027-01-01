# nbcli filter

```
$ nbcli filter -h
usage: nbcli filter [-h] [-v] [-q] [--json | --detail] [--view VIEW]
                    [--cols COLS [COLS ...]] [--sort FIELD [FIELD ...]]
                    [--delim SEP] [--nh] [--dl] [-a | -c | -D |
                    --ud UD [UD ...] | --de DE [DE ...]] [-y] [--pre PRE]
                    [--no-validate] model [args ...]

Filter Netbox objects by searchterm and object properties.

Optionally update and delete objects returned by the filter.
Control output view and listed columns.

positional arguments:
  model                 NetBox model.
  args                  Argument(s) to filter results.

options:
  -h, --help            show this help message and exit
  -v, --verbose         Show more logging messages
  -q, --quiet           Show fewer logging messages
  --json                Display results as json string.
  --detail              Display more detailed info for results.
  --view VIEW           View model to use
  --cols COLS [COLS ...]     Custom columns for table output. Also limits the fields of each object in --json output.
  --sort FIELD [FIELD ...]
                        Sort results by attribute path(s) (e.g. 'address', 'vlan.vid'). IP addresses sort numerically; prefix FIELD with '-' for descending (use the --sort=-FIELD form).
  --delim SEP           Separate columns with SEP instead of a padded table (e.g. '|'; escapes like '\t' are decoded).
  --nh, --no-header     Disable header row in results
  --dl, --disable-limit
                        Disable limiting number of results returned.
  -a, --all             List all object from endpoint.
  -c, --count           Return the count of objects in filter.
  -D, --delete          Delete Object(s) returned by filter. [WIP]
  --ud, --update UD [UD ...]
                        Update object(s) returned by filter with given kwargs. [WIP]
  --de, --detail-endpoint DE [DE ...]
                        List results from detail endpoint With optional kwargs. [WIP]
  -y, --yes             Do not prompt for confirmation on delete/update.
  --pre, --stdin-prefix PRE
                        Prefix to add to stdin args.
  --no-validate         Disable schema-based filter parameter validation.

Filter Netbox objects by a searchterm and object properties.

Usage Examples:

- Filter IP Addresses with searchterm '192.168.1.1':
  $ nbcli filter address 192.168.1.1

- Filter devices by serial number using keyword arguments:
  $ nbcli filter device serial=123456

- Filter devices types by manufacturer using auto-resolve arguments: 
  $ nbcli filter device_type manufacturer:ACME

- Update tenant on devices returned by filter:
  $ nbcli filter device name=server1 --ud tenant:tenant2

- Delete IP addresses returned by filter:
  $ nbcli filter address 192.168.1.1 -D
```

The `filter` command is designed to emulate the "list view" of the Netbox web
interface. Results can be refined with a search term, keyword,
"auto-resolve", and "compound-resolve" arguments.

Objects returned by the filter can optionally updated or deleted.

## Basic usage

The simplest way to use the `filter` command is just to pass a search term.
Any argument not containing an `=` or `:` will be considered a search term
argument.

```
nbcli filter device webserver
```

Multiple search terms can be passed to the `filter` command, but only the first
will be used. If your search term needs to contain a space, make sure to wrap
it in quotes.

```
nbcli filter device 'web server'
```

Search term arguments can be mixed and matched with any combination of keyword,
auto-resolve, and compound-resolve arguments to refine your filter.

!!! note
    The `filter` command will limit the number of returned results to 50 by default.
    Adding the `--dl` argument will return all results.

    The default can be changed in the `user_config.yml` file by editing the value for `filter_limit`.
    ```
        nbcli:
          filter_limit: 50
    ```

    This feature can be overridden completely by setting `filter_limit` to `0`

## Keyword arguments

Any argument containing an `=` will be considered a keyword argument in the
form of `key=value`. 

```
nbcli filter device serial=123456
```

!!! warning
    NetBox **silently discards** filter parameters that an endpoint does not
    accept - no error is returned. `nbcli filter address device_role=x`
    would return *every* IP address because `device_role` is not a valid
    `ipam.ip_addresses` filter.

    nbcli protects against this by default: keyword filters (and freeform
    `q`-style search terms) are validated against the connected instance's
    OpenAPI schema **before** the endpoint query runs. An invalid filter
    exits with code `7` and a `filter_validation_error` listing the valid
    parameters - inspect them with `nbcli schema <model> --json`.

    - If schema metadata is unavailable, validation is skipped with a
      warning and the command proceeds (warn-and-continue, never fail-closed).
    - Dynamic custom-field filters (`cf_*`) are always exempt.
    - Disable per-call with `--no-validate`, or globally via
      `nbcli.validate_filters: false` in `user_config.yml`
      (`NBCLI_NBCLI_VALIDATE_FILTERS=false`).

    Watch for similarly-named but distinct endpoints - e.g. device interfaces
    are `interface` (`dcim.interfaces`) while VM interfaces are
    `virtual_interface` (`virtualization.interfaces`) and accept
    `virtual_machine=`; `interface` does not.

!!! note
    Keyword arguments are passed to the given REST API endpoint via
    [pynetbox](https://pynetbox.readthedocs.io/en/latest/endpoint.html#pynetbox.core.endpoint.Endpoint.filter)
    so a familiarity with the Netbox's REST API will help.  
    You can find your Netbox instances API docs at https://your.netbox.url/api/docs  
    You may also want to have a look at 
    [Netbox's Documentation](https://netbox.readthedocs.io/en/stable/rest-api/filtering/)
    on REST API Filtering

Multiple keyword arguments can be passed to the `filter` command and all will
be used to refine the filter.

```
nbcli filter address parent=192.168.1.0/24 status=reserved
```

Some keyword arguments can be "stacked" where multiple values can be passed for
the same key. (This only applies if it is supported by the given parameter of
the REST API endpoint.)

```
nbcli filter address status=dhcp status=reserved
```


## Auto-resolve arguments [WIP]

Any argument containing a `:` will be considered an auto-resolve argument in
the form of `object:name`.

The following will list all devices in rack 1.1

```
nbcli filter device rack:1.1
```

These can also be combined to refine the filter.

```
nbcli filter device rack:1.1 device_type:R840
```

And stacked to include more results

```
nbcli filter device rack:1.1 rack:1.2
nbcli filter device rack:1.1~rack:1.2
```

!!! note
    Behind the sceans, auto-resolve arguments are essantally running another
    `filter` command and passing the `id` values of the results as to the main
    `filter` command.  
    So `nbcli filter device rack:1.1` is running:
    ```
    nbcli filter rack name=1.1
    ```
    and then modifying the origenal `filter` command to be:
    ```
    nbcli filter device rack_id=1
    ```
    For most object types, the  value after the `:`, is applyed to the key `name`.  
    You can override this behavior by inserting a keyword argument after the `:`  
    The following command should return all devices in racks with the status `reserved`:
    ```
    nbcli filter device rack:status=reserved
    ```

    Auto-resolve is scoped to the filtered model - `role:web` on a device
    looks up `dcim.device_roles`, on a rack `dcim.rack_roles`, on a prefix
    or vlan `ipam.roles`. Fields declared `literal` for the model (choice
    fields like `role` on ip addresses) are passed through as plain keyword
    arguments instead - `nbcli filter address role:vip` is equivalent to
    `role=vip`. Choice fields accept both API values and display labels;
    labels are converted through the endpoint's OPTIONS metadata when available.

## Compound-resolve arguments [WIP]

Any argument containing a `::` will be considered a compound-resolve argument
in the form of `object::object:name`.

Compound-resolve arguments take the concept of auto-resolve further, by allowing
you to apply an auto-resolve to an auto-resolve. This allows you to put more
precise constraints on your auto-resolve arguments.

For instance you can list interfaces matching the search term 'eth' only on
devices in rack 1.1.

```
nbcli filter interface eth device::rack:1.1
```


## Modifying results

Results from the filter can be updated or deleted. You will be prompted
to confirm when updating or deleting unless `-y`/`--yes` is given - use it
in scripts and agent pipelines rather than piping `yes`. If the prompt gets
no input at all (e.g. stdin is closed), the command aborts cleanly instead
of modifying anything.

### Updating

Update objects returned by filter.
Values can be updated with keyword arguments and/or auto-resolve arguments.
Choice fields accept both API values (`vip`) and display labels (`VIP`); labels
are converted through the endpoint's OPTIONS metadata when available.

```
$ nbcli filter rack tenant:ENCOM --ud status=reserved 'site:NY DC-1'
Update Racks with {'status': 'reserved', 'site': 2}?
* 1.1 (1)
* 1.2 (2)
(yes) to update: yes
1.1 (1) Updated!
1.2 (2) Updated!
```

### Deleting

Delete objects returned by filter.

```
$ nbcli filter device db -D
Delete Devices?
* db-1 (5)
* db-2 (6)
(yes) to delete: yes
db-1 (5) Deleted!
db-2 (6) Deleted!
```

### Dry-run and mutation guards

`--dry-run` turns `-D`/`--ud` into a plan: every object is reported as
`would_delete`, `would_update` (with a per-field `diff` of `current`/`new`
values), or `would_unchanged`, and nothing is written or prompted:

```
$ nbcli filter device db --ud status=deprecated --dry-run
db-1 (5) Would be updated.
db-2 (6) Would be updated.
```

Guards stop a mutation before it touches objects:

- `--max-objects N` - abort if more than N objects would be affected.
- `--expect-count N` - abort unless exactly N objects would be affected.
- `--allow-all` - required when a mutation runs with **no** filter arguments
  (which would affect every object of the endpoint).

All guards also apply under `--dry-run`, so the full precondition chain can be
validated safely. Guard failures exit `5` with error type `guard_failed`.
Note that mutations act on the *limited* result set - the default
`filter_limit` (50) caps how many objects a single mutation touches unless
`--dl` is given.

`--non-interactive` (or `nbcli.non_interactive` in the config) never prompts:
mutations without `-y` fail with `confirmation_required`, exit `2`. Set
`nbcli.read_only: true` to reject all writes (`read_only`, exit `5`); reads
and `--dry-run` keep working. With `nbcli.require_confirmation: true` the
confirmation prompt is mandatory even when `-y` is passed (and in
non-interactive mode mutations always fail) - useful for production profiles.
It does not apply to `create`/`ipclaim`/`prefixclaim`, which never prompt.

## Detail Endpoint

pynetbox [DetailEndpoint](https://pynetbox.readthedocs.io/en/latest/endpoint.html#pynetbox.core.endpoint.DetailEndpoint)
objects can be access with the `--de` flag.

```
nbcli filter prefix 192.168.1.0/24 --de available_ips
```

## Controlling output

The following optional arguments can change how the results of the filter
command are displayed.

```
  --json                Display results as json string.
  --detail              Display more detailed info for results.
  --view VIEW           View model to use
  --cols COLS [COLS ...]
                        Custom columns for table output.
  --sort FIELD [FIELD ...]
                        Sort results by attribute path(s)
  --delim SEP           Separate columns with SEP instead of a padded table
  --nh, --no-header     Disable header row in results
```

### --json

Prints the uniform [machine-output envelope](../reference/machine-output.md):
`{ok, output_version, command, data, warnings, errors}`. Records live under
`data.results` and are similar to the `results` field of the NetBox API; `data`
also carries `model`, `count`, `returned`, `truncated`, and `limit` so callers
know whether they saw the full set. Update/delete modes use the mutation shape
(`data.operations` + `data.summary`).

When `--cols` is given, each object in `data.results` only contains the
requested attributes (attribute paths like `vlan.vid` and `tags:0` work here
too). Missing attributes are emitted as `null`.

```
$ nbcli filter address '10.30.80.' --json --cols address dns_name
{"command":"filter","data":{"model":"ipam.ip_addresses","count":4,"returned":4,
"limit":50,"truncated":false,"results":[{"address":"10.30.80.1/25",
"dns_name":"opn-k8s-prod-01.example.com"}, ...]},"errors":[],"ok":true,
"output_version":1,"warnings":[]}
```

### --detail  

Display more detailed info for results.


### ---view

Override the default view model for the given object types with one defined by
a [User Custom View](../extend/views.md) or extention, by specifying it's Class
name.

```
nbcli filter device rack:1.1 --view MyDevicesView
```

### --cols

Specify object attributes to display in table view.

```
$ nbcli filter device tenant:ENCOM --cols name rack position device_type
name         rack  position  device_type
chassis-1    1.2   1         A-2U-C
compute-1    1.2   -         A-BL-S
compute-2    1.2   -         A-BL-S
compute-3    1.2   -         A-BL-S
compute-4    1.2   -         A-BL-S
web-1        1.1   2         A-1U-S
web-2        1.1   3         A-1U-S
web-3        1.1   4         A-1U-S
web-proxy-1  1.1   1         A-1U-S
```

!!! tip
    Looking at the json view will give you some insite on what attribues are
    available for a given object type.
    ```
    $ nbcli filter device compute-1 --json | jq
    ```
    or
    ```
    $ nbcli filter device compute-1 --json | python3 -m json.tool
    ```

If the attribute is an instance of another object type, you can `drill into`
that object to grab it's attributes

```
$ nbcli filter device tenant:ENCOM --cols name rack position parent_device parent_device.position parent_device.device_bay
name         rack  position  parent_device  parent_device.position  parent_device.device_bay
chassis-1    1.2   1         -              -                       -
compute-1    1.2   -         chassis-1      1                       1
compute-2    1.2   -         chassis-1      1                       2
compute-3    1.2   -         chassis-1      1                       3
compute-4    1.2   -         chassis-1      1                       4
web-1        1.1   2         -              -                       -
web-2        1.1   3         -              -                       -
web-3        1.1   4         -              -                       -
web-proxy-1  1.1   1         -              -                       -
```

Attributes that hold a list or a dict can be indexed with `:N` (list index)
or `:key` (dict key). Use `.` to keep drilling into the resulting object.

```
$ nbcli filter device tenant:ENCOM --cols name tags:0 tags:1.name custom_fields:env
name         tags:0  tags:1.name  custom_fields:env
chassis-1    core    prod         prod
compute-1    core    prod         prod
```

`--cols` should fail gracefully, so if the attribute does not exist, or is
null, or and empty string the value will be displayed as an `-`

```
$ nbcli filter device tenant:ENCOM --cols name bad_attr bad_attr.child_attr
name         bad_attr  bad_attr.child_attr
chassis-1    -         -
compute-1    -         -
compute-2    -         -
compute-3    -         -
compute-4    -         -
web-1        -         -
web-2        -         -
web-3        -         -
web-proxy-1  -         -
```

### --sort

Sort results by one or more attribute paths (the same paths `--cols`
accepts). IP addresses and prefixes sort numerically (including IPv6),
numbers numerically, everything else alphabetically; missing values sort
last. Prefix a field with `-` for descending order - because of argparse
rules it has to be written as `--sort=-field`. Repeated `--sort` options are
combined, so mixed directions can be written as
`--sort rack position --sort=-address`.

```
$ nbcli filter address '10.30.80.' --sort address
$ nbcli filter device tenant:ENCOM --sort rack position
$ nbcli filter address '10.30.80.' --sort=-address
```

!!! tip
    Alternatively, an `ordering=<field>` keyword argument is passed through to
    the REST API for server-side sorting - this also sorts *before* the
    `filter_limit` is applied, whereas `--sort` sorts the returned results.

### --delim

Join columns with the given separator instead of rendering a padded table -
useful when piping to `cut`, `awk`, or `xargs`. With `--cols`, missing values
are rendered as empty fields; escape sequences like `\t` are decoded.

```
$ nbcli filter address '10.30.80.' --cols address dns_name role description --delim '|' --nh --sort address
10.30.80.1/25|opn-k8s-prod-01.example.com||K8s Network Gateway
10.30.80.4/25|jumphost-k8s-prod.example.com|VIP|
```

Without `--cols` the default view columns are used and missing values render
as `-` like in the table view.

### --nh, --no-header

Allows you to remove the header row in the table view.
(Useful for when piping to another shell command.)
