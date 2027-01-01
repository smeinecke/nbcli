"""Unit tests for Formatter output options in views/tools.py."""

import json

from pynetbox.core.response import Record

from nbcli.core.utils import smart_key, sort_records
from nbcli.views.tools import Formatter


def _rec(values):
    return Record(values, None, None)


def _addr(last_octet, dns_name=""):
    return _rec(
        {
            "id": last_octet,
            "address": f"10.30.80.{last_octet}/24",
            "dns_name": dns_name,
        }
    )


def test_smart_key_orders_ips_numerically():
    """IP strings must order by value, not lexically ('.9' < '.10')."""
    keys = [smart_key(f"10.30.80.{o}/24") for o in (9, 10, 100)]
    assert keys[0] < keys[1] < keys[2]


def test_smart_key_groups_ips_numbers_strings_empty():
    """Sort order: IPs < numbers < strings < empty/missing."""
    assert smart_key("10.0.0.1") < smart_key("::1")
    assert smart_key("::1") < smart_key("5")
    assert smart_key("5") < smart_key("abc")
    assert smart_key("abc") < smart_key("")
    assert smart_key("") == smart_key(None)


def test_smart_key_uses_choice_label():
    """Dicts/records with a 'label' key sort by that label."""
    assert smart_key({"value": "b", "label": "a"}) < smart_key({"value": "a", "label": "b"})


def test_sort_records_by_ip_and_desc():
    """sort_records applies field specs; '-' prefix reverses that key."""
    records = [_addr(100), _addr(9), _addr(10)]

    sort_records(records, ["address"])
    assert [r.address for r in records] == [
        "10.30.80.9/24",
        "10.30.80.10/24",
        "10.30.80.100/24",
    ]

    sort_records(records, ["-address"])
    assert records[0].address == "10.30.80.100/24"


def test_sort_records_missing_values_last():
    """Records missing the sort field sort after all valued records."""
    records = [_addr(10), _rec({"id": 99, "dns_name": "no-addr"})]
    sort_records(records, ["address"])
    assert records[-1].dns_name == "no-addr"


def test_sort_records_missing_values_last_when_descending():
    """Missing values stay last even when the sort direction is reversed."""
    missing = _rec({"id": 99, "dns_name": "no-addr"})
    records = [missing, _addr(10), _addr(9)]

    sort_records(records, ["-address"])

    assert [r.address for r in records[:2]] == ["10.30.80.10/24", "10.30.80.9/24"]
    assert records[-1] is missing


def test_device_type_view_is_registered():
    """The built-in device-type table view must be importable from nbcli.views."""
    import nbcli.views as views

    assert views.DcimDeviceTypesView.__name__ == "DcimDeviceTypesView"


def test_formatter_json_cols_limits_fields():
    """--json --cols emits only the requested attribute paths."""
    out = Formatter(
        [_addr(15, "db.example.com")],
        json_view=True,
        cols=["address", "dns_name", "missing"],
    ).string
    data = json.loads(out)

    assert data == [{"address": "10.30.80.15/24", "dns_name": "db.example.com", "missing": None}]


def test_formatter_json_cols_sorts_ips():
    """--json --cols --sort produces IP-ordered trimmed objects."""
    out = Formatter(
        [_addr(100), _addr(9)],
        json_view=True,
        cols=["address"],
        sort=["address"],
    ).string

    assert [d["address"] for d in json.loads(out)] == [
        "10.30.80.9/24",
        "10.30.80.100/24",
    ]


def test_formatter_delim_joins_view_cells():
    """--delim renders sep-joined rows with empty cells for missing values."""
    records = [_addr(15, "db.example.com")]
    out = Formatter(
        records,
        sep="|",
        cols=["address", "dns_name", "description"],
    ).string

    assert out == "address|dns_name|description\n10.30.80.15/24|db.example.com|"


def test_formatter_delim_no_header():
    """--nh drops the header row in delimited output."""
    records = [_addr(15)]
    out = Formatter(
        records,
        sep="|",
        cols=["address", "dns_name"],
        disable_header=True,
    ).string

    assert out == "10.30.80.15/24|"


def test_formatter_delim_accepts_tuple_cols():
    """Tuple columns use their custom header and attribute path in delimited output."""
    out = Formatter(
        [_addr(15, "db.example.com")],
        sep="|",
        cols=[("Address", "address"), ("DNS", "dns_name")],
    ).string

    assert out == "Address|DNS\n10.30.80.15/24|db.example.com"


def test_formatter_json_accepts_tuple_cols():
    """Tuple columns use their custom header as the trimmed json key."""
    out = Formatter(
        [_addr(15, "db.example.com")],
        json_view=True,
        cols=[("Address", "address"), ("DNS", "dns_name")],
    ).string

    assert json.loads(out) == [{"Address": "10.30.80.15/24", "DNS": "db.example.com"}]


def test_formatter_invalid_programmatic_view_model_falls_back():
    """A non-class programmatic view_model must fall back to BaseView, not crash."""
    out = Formatter([_addr(15)], view_model=object()).string

    assert "ID" in out
    assert "15" in out


def test_formatter_accepts_programmatic_view_class():
    """A valid BaseView subclass remains usable as a programmatic view_model."""
    from nbcli.views.tools import BaseView

    class AddrView(BaseView):
        def table_view(self):
            self.add_col("Only Address", self.get_attr("address"))

    out = Formatter([_addr(15)], view_model=AddrView).string

    assert "Only Address" in out
    assert "10.30.80.15/24" in out


def test_formatter_delim_escapes_multiline_cells():
    """Newlines inside delimited cells must not create fake extra rows."""
    record = _rec({"id": 1, "address": "10.30.80.15/24", "description": "line1\nline2"})
    out = Formatter([record], sep="|", cols=["address", "description"]).string

    assert len(out.splitlines()) == 2
    assert "line1\\nline2" in out


def test_formatter_delim_escapes_multiline_default_view_cells():
    """Newlines in programmatic/default view cells must not create fake rows."""
    from nbcli.views.tools import BaseView

    class DescView(BaseView):
        def table_view(self):
            self.add_col("Address", self.get_attr("address"))
            self.add_col("Description", self.get_attr("description"))

    record = _rec({"id": 1, "address": "10.30.80.15/24", "description": "line1\nline2"})
    out = Formatter([record], sep="|", view_model=DescView).string

    assert len(out.splitlines()) == 2
    assert "line1\\nline2" in out


def test_literal_string_none_is_not_rendered_as_missing():
    """Only actual None/empty values may be rendered as the missing-value marker."""
    out = Formatter([_rec({"id": 1, "name": "None"})], cols=["name"]).string
    assert "None" in out
