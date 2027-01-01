"""Sub command to create and/or update objects as defined in YAML file."""

import yaml
from nbcli.core.choices import ChoiceNormalizer
from nbcli.core.errors import (
    CommandExit,
    EXIT_CONFLICT,
    EXIT_INVALID_INPUT,
    EXIT_PARTIAL_FAILURE,
    exception_metadata,
)
from nbcli.core.output import OperationCollector
from nbcli.core.utils import (
    app_model_by_loc,
    assign_write_value,
    diff_write_kwargs,
    json_safe,
    redact_sensitive,
)
from nbcli.commands.base import BaseSubCommand
from nbcli.commands.tools import NbArgs


class _PendingParent:
    """Placeholder resolving every attribute to a 'pending' marker."""

    def __getattr__(self, name):
        """Return the pending marker for any attribute lookup."""
        return "<pending>"


class CreateYAMLLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def _construct_unique_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _value_node in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            continue
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise ValueError("Duplicate YAML key %r at line %s" % (key, node.start_mark.line + 1))
        seen.add(key)
    loader.flatten_mapping(node)
    return dict(loader.construct_pairs(node, deep=deep))


CreateYAMLLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_create_yaml(text):
    """Load create YAML documents while rejecting duplicate mapping keys."""
    return yaml.load_all(text, Loader=CreateYAMLLoader)


class Upsert:
    """Create and/or Update objects defined in dict."""

    def __init__(
        self, netbox, logger, model, data, res=None, parent=None, operations=None, dry_run=False
    ):
        """Initialize Upsert object."""
        assert (parent is None) or isinstance(parent, Upsert)

        if operations is None and parent is not None:
            operations = parent.operations
        operations = operations or OperationCollector()
        if parent is not None:
            dry_run = parent.dry_run

        if isinstance(data, list):
            for d in data:
                if not isinstance(d, dict):
                    raise ValueError("non-mapping item for '%s': %r" % (model, d))
                Upsert(
                    netbox,
                    logger,
                    model,
                    d,
                    res=res,
                    parent=parent,
                    operations=operations,
                    dry_run=dry_run,
                )
            return

        if not isinstance(data, dict):
            raise ValueError("'%s' must be a mapping or list of mappings, got %r" % (model, data))

        self.netbox = netbox
        self.logger = logger
        self.model = model
        self.data = data
        self.parent = parent
        self.operations = operations
        self.dry_run = bool(dry_run)
        self._parent_pending = False
        self.lookup = None

        self.res = res or netbox.nbcli.rm.get(self.model.split(":")[0].rstrip("^"))
        assert self.res, f"Unknown model: {self.model}"
        self.ep = app_model_by_loc(self.netbox, self.res.model)
        self.args = None
        self.obj = None
        self.children = list()  # list of tuples (model, data, res)
        self._choice_normalizer = ChoiceNormalizer(netbox, logger)

        self.proc_model()

        self.action()

        self.proc_children()

    def _parent_res(self):
        """Return the resolve entry used to apply this object's parent."""
        if not self.parent:
            return None
        # Match the child entry by alias first, then by model. Matching by
        # model alone is ambiguous when a parent defines several children
        # of the same model (e.g. interface_a/interface_b on a cable).
        return (
            self.parent.res.get(self.res.alias)
            or self.parent.res.get(self.res.model)
            or self.parent.res
        )

    def _add_parent_arg(self, args=None):
        """Apply parent reply fields to an NbArgs object exactly once."""
        if self.parent:
            parent_obj = self.parent.obj
            if parent_obj is None:
                # The parent does not exist yet. For write args (args=None)
                # substitute a pending placeholder so literal reply fields are
                # still applied and derived fields show as '<pending>'.
                # For lookup args (explicit NbArgs) scoping is impossible -
                # the existence check runs unscoped instead.
                if args is not None:
                    self._parent_pending = True
                    return
                parent_obj = _PendingParent()
                self._parent_pending = True
            target = self.args if args is None else args
            target.apply_res([parent_obj], self._parent_res())

    def _lookup_kwargs(self, scope_by_parent):
        """Build filter kwargs for this object's existence check."""
        lookup_args = NbArgs(self.netbox)
        if scope_by_parent:
            self._add_parent_arg(lookup_args)
        return dict(lookup_args.kwargs)

    def _find_existing(self, lookup_value, scope_by_parent):
        """Return existing objects matching this object's lookup value."""
        lookup_kwargs = self._lookup_kwargs(scope_by_parent)
        lookup_kwargs[self.res.lookup] = lookup_value
        return list(self.ep.filter(**lookup_kwargs))

    @staticmethod
    def _lookup_ready(value):
        """Return whether a lookup field value can be used for an upsert query."""
        return value is not None and not isinstance(value, (dict, list))

    def _set_existing_obj(self, lookup_value, scope_by_parent):
        """Set self.obj when exactly one existing object matches the lookup."""
        result = self._find_existing(lookup_value, scope_by_parent)
        if len(result) > 1:
            raise CommandExit(
                f"'{self.model}' matched {len(result)} objects - refine the lookup value",
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={"model": self.res.model, "lookup": lookup_value, "matches": len(result)},
            )
        if result:
            self.obj = result[0]

    def _write_arg(self, key, value):
        """Set a write field, letting explicit object data override inherited data."""
        assign_write_value(self.args.kwargs, key, value, self.args.action)

    def proc_model(self):
        """Process model string (key), and resolve if needed."""
        # A trailing '^' on the model key excludes the parent object's reply
        # args from the lookup (existence check) filter; they are still applied
        # to the create/update data. Only needed when the parent's reply fields
        # are not valid filter parameters on the child's endpoint and no
        # relation-specific child entry exists in resolve_reference.yml.
        scope_by_parent = True
        if self.model.endswith("^"):
            scope_by_parent = False
            self.model = self.model[:-1]

        if ":" in self.model:
            # Pass the lookup value verbatim. Running it through NbArgs.proc()
            # would mangle values containing ':' or '=' (e.g. IPv6 addresses).
            _, kws = self.model.split(":", 1)
            self.lookup = kws
            self._set_existing_obj(kws, scope_by_parent)
            if self.obj:
                self.args = NbArgs(self.netbox, action="patch")
            else:
                self.args = NbArgs(self.netbox, action="post")
            self._add_parent_arg()
            if not self.obj and self.res.lookup not in self.data:
                self._write_arg(self.res.lookup, kws)
        else:
            lookup_value = self.data.get(self.res.lookup)
            if self._lookup_ready(lookup_value):
                self.lookup = lookup_value
                self._set_existing_obj(lookup_value, scope_by_parent)
            action = "patch" if self.obj else "post"
            self.args = NbArgs(self.netbox, action=action)
            self._add_parent_arg()

    def action(self):
        """Perform the create or update action for defined object."""
        try:
            for key, value in self.data.items():
                self.proc_data_items(key, value)

            if self.dry_run:
                self._dry_run_action()
                return

            if self.obj:
                self.logger.info(
                    "Updating %s with data: %s",
                    str(self.obj),
                    str(redact_sensitive(self.args.kwargs)),
                )
                changed = self.obj.update(self.args.kwargs)
                action = "updated" if changed else "unchanged"
            else:
                self.logger.info(
                    "Creating %s with data: %s",
                    self.res.alias,
                    str(redact_sensitive(self.args.kwargs)),
                )
                self.obj = self.ep.create(**self.args.kwargs)
                action = "created"
            self.operations.add(
                self.res.model,
                action,
                obj=self.obj,
                lookup=self.lookup,
            )
        except Exception as exc:
            self.operations.add(
                self.res.model,
                "failed",
                obj=self.obj,
                lookup=self.lookup,
                error=exc,
            )
            raise

    def _dry_run_action(self):
        """Record the action that would be taken without writing."""
        details = {}
        if self.obj:
            diff = diff_write_kwargs(self.obj, self.args.kwargs)
            action = "would_update" if diff else "would_unchanged"
            if diff:
                details["diff"] = diff
            self.logger.info(
                "Would update %s with data: %s",
                str(self.obj),
                str(redact_sensitive(self.args.kwargs)),
            )
        else:
            action = "would_create"
            details["resolved"] = json_safe(redact_sensitive(dict(self.args.kwargs)))
            self.logger.info(
                "Would create %s with data: %s",
                self.res.alias,
                str(redact_sensitive(self.args.kwargs)),
            )
        if self._parent_pending:
            details["parent_resolution"] = "pending"
        self.operations.add(
            self.res.model,
            action,
            obj=self.obj,
            lookup=self.lookup,
            **details,
        )

    def _normalize_choice_value(self, key, value):
        """Map a choice field display label back to its API value."""
        return self._choice_normalizer.normalize(self.ep, self.res.model, key, value)

    def _resolve_tag(self, value):
        """Resolve one tag name or slug to its numeric NetBox id."""
        if isinstance(value, dict) or (isinstance(value, int) and not isinstance(value, bool)):
            return value
        if not isinstance(value, str):
            self.logger.warning("Could not resolve tag %r", value)
            return None

        tag_res = self.netbox.nbcli.rm.get("tag")
        if not tag_res:
            self.logger.warning("No resolve reference entry for tags")
            return None

        ep = app_model_by_loc(self.netbox, tag_res.model)
        result = list(ep.filter(**{tag_res.lookup: value}))
        if not result and tag_res.lookup != "slug":
            result = list(ep.filter(slug=value))

        if len(result) == 1:
            return result[0].id
        if len(result) > 1:
            self.logger.warning("Tag '%s' is ambiguous (%s matches)", value, len(result))
        else:
            self.logger.warning("Could not resolve tag '%s'", value)
        return None

    @staticmethod
    def _is_scalar_list(value):
        """Return whether value is a list containing no nested objects."""
        return isinstance(value, list) and all(not isinstance(item, (dict, list)) for item in value)

    def _proc_reference_id(self, key, value, res):
        """Apply an already-numeric reference id using the write reply mapping."""
        reply_items = getattr(res.reply, self.args.action) or ()
        mapped = []
        has_id = False
        for reply_key, reply_attr in reply_items:
            if reply_attr == "id":
                mapped.append((reply_key, value))
                has_id = True
            elif (
                isinstance(reply_attr, str)
                and reply_attr.startswith("~")
                and reply_attr.endswith("~")
            ):
                mapped.append((reply_key, reply_attr.strip("~")))

        if not has_id:
            self.logger.warning("'%s' is not writable as a reference id", key)
            return
        for reply_key, reply_value in mapped:
            self._write_arg(reply_key, reply_value)

    def _proc_reference(self, key, value, res):
        """Resolve one scalar reference and apply it only when unambiguous."""
        if isinstance(value, int) and not isinstance(value, bool):
            self._proc_reference_id(key, value, res)
            return

        resolver = NbArgs(self.netbox, action=self.args.action)
        _, result = resolver.resolve(key, value, res=res)
        if len(result) == 1:
            for reply_key, reply_value in resolver.kwargs.items():
                self._write_arg(reply_key, reply_value)
        elif result:
            self.logger.warning(
                "Could not resolve '%s: %s' unambiguously (%s matches)",
                key,
                value,
                len(result),
            )
        else:
            self.logger.warning("Could not resolve '%s: %s'", key, value)

    def _proc_reference_list(self, key, value, res):
        """Resolve scalar lookup values for a many-to-many reference to ids."""
        resolved = []
        failed = False
        for item in value:
            if isinstance(item, int) and not isinstance(item, bool):
                resolved.append(item)
                continue
            if not isinstance(item, str):
                self.logger.warning("Could not resolve '%s' list item %r", key, item)
                failed = True
                continue

            resolver = NbArgs(self.netbox, action=self.args.action)
            _, result = resolver.resolve(key, item, res=res)
            if len(result) == 1:
                resolved.append(result[0].id)
            else:
                if result:
                    self.logger.warning(
                        "Could not resolve '%s: %s' unambiguously (%s matches)",
                        key,
                        item,
                        len(result),
                    )
                else:
                    self.logger.warning("Could not resolve '%s: %s'", key, item)
                failed = True

        if failed:
            self.logger.warning(
                "Skipping '%s' because at least one reference could not be resolved", key
            )
            return
        self._write_arg(key, resolved)

    def _proc_tags(self, key, value):
        """Resolve tag names/slugs in the universal tags list to ids."""
        if value is None:
            self._write_arg(key, [])
            return

        items = value if isinstance(value, list) else [value]
        resolved = []
        failed = False
        for item in items:
            tag = self._resolve_tag(item)
            if tag is None:
                failed = True
            else:
                resolved.append(tag)

        if failed:
            self.logger.warning("Skipping '%s' because at least one tag could not be resolved", key)
            return
        self._write_arg(key, resolved)

    def proc_data_items(self, key, value):
        """Process individual key, value pair to determine what to do with it."""
        rstr = key.split(":")[0].rstrip("^")
        res = self.res.get(rstr) or self.netbox.nbcli.rm.get(rstr)
        if not res and self._is_scalar_list(value):
            res = self.netbox.nbcli.rm.get_endpoint(rstr)

        if key == "tags":
            self._proc_tags(key, value)
        elif rstr in self.res.literal:
            # The key is a declared literal field of this model (e.g. the
            # 'role' choice field on ip_addresses) - plain data, never a
            # reference even if another model claims the alias globally.
            self._write_arg(key, self._normalize_choice_value(key, value))
        elif res:
            if self._is_scalar_list(value):
                self._proc_reference_list(key, value, res)
            elif (":" in key) and (value is None):
                self.children.append((key, {}, res))
            elif isinstance(value, (dict, list)):
                self.children.append((key, value, res))
            elif value is None or rstr in (self.res.alias, self.res.model, self.res.lookup):
                # The key names this object's own model (e.g. 'address' on
                # ipam.ip_addresses) - the value is data, not a reference.
                # An explicit null is also literal data (clears the field on
                # update).
                self._write_arg(key, self._normalize_choice_value(key, value))
            else:
                self._proc_reference(key, value, res)
        else:
            self._write_arg(key, self._normalize_choice_value(key, value))

    def proc_children(self):
        """Run Upsert on any child objects found."""
        for child in self.children:
            model, data, res = child

            Upsert(
                self.netbox,
                self.logger,
                model,
                data,
                res=res,
                parent=self,
                operations=self.operations,
            )


class CreateSubCommand(BaseSubCommand):
    """Create and/or Update objects defined in YAML file."""

    name = "create"
    parser_kwargs = dict(help="Create/Update objects with YAML file.")
    default_loglevel = 20

    def setup(self):
        """Add file argument to create subcommand."""
        self.parser.add_argument("file", type=str, help="YAML file.")
        self.parser.add_argument(
            "--json", action="store_true", help="Display mutation results as a JSON envelope."
        )
        self.parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Resolve references and report would_create/would_update/"
            "would_unchanged operations with diffs, without writing.",
        )

    def run(self):
        """Run command.

        See documentation and reference examples.
        https://nbcli.codeberg.page/latest/commands/create/
        https://nbcli.codeberg.page/latest/reference/create-examples/

        Usage Examples:

        - Create/Update objects defined in YAML file
          $ nbcli create file.yml
        """
        dry_run = self.args.dry_run
        if not dry_run:
            self.enforce_writable()

        with open(self.args.file) as fh:
            self.logger.debug("Reading yaml file")
            data_stream = load_create_yaml(fh.read())

        operations = OperationCollector()

        def ops_data():
            data = operations.data()
            if dry_run:
                data["dry_run"] = True
            return data

        try:
            for data in data_stream:
                if not data:
                    # empty document (e.g. a trailing '---' in the file)
                    continue
                if not isinstance(data, dict):
                    raise ValueError("non-mapping YAML document: %r" % (data,))
                self.logger.debug(redact_sensitive(data))
                for key, value in data.items():
                    model = key.split(":")[0].rstrip("^")
                    res = self.netbox.nbcli.rm.get(model)
                    if not res:
                        self.fail(
                            "Unknown model '%s' in %s",
                            model,
                            self.args.file,
                            kind="invalid_input",
                            exit_code=EXIT_INVALID_INPUT,
                            data=ops_data(),
                        )
                    Upsert(
                        self.netbox,
                        self.logger,
                        key,
                        value,
                        parent=None,
                        operations=operations,
                        dry_run=dry_run,
                    )
        except CommandExit as exc:
            exc.data = ops_data()
            raise
        except Exception as exc:
            kind, exit_code, details = exception_metadata(exc)
            if operations.completed:
                exit_code = EXIT_PARTIAL_FAILURE
                kind = "partial_failure"
            self.fail(
                "%s: %s",
                type(exc).__name__,
                str(exc),
                kind=kind,
                exit_code=exit_code,
                details=details,
                data=ops_data(),
            )

        if self.args.json:
            self.emit_json(ops_data())
