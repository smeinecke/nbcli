# nbcli shell

```
nbcli shell -h
usage: nbcli shell [-h] [-v] [-q] [-c cmd] [-i] [-s {python,ipython}] [script]

Launch Interactive Shell with pynetbox objects preloaded.

positional arguments:
  script                Script to run

options:
  -h, --help            show this help message and exit
  -v, --verbose         Show more logging messages
  -q, --quiet           Show fewer logging messages
  -c cmd                Program passed in as string
  -i                    inspect interactively after running script
  -s, --interactive-shell {python,ipython}
                        Specifies interactive shell to use
```

`script` and `-c` are mutually exclusive. With `-s python`, scripts run with
normal Python script semantics: `__name__` is `__main__`, `sys.argv[0]` is the script path,
and the script directory can be used for sibling imports. With `-i`, the
interactive shell remains open after the script finishes, even if it raises an
exception; without `-i`, script exceptions are command failures.

Example usage:

```
$ nbcli shell -i myscript.py
$ nbcli shell -s python
$ nbcli shell -c 'print(Netbox.version)'
```
