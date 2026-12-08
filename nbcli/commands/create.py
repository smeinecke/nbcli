"""Sub command to create and/or update objects as defined in YAML file."""

import requests
import yaml
from pynetbox.core.query import ContentError, RequestError
from nbcli.core.utils import app_model_by_loc
from nbcli.commands.base import BaseSubCommand
from nbcli.commands.tools import NbArgs


class Upsert:
    """Create and/or Update objects defined in dict."""

    def __init__(self, netbox, logger, model, data, res=None, parent=None):
        """Initialize Upsert object."""
        assert (parent is None) or isinstance(parent, Upsert)

        if isinstance(data, list):
            for d in data:
                if not isinstance(d, dict):
                    logger.error("Skipping non-mapping item for '%s': %r", model, d)
                    continue
                Upsert(netbox, logger, model, d, res=res, parent=parent)
            return

        if not isinstance(data, dict):
            logger.error("'%s' must be a mapping or list of mappings, got %r", model, data)
            return

        self.netbox = netbox
        self.logger = logger
        self.model = model
        self.data = data
        self.parent = parent

        self.res = res or netbox.nbcli.rm.get(self.model.split(":")[0].rstrip("^"))
        assert self.res, f"Unknown model: {self.model}"
        self.ep = app_model_by_loc(self.netbox, self.res.model)
        self.args = None
        self.obj = None
        self.children = list()  # list of tuples (model, data, res)
        self._choices = None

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
            target = self.args if args is None else args
            target.apply_res([self.parent.obj], self._parent_res())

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
        assert len(result) <= 1, (
            f"'{self.model}' matched {len(result)} objects - refine the lookup value"
        )
        if result:
            self.obj = result[0]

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
            self._set_existing_obj(kws, scope_by_parent)
            if self.obj:
                self.args = NbArgs(self.netbox, action="patch")
            else:
                self.args = NbArgs(self.netbox, action="post")
                if self.res.lookup not in self.data:
                    self.args.update(self.res.lookup, kws)
        else:
            lookup_value = self.data.get(self.res.lookup)
            if self._lookup_ready(lookup_value):
                self._set_existing_obj(lookup_value, scope_by_parent)
            action = "patch" if self.obj else "post"
            self.args = NbArgs(self.netbox, action=action)

        self._add_parent_arg()

    def action(self):
        """Perform the create or update action for defined object."""
        for key, value in self.data.items():
            self.proc_data_items(key, value)

        if self.obj:
            self.logger.info("Updating %s with data: %s", str(self.obj), str(self.args.kwargs))
            self.obj.update(self.args.kwargs)
        else:
            self.logger.info("Creating %s with data: %s", self.res.alias, str(self.args.kwargs))
            self.obj = self.ep.create(**self.args.kwargs)

    def _get_choices(self):
        """Return endpoint choice metadata, if the API exposes it."""
        if self._choices is not None:
            return self._choices

        cache = getattr(self.netbox.nbcli, "_nbcli_choices_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self.netbox.nbcli._nbcli_choices_cache = cache
        if self.res.model in cache:
            self._choices = cache[self.res.model]
            return self._choices

        try:
            choices = self.ep.choices()
        except (
            AttributeError,
            ContentError,
            RequestError,
            ValueError,
            requests.RequestException,
        ) as exc:
            self.logger.debug("Could not inspect choices for %s: %s", self.res.model, exc)
            choices = {}
        self._choices = choices if isinstance(choices, dict) else {}
        cache[self.res.model] = self._choices
        return self._choices

    @staticmethod
    def _choice_entries(choices):
        """Normalize supported OPTIONS choice shapes to a list of mappings."""
        if isinstance(choices, dict):
            if "value" in choices or "label" in choices:
                return [choices]
            return [
                choice if isinstance(choice, dict) else {"value": choice_key, "label": str(choice)}
                for choice_key, choice in choices.items()
            ]
        if isinstance(choices, list):
            return [choice for choice in choices if isinstance(choice, dict)]
        return []

    def _normalize_choice_value(self, key, value):
        """Map a choice field display label back to its API value."""
        if not isinstance(value, str) or not value:
            return value

        entries = self._choice_entries(self._get_choices().get(key))
        if not entries:
            return value

        for choice in entries:
            if choice.get("value") == value:
                return value
        for choice in entries:
            choice_label = choice.get("label") or choice.get("display_name")
            if choice_label == value:
                return choice.get("value", value)

        folded = value.casefold()
        for choice in entries:
            choice_value = choice.get("value")
            choice_label = choice.get("label") or choice.get("display_name")
            if (choice_value is not None and str(choice_value).casefold() == folded) or (
                choice_label is not None and str(choice_label).casefold() == folded
            ):
                return choice.get("value", value)
        return value

    def _resolve_tag(self, value):
        """Resolve one tag name or slug to its numeric NetBox id."""
        if isinstance(value, (int, dict)):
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

    def _proc_tags(self, key, value):
        """Resolve tag names/slugs in the universal tags list to ids."""
        if value is None:
            self.args.update(key, [])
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
        self.args.update(key, resolved)

    def proc_data_items(self, key, value):
        """Process individual key, value pair to determine what to do with it."""
        rstr = key.split(":")[0].rstrip("^")
        res = self.res.get(rstr) or self.netbox.nbcli.rm.get(rstr)

        if key == "tags":
            self._proc_tags(key, value)
        elif rstr in self.res.literal:
            # The key is a declared literal field of this model (e.g. the
            # 'role' choice field on ip_addresses) - plain data, never a
            # reference even if another model claims the alias globally.
            self.args.update(key, self._normalize_choice_value(key, value))
        elif res:
            if (":" in key) and (value is None):
                self.children.append((key, {}, res))
            elif isinstance(value, (dict, list)):
                self.children.append((key, value, res))
            elif value is None or rstr in (self.res.alias, self.res.model, self.res.lookup):
                # The key names this object's own model (e.g. 'address' on
                # ipam.ip_addresses) - the value is data, not a reference.
                # An explicit null is also literal data (clears the field on
                # update).
                self.args.update(key, self._normalize_choice_value(key, value))
            else:
                _, result = self.args.resolve(key, value, res=res)
                if not result:
                    self.logger.warning("Could not resolve '%s: %s'", key, value)
        else:
            self.args.update(key, self._normalize_choice_value(key, value))

    def proc_children(self):
        """Run Upsert on any child objects found."""
        for child in self.children:
            model, data, res = child

            Upsert(self.netbox, self.logger, model, data, res=res, parent=self)


class CreateSubCommand(BaseSubCommand):
    """Create and/or Update objects defined in YAML file."""

    name = "create"
    parser_kwargs = dict(help="Create/Update objects with YAML file.")
    default_loglevel = 20

    def setup(self):
        """Add file argument to create subcommand."""
        self.parser.add_argument("file", type=str, help="YAML file.")

    def run(self):
        """Run command.

        See documentation and reference examples.
        https://nbcli.codeberg.page/latest/commands/create/
        https://nbcli.codeberg.page/latest/reference/create-examples/

        Usage Examples:

        - Create/Update objects defined in YAML file
          $ nbcli create file.yml
        """
        with open(self.args.file) as fh:
            self.logger.debug("Reading yaml file")
            data_stream = yaml.safe_load_all(fh.read())

        for data in data_stream:
            if not data:
                # empty document (e.g. a trailing '---' in the file)
                continue
            if not isinstance(data, dict):
                self.logger.error("Skipping non-mapping YAML document: %s", data)
                continue
            self.logger.debug(data)
            for key, value in data.items():
                assert self.netbox.nbcli.rm.get(key.split(":")[0].rstrip("^")), (
                    f"Unknown model '{key.split(':')[0]}' in {self.args.file}"
                )
                Upsert(self.netbox, self.logger, key, value, parent=None)
