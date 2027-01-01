"""Sub command to export NetBox objects as create-compatible YAML."""

import sys
import requests
import yaml
from nbcli.commands.base import BaseSubCommand
from nbcli.commands.filter import Filter
from nbcli.core.utils import app_model_by_loc, is_list_of_records, options_action_fields
from pynetbox.core.query import ContentError, Request, RequestError

# Read-only fields rendered by the API that cannot be written back.
SKIP_FIELDS = frozenset(
    [
        "id",
        "url",
        "display",
        "display_url",
        "display_name",
        "created",
        "last_updated",
        "config_context",
        "children",
        "_depth",
    ]
)

# Lookup fields tried, in order, for related objects that cannot be mapped
# to a resolve-reference entry.
LOOKUP_GUESSES = ("name", "model", "prefix", "address", "slug", "display")


class Exporter:
    """Serialize objects to the YAML structure understood by 'nbcli create'."""

    def __init__(self, netbox, model, logger, upsert=False, include_empty=False):
        """Initialize Exporter object."""
        self.netbox = netbox
        self.logger = logger
        self.upsert = upsert
        self.include_empty = include_empty
        self.model = model
        self.res = netbox.nbcli.rm.get(model)
        self.alias = self.res.alias if self.res else model.split(".")[-1]
        self._writable_fields = None
        self._writable_fields_loaded = False

    def _res_for_key(self, key):
        """Return Resolve entry for a field name, like Upsert.proc_data_items does."""
        res = self.res.get(key) if self.res else None
        return res or self.netbox.nbcli.rm.get(key) or self.netbox.nbcli.rm.get_endpoint(key)

    def _res_for_url(self, url):
        """Derive a Resolve entry from a nested object's API url."""
        if not isinstance(url, str):
            return None
        parts = url.replace(self.netbox.base_url, "").strip("/").split("/")
        end = 3 if parts[0] == "plugins" else 2
        return self.netbox.nbcli.rm.get(".".join(parts[:end]).replace("-", "_"))

    def _value(self, key, value, infer_references=True, choice_allowed=True):
        """Convert a single API field value to its create-compatible form."""
        if isinstance(value, list):
            return [self._value(key, item, infer_references, choice_allowed) for item in value]

        if not isinstance(value, dict):
            return value

        if choice_allowed and set(value) == {"value", "label"}:
            # choice field - the 'value' is what the API accepts on write
            return value["value"]

        if not infer_references:
            return {k: self._value(k, v, False, False) for k, v in value.items()}

        if "object_type" in value and "object_id" in value:
            return {"object_type": value["object_type"], "object_id": value["object_id"]}

        key_res = self._res_for_key(key)
        if "url" not in value:
            if key_res and "id" in value and value.get(key_res.lookup) is not None:
                return value[key_res.lookup]
            # plain data mapping (custom_fields, local_context_data, ...)
            return {k: self._value(k, v, False, False) for k, v in value.items()}

        # related object - emit the value create would resolve it by
        res = key_res or self._res_for_url(value.get("url"))
        if res and value.get(res.lookup) is not None:
            return value[res.lookup]

        if value.get("id") is not None:
            # ids always round-trip on the same NetBox instance; lookup guesses
            # do not necessarily match the lookup create would resolve by
            return value["id"]

        for guess in LOOKUP_GUESSES:
            if value.get(guess) is not None:
                return value[guess]
        return None

    def _get_writable_fields(self):
        """Return writable field names from OPTIONS metadata, if available."""
        if self._writable_fields_loaded:
            return self._writable_fields
        self._writable_fields_loaded = True

        try:
            ep = app_model_by_loc(self.netbox, self.res.model if self.res else self.model)
            options = Request(
                base=ep.url,
                token=self.netbox.token,
                http_session=self.netbox.http_session,
            ).options()
        except (
            AttributeError,
            AssertionError,
            ContentError,
            RequestError,
            ValueError,
            requests.RequestException,
        ) as exc:
            self.logger.debug("Could not inspect writable fields for export: %s", exc)
            return None

        post_data = options_action_fields(options)
        if not isinstance(post_data, dict):
            return None

        self._writable_fields = {
            key
            for key, meta in post_data.items()
            if not isinstance(meta, dict) or not meta.get("read_only", False)
        }
        return self._writable_fields

    def serialize_obj(self, obj, include_lookup=False):
        """Return a create-compatible field mapping for a single object."""
        drop = self.res.lookup if self.upsert and self.res and not include_lookup else None
        data = dict()
        writable = self._get_writable_fields()
        for key, value in dict(obj).items():
            if key in SKIP_FIELDS or key.endswith("_count") or key == drop:
                continue
            if writable is not None and key not in writable:
                continue
            value = self._value(key, value)
            if not self.include_empty and value in (None, "", [], {}):
                continue
            data[key] = value
        return data

    def build(self, result):
        """Return the YAML document structure for a list of objects."""
        if self.upsert and self.res:
            keys = []
            seen = set()
            duplicate_key = None
            for obj in result:
                lookup = self._value(self.res.lookup, dict(obj).get(self.res.lookup))
                key = "{}:{}".format(self.alias, lookup)
                if key in seen and duplicate_key is None:
                    duplicate_key = key
                seen.add(key)
                keys.append(key)

            if duplicate_key is not None:
                self.logger.warning(
                    "Duplicate lookup value in '%s'; falling back to list form",
                    duplicate_key,
                )
                return {
                    self.alias: [self.serialize_obj(obj, include_lookup=True) for obj in result]
                }
            return {key: self.serialize_obj(obj) for key, obj in zip(keys, result, strict=True)}

        if self.upsert:
            self.logger.warning(
                "Ignoring --upsert: no resolve reference entry for '%s'", self.alias
            )

        return {self.alias: [self.serialize_obj(obj) for obj in result]}


class ExportSubCommand(BaseSubCommand):
    """Export NetBox objects as YAML for use with 'nbcli create'."""

    name = "export"
    parser_kwargs = dict(help="Export NetBox objects to YAML.")

    def setup(self):
        """Add argparse arguments to export subcommand."""
        self.parser.add_argument("model", help="NetBox model.")

        self.parser.add_argument("args", nargs="*", help="Argument(s) to filter results.")

        self.parser.add_argument(
            "-f",
            "--file",
            type=str,
            help="Write YAML to file instead of stdout.",
        )

        self.parser.add_argument(
            "--upsert",
            action="store_true",
            help="Export as 'model:lookup' mapping so re-import updates existing objects.",
        )

        self.parser.add_argument(
            "-e",
            "--include-empty",
            action="store_true",
            help="Include fields with empty/null values.",
        )

    def run(self):
        """Run command.

        Export matching objects as YAML in the format 'nbcli create' reads.
        Always exports all matching objects - 'filter_limit' is not applied.

        Usage Examples:

        - Export all sites to a YAML file:
          $ nbcli export site -f sites.yml

        - Export IP addresses matching a filter to stdout:
          $ nbcli export address parent=10.0.0.0/24

        - Export devices as an upsert document (re-import updates in place):
          $ nbcli export device --upsert
        """
        nbfilter = Filter(
            self.netbox,
            self.args.model,
            self.logger,
            args=self.args.args or [],
            dl=True,
        )

        if not isinstance(nbfilter.result, list) or (
            nbfilter.result and not is_list_of_records(nbfilter.result)
        ):
            self.logger.warning("No results found")
            return
        if not nbfilter.result:
            self.logger.warning("No results found")

        exporter = Exporter(
            self.netbox,
            self.args.model,
            self.logger,
            upsert=self.args.upsert,
            include_empty=self.args.include_empty,
        )
        data = exporter.build(nbfilter.result)

        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        if self.args.file:
            with open(self.args.file, "w") as fh:
                fh.write(text)
            self.logger.info(
                "Wrote %s %s object(s) to %s",
                len(nbfilter.result),
                exporter.alias,
                self.args.file,
            )
        else:
            sys.stdout.write(text)
