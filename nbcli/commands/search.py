"""Search sub command to emulate Netbox main search bar."""

from concurrent.futures import ThreadPoolExecutor

from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import exception_metadata
from nbcli.core.utils import app_model_by_loc, rs_limit
from nbcli.views.tools import nbprint
from pynetbox.core.query import RequestError

# Plugin model aliases considered safe to search by default with an arbitrary
# string. Some plugin filtersets 500 when q= is passed to non-string or
# non-existent fields (e.g. registrar iana_id, zone_template registry_domain_id).
SAFE_PLUGIN_SEARCH_ALIASES = {
    "plugins.netbox_dns": ["nameserver", "view", "zone", "record", "contact"],
}


class SearchSubCommand(BaseSubCommand):
    """Search Netbox objects with the given searchterm.

    The List of search objects can be modified in:
    $CONF_DIR/user_config.yml
    """

    name = "search"
    parser_kwargs = dict(help="Search Netbox Objects")

    def setup(self):
        """Add parser arguments to search sub command."""
        self.parser.add_argument("obj_type", type=str, nargs="?", help="Object type to search")

        self.parser.add_argument("searchterm", help="Search term")

        self.parser.add_argument(
            "--json", action="store_true", help="Display results as json string."
        )

        self.parser.add_argument(
            "--limit",
            type=int,
            metavar="LIMIT",
            help="Limit number of results per object type (overrides 'nbcli.filter_limit').",
        )

    def run(self):
        """Run a search of Netbox objects and show a table or json view of results.

        Usage Examples:

        - Search all object types for 'server1':
          $ nbcli search server1

        - Search the interface object type for 'eth 1':
          $ nbcli search interface 'eth 1'

        - Search for 'server1' and return json for agent consumption:
          $ nbcli search server1 --json

        - Search only devices for 'server1' and return json:
          $ nbcli search device server1 --json

        - Search all object types for 'server1' and return up to 5 results per type:
          $ nbcli search server1 --limit 5
        """
        self.search_objects = self._load_search_objects()
        self.nbprint = nbprint

        self.search_limit = self.args.limit
        if self.search_limit is None:
            self.search_limit = self.netbox.nbcli.conf.nbcli.get("filter_limit", 50)
        self.search_limit = int(self.search_limit)

        modellist = [self.args.obj_type] if self.args.obj_type else self.search_objects
        self.results = self._search_all(modellist)
        self._run_tail()

    def _load_search_objects(self):
        """Return the configured or default search object list plus safe plugins."""
        configured = self.netbox.nbcli.conf.nbcli.get("search_objects")
        if isinstance(configured, str):
            # a scalar in the config means a single model, not chars
            configured = [configured]
        if not isinstance(configured, list):
            configured = None
        objects = configured or [
            "provider",
            "circuit",
            "site",
            "rack",
            "location",
            "device_type",
            "device",
            "virtual_chassis",
            "cable",
            "power_feed",
            "vrf",
            "prefix",
            "address",
            "vlan",
            "tenant",
            "cluster",
            "virtual_machine",
        ]

        # append safe models from NetBox plugins enabled via 'nbcli.plugins' config
        objects = list(objects)
        for res in self.netbox.nbcli.rm:
            if res.model.startswith("plugins."):
                plugin = ".".join(res.model.split(".")[:2])
                if res.alias in SAFE_PLUGIN_SEARCH_ALIASES.get(plugin, []) and (
                    res.alias not in objects
                ):
                    objects.append(res.alias)
        return objects

    def _search_all(self, modellist):
        """Run search_model over modellist, threaded when enabled."""
        # env var overrides come through auto_cast() as strings
        max_workers = int(self.netbox.nbcli.conf.nbcli.get("max_workers", 4))
        if self.netbox.threading:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                return list(executor.map(self.search_model, modellist))
        return [self.search_model(obj_type) for obj_type in modellist]

    def _run_tail(self):
        """Process collected results and print or emit them."""
        if self.args.obj_type and any(r.get("error") for r in self.results):
            failure = next(r for r in self.results if r.get("error"))
            self.fail(
                'Error searching "%s"',
                self.args.obj_type,
                kind=failure.get("error_kind", "request_error"),
                exit_code=failure.get("exit_code", 1),
                details=failure.get("error_details"),
                data=self.json_data(include_errors=True),
            )

        self.results = [r for r in self.results if r["records"]]
        self.result_count = len(self.results)

        if self.args.json:
            self.emit_json(self.json_data())
            return

        if self.result_count == 0:
            self.logger.warning("No results found")
        else:
            print("")
            for result in self.results:
                print(f"{result['result_str']}\n")

    def search_model(self, obj_type):
        """Search for given model for search term."""
        result_data = {
            "obj_type": obj_type,
            "records": list(),
            "result_str": "",
            "count": 0,
            "returned": 0,
            "limit": self.search_limit if self.search_limit > 0 else None,
            "truncated": False,
            "error": None,
            "error_kind": None,
            "error_details": None,
            "exit_code": 0,
        }

        try:
            model = app_model_by_loc(self.netbox, obj_type)
            if self.search_limit <= 0:
                result = list(model.filter(self.args.searchterm))
            else:
                result = rs_limit(model.filter(self.args.searchterm), self.search_limit)
            if len(result) > 0:
                self._finish_model_result(result_data, obj_type, model, result)

        except AssertionError as err:
            result_data["error"] = str(err)
            result_data["error_kind"] = "invalid_input"
            result_data["error_details"] = {"error": str(err)}
            result_data["exit_code"] = 2
            self.logger.warning('No API endpoint found for "%s".', obj_type)
            self.logger.warning(err)
        except RequestError as err:
            self._record_request_error(result_data, obj_type, err)

        return result_data

    def _finish_model_result(self, result_data, obj_type, model, result):
        """Fill count/truncated metadata and render the human result string."""
        records = list(result)
        result_data["records"] = records
        result_data["returned"] = len(records)
        result_data["count"] = len(records)
        result_data["result_str"] += f"{obj_type.title()}\n{'=' * len(obj_type)}\n"
        result_data["result_str"] += self.nbprint(records, string=True)
        try:
            full_count = model.count(self.args.searchterm)
        except RequestError as err:
            self.logger.warning('Error counting "%s" results: %s', obj_type, err)
            full_count = None
        if full_count is not None:
            result_data["count"] = full_count
            result_data["truncated"] = len(records) < full_count
        elif self.search_limit > 0:
            result_data["truncated"] = None
        if full_count is not None and len(records) < full_count:
            result_data["result_str"] += (
                f"\n*** See all {full_count} results: "
                f"'$nbcli filter {obj_type} {self.args.searchterm} --dl' ***"
            )

    def _record_request_error(self, result_data, obj_type, err):
        """Store semantic RequestError metadata on the model result."""
        result_data["error"] = str(err)
        (
            result_data["error_kind"],
            result_data["exit_code"],
            result_data["error_details"],
        ) = exception_metadata(err)
        if err.req.status_code == 404:
            self.logger.warning('No API endpoint found for "%s".', obj_type)
        else:
            self.logger.warning('Error searching "%s": %s', obj_type, err)

    def json_data(self, include_errors=False):
        """Return search data for the uniform JSON envelope."""
        all_records = list()
        types = list()
        for result in self.results:
            if result.get("error") and not include_errors:
                continue
            for record in result["records"]:
                record_data = dict(record)
                record_data["_nbcli_type"] = result["obj_type"]
                all_records.append(record_data)
            types.append(
                {
                    "model": result["obj_type"],
                    "count": result.get("count", 0),
                    "returned": result.get("returned", 0),
                    "limit": result.get("limit"),
                    "truncated": result.get("truncated"),
                    "error": result.get("error"),
                    "error_type": result.get("error_kind"),
                }
            )

        return {
            "searchterm": self.args.searchterm,
            "count": len(all_records),
            "types": types,
            "results": all_records,
        }
