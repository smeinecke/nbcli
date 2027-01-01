"""Sub Command to set up bare nbcli user directory."""

from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import EXIT_INVALID_INPUT
from nbcli.core.utils import app_model_by_loc, rend_table, get_nbcli_dir
from nbcli.views.tools import view_name

from nbcli import __version__ as nbcli_version
from pynetbox import __version__ as pynb_version

from os import environ


class InfoSubCommand(BaseSubCommand):
    """View Information about nbcli instance."""

    name = "info"
    parser_kwargs = dict(help="Display information about nbcli instance.")

    def setup(self):
        """Additional arguments for info command."""
        info_opts = self.parser.add_mutually_exclusive_group()

        info_opts.add_argument("--detailed", action="store_true", help="Show more detailed info.")
        info_opts.add_argument(
            "--models",
            nargs="?",
            default=None,
            const="all",
            help="Display detailed info on given model.",
        )
        self.parser.add_argument(
            "--json", action="store_true", help="Display information as a JSON envelope."
        )

    def run(self):
        """View Information about nblci instance.

        Example Usage:

        - Show version info
          $ nbcli info

        - Show more detailed info
          $ nbcli info --detailed

        - List all supported models
          $ nbcli info --models

        - Show information of device model
          $ nbcli info --models device
        """
        if self.args.models:
            if self.args.models == "all":
                models = []
                table = [["Model", "Lookup", "Endpoint"]]
                for res in self.netbox.nbcli.rm:
                    loc = res.model.replace(".", "/").replace("_", "-")
                    models.append(
                        {
                            "alias": res.alias,
                            "model": res.model,
                            "lookup": res.lookup,
                            "endpoint": loc,
                        }
                    )
                    table.append([res.alias, res.lookup, loc])

                if self.args.json:
                    self.emit_json({"models": models})
                    return
                print(rend_table(table))
                return

            res = self.netbox.nbcli.rm.get(self.args.models)
            if not res:
                self.fail(
                    "Unsupported model: '%s'",
                    self.args.models,
                    kind="invalid_input",
                    exit_code=EXIT_INVALID_INPUT,
                )

            ep = app_model_by_loc(self.netbox, res.model)
            try:
                model_view = view_name(ep)
            except (AssertionError, AttributeError):
                model_view = None
            data = {
                "model": res.model,
                "alias": res.alias,
                "lookup": res.lookup,
                "view_name": model_view,
                "api_endpoint": ep.url,
            }
            if self.args.json:
                self.emit_json(data)
                return
            print(
                f"\nModel: {res.alias}\nLookup: {res.lookup}\n"
                + f"View Name: {model_view}\nAPI Endpoint: {ep.url}\n"
            )
            return

        nbcli_vars = {}
        for key, val in environ.items():
            if not key.startswith("NBCLI_"):
                continue
            if any(s in key.upper() for s in ("TOKEN", "KEY", "SECRET", "PASSWORD")):
                val = "***"
            nbcli_vars[key] = val

        data = {
            "nbcli_version": nbcli_version,
            "netbox_version": self.netbox.version,
            "pynetbox_version": pynb_version,
            "profile": getattr(self.netbox.nbcli.conf, "profile", None),
        }
        if self.args.detailed:
            data["nbcli_dir"] = str(get_nbcli_dir())
            data["environment"] = nbcli_vars

        if self.args.json:
            self.emit_json(data)
            return

        print(
            f"\nnbcli version: {nbcli_version}\n"
            + f"NetBox version: {self.netbox.version}\n"
            + f"pynetbox version: {pynb_version}\n"
        )

        if self.args.detailed:
            print(f"nbcli dir: {get_nbcli_dir()}\n")
            if nbcli_vars:
                print("nbcli environment variables:")
                for key, val in nbcli_vars.items():
                    print(f"\t{key}: {val}")
                print()
