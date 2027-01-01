"""Unit tests for helpers in core/utils.py."""

from unittest.mock import MagicMock

from pynetbox.core.response import Record, RecordSet

from nbcli.core.utils import ResMgr, auto_cast, is_list_of_records, rend_table, rs_limit


def test_rend_table_coerces_cells_and_short_rows():
    """Non-string cells and ragged rows must not crash table rendering."""
    table = [["Name", "Size"], ["a"], ["longer", 5]]
    out = rend_table(table)
    lines = out.splitlines()
    assert lines[0].startswith("Name")
    assert lines[1].startswith("a")
    assert "5" in lines[2]


def test_default_alias_strips_one_plural_s():
    """The implicit alias removes a single trailing 's' from the endpoint."""
    rm = ResMgr(**{"dcim.devices": {"lookup": "name"}})
    assert rm.get("device") is not None
    assert rm.get("device").model == "dcim.devices"


def test_literal_fields_parse_per_model():
    """'literal' in a res block lists fields that are never references."""
    rm = ResMgr(
        **{
            "ipam.ip_addresses": {"alias": "address", "literal": ["role"]},
            "dcim.devices": {},
        }
    )
    res = rm.get("address")
    assert res is not None
    assert res.literal == ("role",)
    # models without a literal list get an empty tuple
    assert rm.get("device").literal == ()


def test_literal_scalar_is_normalized():
    """'literal: role' (scalar) behaves like a one-item list."""
    rm = ResMgr(**{"ipam.ip_addresses": {"literal": "role"}})
    assert rm.get("ipam.ip_addresses").literal == ("role",)


def test_auto_cast_basics():
    """auto_cast converts true/false/none/json and leaves the rest alone."""
    assert auto_cast("true") is True
    assert auto_cast("False") is False
    assert auto_cast("none") is None
    assert auto_cast("[1, 2]") == [1, 2]
    assert auto_cast("10") == "10"
    assert auto_cast("dc1") == "dc1"


def test_rend_table_escapes_multiline_cells():
    """Newlines inside cells must not corrupt table row boundaries."""
    out = rend_table([["Name", "Description"], ["x", "line1\nline2"]])

    assert len(out.splitlines()) == 2
    assert "line1\\nline2" in out


def test_mixed_model_records_are_not_a_uniform_record_list():
    """Plain Record instances differ by endpoint even though their Python type matches."""
    api = MagicMock(name="api")
    api.base_url = "http://netbox.example/api"
    endpoint = MagicMock(name="endpoint")
    endpoint.url = "http://netbox.example/api/dcim/devices"
    device = Record(
        {"id": 1, "url": "http://netbox.example/api/dcim/devices/1/"}, api, endpoint
    )
    site = Record(
        {"id": 1, "url": "http://netbox.example/api/dcim/sites/1/"}, api, endpoint
    )

    assert not is_list_of_records([device, site])
    assert is_list_of_records([device, device])


def test_rs_limit_iterates_recordset_without_requiring_slices():
    """pynetbox RecordSet objects are iterators and do not implement slicing."""
    request = MagicMock(name="request")
    request.get.return_value = iter([{"id": 1}, {"id": 2}, {"id": 3}])
    endpoint = MagicMock(name="endpoint")
    endpoint.return_obj.side_effect = lambda data, api, ep: Record(data, api, ep)

    limited = rs_limit(RecordSet(endpoint, request), 2)

    assert [record.id for record in limited] == [1, 2]


def test_rend_table_empty_input_returns_empty_string():
    """Rendering no rows is a no-op, not an IndexError."""
    assert rend_table([]) == ""
    assert rend_table([[]]) == ""


def test_config_bool_coercion():
    """config_bool accepts strings from env-provided config values."""
    from nbcli.core.utils import config_bool

    for truthy in (True, "true", "True", "yes", "on", "1"):
        assert config_bool(truthy) is True
    for falsy in (False, "false", "False", "no", "off", "0", ""):
        assert config_bool(falsy) is False
    assert config_bool(None) is False
    assert config_bool(None, default=True) is True


def test_normalize_for_compare():
    """Nested objects collapse to ids and choice dicts to values."""
    from nbcli.core.utils import normalize_for_compare

    assert normalize_for_compare({"id": 7, "display": "dc1"}) == 7
    assert normalize_for_compare({"value": "active", "label": "Active"}) == "active"
    assert normalize_for_compare([{"id": 1}, {"id": 2}]) == [1, 2]
    assert normalize_for_compare("plain") == "plain"
    assert normalize_for_compare(None) is None
    assert normalize_for_compare({"object_id": 5, "object_type": "dcim.interface"}) == {
        "object_id": 5,
        "object_type": "dcim.interface",
    }


def test_diff_write_kwargs():
    """diff_write_kwargs reports only fields whose normalized values differ."""
    from nbcli.core.utils import diff_write_kwargs

    obj = {
        "description": "old",
        "site": {"id": 7, "display": "dc1"},
        "status": {"value": "active", "label": "Active"},
    }
    diff = diff_write_kwargs(
        obj,
        {
            "description": "new",
            "site": 7,
            "status": "active",
            "tenant": 3,
        },
    )
    assert diff == {
        "description": {"current": "old", "new": "new"},
        "tenant": {"current": None, "new": 3},
    }


def test_diff_write_kwargs_records_and_lists():
    """Diffs normalize list fields element-wise on both sides."""
    from nbcli.core.utils import diff_write_kwargs

    obj = {"tags": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]}
    assert diff_write_kwargs(obj, {"tags": [1, 2]}) == {}
    assert diff_write_kwargs(obj, {"tags": [1, 3]}) == {
        "tags": {"current": [1, 2], "new": [1, 3]}
    }


def test_json_safe_serializes_non_primitives():
    """json_safe converts non-JSON values while preserving structure."""
    import datetime
    import json

    from nbcli.core.utils import json_safe

    data = {
        "when": datetime.date(2024, 1, 2),
        "nested": {"raw": b"bytes", "items": [1, None, {"deep": (1, 2)}]},
    }
    safe = json_safe(data)
    assert safe == {
        "when": "2024-01-02",
        "nested": {"raw": "b'bytes'", "items": [1, None, {"deep": [1, 2]}]},
    }
    json.dumps(safe)


def test_normalize_for_compare_stringifies_non_primitives():
    """A YAML-parsed date compares equal to its API string form."""
    import datetime
    import json

    from nbcli.core.utils import diff_write_kwargs, normalize_for_compare

    assert normalize_for_compare(datetime.date(2024, 1, 2)) == "2024-01-02"
    assert normalize_for_compare("2024-01-02") == "2024-01-02"
    diff = diff_write_kwargs({}, {"when": datetime.date(2024, 1, 2)})
    json.dumps(diff)
    assert diff["when"]["new"] == "2024-01-02"
