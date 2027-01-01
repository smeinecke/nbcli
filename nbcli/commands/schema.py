"""Sub command to inspect dynamic NetBox schema metadata."""

from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import EXIT_INVALID_INPUT
from nbcli.core.schema import get_schema_catalog
from nbcli.core.utils import rend_table


class SchemaSubCommand(BaseSubCommand):
    """Display model, field, choice, relation, and filter metadata."""

    name = "schema"
    parser_kwargs = dict(help="Inspect NetBox schema metadata.")

    def setup(self):
        """Add arguments for schema subcommand."""
        self.parser.add_argument("model", nargs="?", help="NetBox model to inspect.")
        self.parser.add_argument(
            "--json", action="store_true", help="Display schema metadata as a JSON envelope."
        )
        cache_opts = self.parser.add_mutually_exclusive_group()
        cache_opts.add_argument(
            "--refresh", action="store_true", help="Refresh cached schema metadata."
        )
        cache_opts.add_argument(
            "--no-cache", action="store_true", help="Do not read or write schema caches."
        )

    def run(self):
        """Show schema metadata for all statically supported models or one model."""
        catalog = get_schema_catalog(self.netbox)
        refresh = self.args.refresh
        use_cache = not self.args.no_cache

        if self.args.model:
            res = self.netbox.nbcli.rm.get(self.args.model)
            if not res:
                self.fail(
                    "Unsupported model: '%s'",
                    self.args.model,
                    kind="invalid_input",
                    exit_code=EXIT_INVALID_INPUT,
                )
            data = catalog.model_metadata(
                res,
                include_options=True,
                refresh=refresh,
                use_cache=use_cache,
            )
            if self.args.json:
                self.emit_json(data)
            else:
                self._print_model(data)
            return

        models = catalog.models(refresh=refresh, use_cache=use_cache)
        data = {"models": models, "schema_stale": catalog.stale}
        if self.args.json:
            self.emit_json(data)
            return

        table = [["Model", "Alias", "Endpoint", "Available", "Filters", "Fields"]]
        for model in models:
            table.append(
                [
                    model["model"],
                    model["alias"],
                    model["endpoint"],
                    str(model["available"]).lower(),
                    str(model["filter_count"]),
                    str(model["field_count"]),
                ]
            )
        print(rend_table(table))

    @staticmethod
    def _print_model(data):
        """Print a compact human-readable model schema summary."""
        print(f"Model: {data['model']}")
        print(f"Alias: {data['alias']}")
        print(f"Lookup: {data['lookup']}")
        print(f"Endpoint: {data['endpoint']}")
        print(f"Available: {str(data['available']).lower()}")
        print(f"Filters: {len(data['filters'])}")
        print(f"Fields: {len(data['fields'])}")
        if data["required_fields"]:
            print("Required: " + ", ".join(data["required_fields"]))
        if data["references"]:
            print("References:")
            for field, reference in sorted(data["references"].items()):
                target = reference.get("model") or reference.get("type") or "unknown"
                suffix = "[]" if reference.get("list") else ""
                print(f"  {field}: {target}{suffix}")
        if data["fields"]:
            print("Writable fields:")
            for field, meta in sorted(data["fields"].items()):
                required = " required" if meta.get("required") else ""
                field_type = ",".join(meta.get("type") or []) or "unknown"
                print(f"  {field}: {field_type}{required}")
