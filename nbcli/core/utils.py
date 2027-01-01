"""Define Classes and Functions used throughout nbcli."""

from collections import namedtuple
import copy
from ipaddress import ip_interface
import json
import logging
import os
import re
from itertools import islice
from pathlib import Path
from pynetbox.core.endpoint import Endpoint
from pynetbox.core.response import Record, RecordSet

Resolve = namedtuple("Resolve", ["model", "alias", "lookup", "reply"])
Reply = namedtuple("Reply", ["get", "post", "patch"])


class ResMgr:
    """Store and retrieve Resolve objects."""

    def __init__(self, *args, literal=(), **kwargs):
        """Populate ResMgr with Resolve objects based on args/kwargs."""
        self._res = None
        self._resl = []
        # field names that must never be treated as references (e.g. choice
        # fields whose name collides with another model's alias)
        if isinstance(literal, str):
            literal = (literal,)
        self.literal = tuple(literal or ())

        if args:
            self._res = Resolve(*args)

        for key, value in kwargs.items():
            value = value or {}

            if isinstance(value, dict):
                self._proc_res_data(key, value)
            elif isinstance(value, list):
                for data in value:
                    self._proc_res_data(key, data)

        self._resl = tuple(self._resl)

    def _proc_res_data(self, key, data):
        # copy so pop() calls below don't mutate the caller's data
        data = copy.deepcopy(data)
        model = key
        # naive singularizer: drop one trailing 's' (e.g. devices -> device)
        alias = data.pop("alias", model.split(".")[-1].removesuffix("s"))
        lookup = data.pop("lookup", "name")
        reply = data.pop("reply", {})
        literal = data.pop("literal", ())
        if isinstance(reply, list):
            reply = Reply(
                tuple([tuple(i) for i in reply]),
                tuple([tuple(i) for i in reply]),
                tuple([tuple(i) for i in reply]),
            )
        elif isinstance(reply, dict):
            # tuple-fy
            get = reply.pop("get", (("{}_id".format(alias), "id"),))
            post = reply.pop("post", ((alias, "id"),))
            patch = reply.pop("patch", post)
            reply = Reply(get, post, patch)

        self._resl.append(ResMgr(model, alias, lookup, reply, literal=literal, **data))

    def __repr__(self):
        """."""
        if self._res:
            return str(self._res)
        else:
            rl = list()
            for res in self._resl:
                if res._resl:
                    rl.append("{}*".format(res.model))
                else:
                    rl.append(res.model)
            return "{}({})".format("ResMgr", ", ".join(rl))

    def __iter__(self):
        """Iterate through list of child REsolve objects."""
        return self._resl.__iter__()

    def __getattr__(self, key):
        """Return attribute of Resolve object if defined."""
        if (key in Resolve._fields) and self._res:
            return getattr(self._res, key)

        object.__getattribute__(self, key)

    def get(self, string):
        """Return Resolve object if alias or model matches string."""
        for res in self:
            if res.alias == string:
                return res
            if res.model == string:
                return res
        return None

    def get_endpoint(self, string):
        """Return the unique Resolve object whose endpoint basename matches."""
        matches = [res for res in self if res.model.rsplit(".", 1)[-1] == string]
        if len(matches) == 1:
            return matches[0]
        return None


def options_action_fields(options):
    """Return writable field metadata from a NetBox OPTIONS response."""
    actions = options.get("actions", {}) if isinstance(options, dict) else {}
    if not isinstance(actions, dict):
        return None

    for verb in ("POST", "PUT", "PATCH"):
        fields = actions.get(verb)
        if isinstance(fields, dict) and fields:
            if set(fields.keys()) == {"body"} and isinstance(fields.get("body"), dict):
                fields = fields["body"]
            return fields
    return None


_WRITE_PATH_PART = re.compile(r"^([^\[\]]+)(?:\[(\d+)\])?$")


def _write_path_parts(part):
    """Split one write-path segment into its field name and optional list index."""
    match = _WRITE_PATH_PART.match(part)
    if not match:
        raise ValueError(f"Invalid write path segment: {part!r}")
    name, index = match.groups()
    return name, int(index) if index is not None else None


def is_write_path(key):
    """Return whether key uses nested write-path syntax."""
    return isinstance(key, str) and ("." in key or "[" in key)


def set_write_path(mapping, path, value):
    """Set value in mapping using dotted/indexed write-path syntax.

    Paths such as 'a_terminations[0].object_id' build the nested list/dict
    structure expected by modern NetBox writable fields.
    """
    parts = path.split(".")
    target = mapping
    for position, part in enumerate(parts):
        name, index = _write_path_parts(part)
        final = position == len(parts) - 1

        if index is None:
            if final:
                target[name] = value
                return
            child = target.get(name)
            if not isinstance(child, dict):
                child = {}
                target[name] = child
            target = child
            continue

        items = target.get(name)
        if not isinstance(items, list):
            items = []
            target[name] = items
        while len(items) <= index:
            items.append({})

        if final:
            items[index] = value
            return
        child = items[index]
        if not isinstance(child, dict):
            child = {}
            items[index] = child
        target = child


def assign_write_value(mapping, key, value, action):
    """Assign a write argument, expanding nested write paths for post/patch."""
    if action in ("post", "patch") and is_write_path(key):
        set_write_path(mapping, key, value)
    else:
        mapping[key] = value


SENSITIVE_KEY_PARTS = ("token", "key", "secret", "password")


def config_bool(value, default=False):
    """Coerce a config value (possibly an env-provided string) to bool."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.casefold() not in ("0", "false", "no", "off", "")
    return bool(value)


def normalize_for_compare(value):
    """Normalize a serialized or write-side value for diff comparison.

    Nested object references collapse to their id, choice dicts to their
    value, and lists normalize element-wise so a write kwargs dict can be
    compared against a Record's serialized state.
    """
    if isinstance(value, Record):
        return normalize_for_compare(dict(value))
    if isinstance(value, dict):
        if "id" in value:
            return normalize_for_compare(value["id"])
        if set(value.keys()) == {"value", "label"}:
            return normalize_for_compare(value["value"])
        return {str(key): normalize_for_compare(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_for_compare(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def json_safe(value):
    """Return a JSON-serializable copy of value (non-primitives become str)."""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def diff_write_kwargs(obj, kwargs):
    """Return {key: {current, new}} for kwargs differing from obj state.

    Comparison is best-effort: both sides are normalized so resolved ids
    and choice values compare correctly; anything else falls back to
    plain equality. Keys absent from the object count as changed.
    """
    try:
        current = dict(obj)
    except (TypeError, ValueError, AttributeError):
        current = {}

    diff = {}
    for key, new_value in kwargs.items():
        cur_norm = normalize_for_compare(current.get(key))
        new_norm = normalize_for_compare(new_value)
        if cur_norm != new_norm:
            diff[key] = {"current": cur_norm, "new": new_norm}
    return diff


def redact_sensitive(value):
    """Return a copy of value with sensitive mapping values replaced."""
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if isinstance(key, str) and any(part in key.casefold() for part in SENSITIVE_KEY_PARTS):
                redacted[key] = "***"
            else:
                redacted[key] = redact_sensitive(item)
        return redacted
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive(item) for item in value)
    return value


def view_name(obj):
    """Generate view name based on class, url, or endpoint url."""
    assert isinstance(obj, (Record, Endpoint))

    class_name = obj.__class__.__name__
    model_loc = app_model_loc(obj)

    if class_name not in ["Record", "Endpoint"]:
        return model_loc.split(".")[0].title() + class_name + "View"

    return model_loc.title().replace("_", "").replace(".", "") + "View"


def rend_table(table):
    """Convert 2D array into printable string."""
    if not table or not table[0]:
        return ""

    def cell_text(value):
        return str(value).replace("\r", "\\r").replace("\n", "\\n")

    # get max width for each column
    colw = list()
    for col in range(len(table[0])):
        colw.append(max(len(cell_text(row[col])) for row in table if col < len(row)))

    # build template based on max with for each column
    template = ""
    buff = 2
    for w in colw:
        template += "{:<" + str(w + buff) + "s}"

    return "\n".join(
        # pad short rows and truncate long ones to the header width
        template.format(*([cell_text(c) for c in row] + [""] * len(colw))[: len(colw)]).strip()
        for row in table
    )


def get_nbcli_dir():
    """Return path of nbcli directory."""
    default = Path.home().joinpath(".nbcli")
    return Path(os.environ.get("NBCLI_DIR", str(default)))


def get_nbcli_logger():
    """Return logger object and set level if defined by env var."""
    logging.basicConfig(format="[%(levelname)s](%(name)s): %(message)s")
    logger = logging.getLogger("nbcli")
    env_level = os.environ.get("NBCLI_LOGLEVEL", "WARNING").upper()
    if hasattr(logging, env_level):
        logger.setLevel(getattr(logging, env_level))
    logger.debug("Log level DEBUG set by enviornment.")
    return logger


def auto_cast(string):
    """Convert True, False, and None strings to their type."""
    assert isinstance(string, str)
    if string.lower() == "none":
        return None
    if string.lower() == "true":
        return True
    if string.lower() == "false":
        return False
    if ("{" in string) or ("[" in string):
        try:
            return json.loads(string)
        except Exception:
            return string
    return string


def app_model_loc(obj):
    """Derive pynetbox App and Endpoint names from url/endpoint.url."""
    assert isinstance(obj, (Record, Endpoint))
    if obj.url:
        url = obj.url
    else:
        url = obj.endpoint.url
    parts = url.replace(obj.api.base_url, "").strip("/").split("/")
    # plugin endpoints live under 'plugins/<plugin>/<endpoint>'
    end = 3 if parts[0] == "plugins" else 2
    return ".".join(parts[:end]).replace("-", "_")


def app_model_by_loc(api, loc):
    """Return Endpoint defined by location."""
    assert isinstance(loc, str)
    loc = loc.lower().replace("-", "_")
    res = api.nbcli.rm.get(loc)
    if res:
        loc = res.model
    app_ep = loc.split(".")
    assert len(app_ep) >= 2, "Endpoint must be in format '{APP}.{ENDPOINT}'."
    obj = api
    for part in app_ep:
        obj = getattr(obj, part)
    return obj


def is_list_of_records(result):
    """Determine if list only contains pynetbox Records of the same model."""

    def model_key(record):
        try:
            return app_model_loc(record)
        except (AttributeError, AssertionError):
            endpoint = getattr(record, "endpoint", None)
            return getattr(record, "url", None) or getattr(endpoint, "url", None) or type(record)

    if isinstance(result, list) and (len(result) > 0):
        # check all entries are an instance of Record
        rc = [isinstance(e, Record) for e in result].count(True) == len(result)

        # check all entries are the same Python type and NetBox model
        tc = len(set(type(e) for e in result)) == 1
        mc = len({model_key(e) for e in result}) == 1

        return rc and tc and mc

    else:
        return False


def rs_limit(record_set, result_limit):
    """Limit the number of results in a RecordSet."""
    assert isinstance(record_set, RecordSet)

    return list(islice(record_set, result_limit))


def getter(obj, string):
    """Get attribute or item from object defined by string."""
    assert isinstance(string, str)

    def getitem(o, k):
        try:
            try:
                return o[str(k)]
            except Exception:
                return o[int(k)]
        except Exception:
            return None

    for attr in string.split("."):
        keys = attr.split(":")[1:]
        attr = attr.split(":")[0]
        try:
            obj = getattr(obj, attr)
            for key in keys:
                obj = getitem(obj, key)
        except Exception:
            return None
    return obj


def smart_key(value):
    """Build a sort key ordering IPs (v4 < v6), then numbers, then strings.

    Missing/empty values sort last. Choice-field dicts (or nested records
    exposing 'label'/'value' keys) sort by their label.
    """
    if value is None:
        return (3, "")
    get = getattr(value, "get", None)
    if callable(get) and not isinstance(value, (str, dict)):
        value = value.get("label") or value.get("value") or value
    elif isinstance(value, dict):
        value = value.get("label") or value.get("value") or str(value)
    s = str(value).strip()
    if not s:
        return (3, "")
    try:
        ip = ip_interface(s).ip
        return (0, ip.version, int(ip))
    except ValueError:
        pass
    try:
        return (1, float(s))
    except ValueError:
        return (2, s.casefold())


def sort_records(records, fields):
    """Sort records by the given field specs, in place, and return the list.

    Each spec is an attribute path as accepted by ``getter`` (e.g. 'address',
    'vlan.vid', 'tags:0'). A leading '-' sorts that field descending. Multiple
    fields are applied left to right as primary, secondary, ... sort keys.
    """
    missing_key = smart_key(None)
    for spec in reversed(fields or []):
        if not spec:
            continue
        reverse = spec.startswith("-")
        field = spec[1:] if reverse else spec
        valued = []
        missing = []
        for record in records:
            key = smart_key(getter(record, field))
            if key == missing_key:
                missing.append(record)
            else:
                valued.append((key, record))
        valued.sort(key=lambda item: item[0], reverse=reverse)
        records[:] = [record for _, record in valued] + missing
    return records
