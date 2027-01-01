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
