"""Sub command to filter and act on search results of specified model."""

import json
import sys
from collections.abc import Iterable
from pynetbox.core.query import RequestError
from pynetbox.core.response import Record, RecordSet
from nbcli.commands.base import BaseSubCommand, ExtendAction
from nbcli.core.choices import ChoiceNormalizer
from nbcli.core.errors import EXIT_CONFLICT, EXIT_PARTIAL_FAILURE
from nbcli.core.output import OperationCollector
from nbcli.core.schema import validate_endpoint_filters
from nbcli.commands.tools import NbArgs
from nbcli.core.utils import app_model_by_loc, is_list_of_records, redact_sensitive, rs_limit


class Filter:
    """Filter search and act on results of model."""

    def __init__(
        self,
        netbox,
        model,
        logger,
        args=None,
        dl=False,
        list_all=False,
        count=False,
        delete=False,
        ud=None,
        de=None,
        yes=False,
        operations=None,
        validate=False,
    ):
        """Initialize Filter object."""
        self.model = app_model_by_loc(netbox, model)
        res = netbox.nbcli.rm.get(model)
        self.model_loc = res.model if res else str(model)
        self.logger = logger
        self.yes = yes
        self.action_failed = False
        self.failure_message = None
        self.operations = operations or OperationCollector()
        self.full_count = None
        self.filter_limit = 0
        self.action_type = "read"
        self.count_mode = count
        self.list_all = list_all
        self.disable_limit = dl
        self.validate = bool(validate)

        nba = self._proc_filter_args(netbox, model, args or [], list_all, count)
        if nba is None:
            return

        # env var overrides come through auto_cast() as strings
        filter_limit = int(netbox.nbcli.conf.nbcli.get("filter_limit", 50))
        filter_limit = max(0, filter_limit)
        self.filter_limit = filter_limit

        self.full_count = self._full_count(nba, list_all, count, dl, filter_limit)
        result = self._fetch_result(nba, list_all, count, self.full_count)
        result = self._limit_recordset(
            result,
            dl=dl,
            list_all=list_all,
            count=count,
            filter_limit=filter_limit,
            full_count=self.full_count,
        )
        self._act_on_result(result, netbox, model, delete, ud or [], de or [])

    def _proc_filter_args(self, netbox, model, args, list_all, count):
        """Build filter arguments, or set an empty result when resolution fails."""
        nba = NbArgs(netbox, model=model, validate=self.validate)
        if list_all:
            return nba

        nba.proc(*args)
        self.logger.debug(str(nba))
        if not nba.failed:
            if self.validate:
                validate_endpoint_filters(
                    netbox,
                    model,
                    nba.kwargs,
                    args=nba.args,
                    logger=self.logger,
                )
            nba.kwargs = self._normalize_choice_kwargs(netbox, model, nba.kwargs)
            return nba

        self.result = 0 if count else []
        return None

    def _normalize_choice_kwargs(self, netbox, model, kwargs):
        """Map display labels in exact-choice values back to API values."""
        res = netbox.nbcli.rm.get(model)
        model_loc = res.model if res else str(model)
        normalizer = ChoiceNormalizer(netbox, self.logger)

        def normalize(key, value):
            if isinstance(value, list):
                return [normalizer.normalize(self.model, model_loc, key, item) for item in value]
            return normalizer.normalize(self.model, model_loc, key, value)

        return {key: normalize(key, value) for key, value in kwargs.items()}

    def _full_count(self, nba, list_all, count, dl, filter_limit):
        """Return the total count when it is needed for output or limiting."""
        if count:
            if list_all:
                return self.model.count()
            return self.model.count(*nba.args, **nba.kwargs)
        if not list_all and not dl and filter_limit > 0:
            try:
                return self.model.count(*nba.args, **nba.kwargs)
            except RequestError as err:
                self.logger.warning("Error counting results: %s", err.error)
                return None
        return None

    def _fetch_result(self, nba, list_all, count, full_count):
        """Fetch the requested objects, or return the requested count."""
        if list_all:
            return self.model.all()
        if count:
            return full_count
        return self.model.filter(*nba.args, **nba.kwargs)

    def _log_api_url(self, result):
        """Log the query URL represented by a RecordSet request."""
        api_url = result.request.url + "?"
        for key, value in (result.request.filters or {}).items():
            if isinstance(value, list):
                api_url += "&".join(str(key) + "=" + str(item) for item in value)
            else:
                api_url += str(key) + "=" + str(value)
            api_url += "&"
        self.logger.info(api_url)

    def _limit_recordset(self, result, dl, list_all, count, filter_limit, full_count):
        """Materialize or truncate a RecordSet according to the result limit."""
        if not isinstance(result, RecordSet):
            return result

        self._log_api_url(result)
        limited = (
            not dl
            and not list_all
            and not count
            and filter_limit > 0
            and (full_count is None or full_count > filter_limit)
        )
        if not limited:
            return list(result)

        if full_count is None:
            self.logger.warning(f"Count unavailable. Returning at most {filter_limit} results.")
        else:
            self.logger.warning(f"Returning {filter_limit} of {full_count} results.")
            self.logger.warning(f'use "--dl" to return all {full_count} results.')
        return rs_limit(result, filter_limit)

    def _act_on_result(self, result, netbox, model, delete, ud, de):
        """Apply the requested object action or store the plain result."""
        if not is_list_of_records(result):
            self.result = result
            return

        if delete:
            self.action_type = "delete"
            self.delete(result)
        elif ud:
            self.action_type = "update"
            self._proc_update(result, netbox, model, ud)
        elif de:
            self.action_type = "detail"
            self._proc_detail(result, netbox, model, de)
        else:
            self.result = result

    def _proc_update(self, result, netbox, model, ud):
        """Validate update arguments and apply them to the result objects."""
        ud_nba = NbArgs(netbox, action="patch", model=model)
        ud_nba.proc(*ud)
        if ud_nba.failed:
            self.action_failed = True
            self.failure_message = "Aborting! Could not resolve update arguments."
            self.result = self.failure_message
        elif ud_nba.args:
            self.action_failed = True
            self.failure_message = (
                "Aborting! Update arguments must be keyword or auto-resolve arguments."
            )
            self.result = self.failure_message
        else:
            ud_nba.kwargs = self._normalize_choice_kwargs(netbox, model, ud_nba.kwargs)
            self.update(result, ud_nba)

    def _proc_detail(self, result, netbox, model, de):
        """Validate detail endpoint arguments and query the detail endpoint."""
        de_nba = NbArgs(netbox, model=model)
        de_nba.proc(*de[1:])
        if de_nba.failed:
            self.action_failed = True
            self.failure_message = "Aborting! Could not resolve detail endpoint arguments."
            self.result = self.failure_message
        elif de_nba.args:
            self.action_failed = True
            self.failure_message = (
                "Aborting! Detail endpoint arguments must be keyword or auto-resolve arguments."
            )
            self.result = self.failure_message
        else:
            self.detail(result, de[0], **de_nba.kwargs)

    def delete(self, result):
        """Delete returned results of filter command."""
        assert is_list_of_records(result)
        anslist = list()
        for obj in result:
            anslist.append("{} ({})".format(str(obj), str(obj.id)))
        if self.yes:
            ans = "yes"
        else:
            try:
                ans = input(
                    "Delete {}? ('-y' skips this prompt)\n* {}\n(yes) to delete: ".format(
                        obj.__class__.__name__, "\n* ".join(anslist)
                    )
                )
            except EOFError:
                self.action_failed = True
                self.failure_message = "Aborting! Confirmation required - re-run with '-y'/'--yes'."
                self.result = self.failure_message
                return
        if ans.lower() != "yes":
            self.action_failed = True
            self.failure_message = "Aborting!"
            self.result = self.failure_message
            return

        dellist = list()
        for obj in result:
            objrep = "{} ({})".format(str(obj), str(obj.id))
            try:
                deleted = obj.delete()
            except Exception as exc:
                self.operations.add(
                    self.model_loc,
                    "failed",
                    obj=obj,
                    lookup=objrep,
                    error=exc,
                )
                self.action_failed = True
                self.failure_message = f"Error deleting {objrep}: {exc}"
                dellist.append(self.failure_message)
                self.result = "\n".join(dellist)
                return
            if deleted:
                self.operations.add(self.model_loc, "deleted", obj=obj, lookup=objrep)
                dellist.append("{} Deleted!".format(objrep))
            else:
                self.operations.add(
                    self.model_loc,
                    "failed",
                    obj=obj,
                    lookup=objrep,
                    error="delete returned false",
                )
                dellist.append("Error deleting {}".format(objrep))
        self.action_failed = self.operations.failed
        self.result = "\n".join(dellist)

    def update(self, result, nba):
        """Update returned results of filter command with given update args."""
        assert is_list_of_records(result)
        anslist = list()
        for obj in result:
            anslist.append("{} ({})".format(str(obj), str(obj.id)))
        if self.yes:
            ans = "yes"
        else:
            try:
                ans = input(
                    "Update {} with {}? ('-y' skips this prompt)\n* {}\n(yes) to update: ".format(
                        obj.__class__.__name__,
                        str(redact_sensitive(nba.kwargs)),
                        "\n* ".join(anslist),
                    )
                )
            except EOFError:
                self.action_failed = True
                self.failure_message = "Aborting! Confirmation required - re-run with '-y'/'--yes'."
                self.result = self.failure_message
                return
        if ans.lower() != "yes":
            self.action_failed = True
            self.failure_message = "Aborting!"
            self.result = self.failure_message
            return

        udlist = list()
        for obj in result:
            objrep = "{} ({})".format(str(obj), str(obj.id))
            try:
                updated = obj.update(nba.kwargs)
            except Exception as exc:
                self.operations.add(
                    self.model_loc,
                    "failed",
                    obj=obj,
                    lookup=objrep,
                    error=exc,
                )
                self.action_failed = True
                self.failure_message = f"Error updating {objrep}: {exc}"
                udlist.append(self.failure_message)
                self.result = "\n".join(udlist)
                return
            action = "updated" if updated else "unchanged"
            self.operations.add(self.model_loc, action, obj=obj, lookup=objrep)
            if updated:
                udlist.append("{} Updated!".format(objrep))
            else:
                udlist.append("{} no changes to apply.".format(objrep))
        self.result = "\n".join(udlist)

    def detail(self, result, detail, **kwargs):
        """Return results from detail endpoint."""
        assert is_list_of_records(result)
        self.result = list()
        for obj in result:
            try:
                de = getattr(obj, detail)
            except AttributeError:
                de = getattr(obj, detail.replace("-", "_"))
            if hasattr(de, "list"):
                items = de.list(**kwargs)
            else:
                if kwargs:
                    self.action_failed = True
                    self.failure_message = (
                        "Aborting! Detail endpoint arguments require a queryable detail endpoint."
                    )
                    self.result = self.failure_message
                    return
                items = de
            if items is None:
                continue
            if isinstance(items, (dict, str, bytes, Record)):
                self.result.append(items)
            elif isinstance(items, Iterable):
                self.result.extend(items)
            else:
                self.result.append(items)

    def json_data(self):
        """Return command-specific data for the uniform JSON envelope."""
        if self.action_type in ("delete", "update"):
            return self.operations.data()

        if self.count_mode or isinstance(getattr(self, "result", None), int):
            return {
                "model": self.model_loc,
                "count": self.result if isinstance(getattr(self, "result", None), int) else 0,
            }

        result = getattr(self, "result", [])
        results = list(result) if isinstance(result, list) else []
        returned = len(results)
        if self.full_count is not None:
            truncated = returned < self.full_count
        elif self.list_all or self.disable_limit or self.filter_limit <= 0:
            truncated = False
        else:
            truncated = None
        limit = self.filter_limit if self.filter_limit > 0 and not self.disable_limit else None
        if self.list_all:
            limit = None

        return {
            "model": self.model_loc,
            "count": self.full_count if self.full_count is not None else returned,
            "returned": returned,
            "limit": limit,
            "truncated": truncated,
            "results": results,
        }


class FilterSubCommand(BaseSubCommand):
    """Filter Netbox objects by searchterm and object properties.

    Optionally update and delete objects returned by the filter.
    Control output view and listed columns.
    """

    name = "filter"
    parser_kwargs = dict(help="Filter NetBox objects.")
    view_options = True

    def setup(self):
        """Add argaprse arguments to filter subcommand."""
        self.parser.add_argument("model", help="NetBox model.")

        self.parser.add_argument("args", nargs="*", help="Argument(s) to filter results.")

        self.parser.add_argument(
            "--dl",
            "--disable-limit",
            action="store_true",
            help="Disable limiting number of results returned.",
        )

        obj_meth = self.parser.add_mutually_exclusive_group()

        obj_meth.add_argument(
            "-a", "--all", action="store_true", help="List all object from endpoint."
        )

        obj_meth.add_argument(
            "-c", "--count", action="store_true", help="Return the count of objects in filter."
        )

        obj_meth.add_argument(
            "-D", "--delete", action="store_true", help="Delete Object(s) returned by filter. [WIP]"
        )

        obj_meth.add_argument(
            "--ud",
            "--update",
            nargs="+",
            action=ExtendAction,
            help="Update object(s) returned by filter with given kwargs. [WIP]",
        )

        obj_meth.add_argument(
            "--de",
            "--detail-endpoint",
            nargs="+",
            action=ExtendAction,
            help="List results from detail endpoint With optional kwargs. [WIP]",
        )

        self.parser.add_argument(
            "-y",
            "--yes",
            action="store_true",
            help="Do not prompt for confirmation on delete/update.",
        )

        self.parser.add_argument("--pre", "--stdin-prefix", help="Prefix to add to stdin args.")
        self.parser.add_argument(
            "--no-validate",
            action="store_true",
            help="Disable schema-based filter parameter validation.",
        )

    def run(self):
        """Filter Netbox objects by a searchterm and object properties.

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
        """
        if not sys.stdin.isatty():
            stdin_args = sys.stdin.read().split()
            if self.args.pre:
                stdin_args = ["{}{}".format(self.args.pre, i) for i in stdin_args]
            self.args.args = stdin_args + self.args.args

        nbcli_conf = getattr(self.netbox.nbcli.conf, "nbcli", {})
        if not isinstance(nbcli_conf, dict):
            nbcli_conf = {}
        validate_config = nbcli_conf.get("validate_filters", True)
        if isinstance(validate_config, str):
            validate_config = validate_config.casefold() not in ("0", "false", "no", "off")
        validate = bool(validate_config) and not self.args.no_validate

        nbfilter = Filter(
            self.netbox,
            self.args.model,
            self.logger,
            args=self.args.args or [],
            dl=self.args.dl,
            list_all=self.args.all,
            count=self.args.count,
            delete=self.args.delete,
            ud=self.args.ud or [],
            de=self.args.de or [],
            yes=self.args.yes,
            validate=validate,
        )

        if getattr(nbfilter, "action_failed", False):
            operations = getattr(nbfilter, "operations", None)
            if getattr(operations, "completed", False) is True:
                kind = "partial_failure"
                exit_code = EXIT_PARTIAL_FAILURE
            else:
                kind = "action_failed"
                exit_code = EXIT_CONFLICT
            failure = getattr(nbfilter, "failure_message", None)
            if not isinstance(failure, str):
                failure = str(getattr(nbfilter, "result", "Action failed"))
            self.fail(
                failure,
                kind=kind,
                exit_code=exit_code,
                data=nbfilter.json_data(),
            )

        if self.args.json:
            data = nbfilter.json_data()
            if "results" in data:
                rendered = self.nbprint(data["results"], cols=self.args.cols, string=True)
                data["results"] = json.loads(rendered)
            self.emit_json(data)
            return

        if nbfilter.result or isinstance(nbfilter.result, int):
            self.nbprint(nbfilter.result, cols=self.args.cols)
        else:
            self.logger.warning("No results found")
