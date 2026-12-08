"""Unit tests for the create (Upsert) subcommand."""

import logging
from importlib.resources import files
from unittest.mock import MagicMock, call

import yaml

from nbcli.commands.create import Upsert
from nbcli.core.utils import ResMgr

_RESDICT = yaml.safe_load((files("nbcli.core") / "resolve_reference.yml").read_text())
_LOGGER = logging.getLogger("nbcli.test")


def _netbox():
    """Mock pynetbox API object with a real ResMgr built from resolve_reference.yml."""
    nb = MagicMock(name="netbox")
    nb.nbcli.rm = ResMgr(**_RESDICT)
    nb.nbcli.logger = _LOGGER
    return nb


def _upsert(nb, data):
    for key, value in data.items():
        Upsert(nb, _LOGGER, key, value, parent=None)
    return nb


def _prefix_obj(prefix):
    obj = MagicMock(name="prefix")
    obj.prefix = prefix
    return obj


def test_own_lookup_field_is_literal_data():
    """'address' on an ip_address object is data, not a reference lookup."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses

    _upsert(nb, {"address": [{"address": "10.0.0.1/24", "dns_name": "a.example.com"}]})

    ep.filter.assert_called_once_with(address="10.0.0.1/24")
    ep.create.assert_called_once_with(address="10.0.0.1/24", dns_name="a.example.com")


def test_own_lookup_field_is_literal_data_prefix():
    """'prefix' on a prefix object is data, not a reference lookup."""
    nb = _netbox()
    ep = nb.ipam.prefixes

    _upsert(nb, {"prefix": [{"prefix": "10.0.0.0/24", "status": "active"}]})

    ep.filter.assert_called_once_with(prefix="10.0.0.0/24")
    ep.create.assert_called_once_with(prefix="10.0.0.0/24", status="active")


def test_reference_field_still_resolves():
    """'site' on a device resolves to the existing site's id."""
    nb = _netbox()
    site = MagicMock(name="site")
    site.id = 7
    nb.dcim.sites.filter.return_value = [site]

    _upsert(nb, {"device": [{"name": "web-1", "site": "DC 1"}]})

    nb.dcim.sites.filter.assert_called_once_with(name="DC 1")
    nb.dcim.devices.create.assert_called_once_with(name="web-1", site=7)


def test_self_model_reference_alias_still_resolves():
    """'parent' on a region resolves via the nested self-reference."""
    nb = _netbox()
    parent = MagicMock(name="region")
    parent.id = 3
    nb.dcim.regions.filter.side_effect = [[], [parent]]

    _upsert(nb, {"region": [{"name": "NY", "slug": "ny", "parent": "USA"}]})

    assert nb.dcim.regions.filter.call_args_list == [
        call(name="NY"),
        call(name="USA"),
    ]
    nb.dcim.regions.create.assert_called_once_with(name="NY", slug="ny", parent=3)


def test_unresolvable_reference_warns(caplog):
    """A failed reference resolution warns instead of silently dropping the field."""
    nb = _netbox()
    nb.dcim.sites.filter.return_value = []

    with caplog.at_level(logging.WARNING, logger="nbcli.test"):
        _upsert(nb, {"device": [{"name": "web-1", "site": "Nowhere"}]})

    assert "Could not resolve" in caplog.text
    nb.dcim.devices.create.assert_called_once_with(name="web-1")


def test_upsert_form_patches_existing():
    """'model:lookup' updates the existing object."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    obj = MagicMock(name="address")
    ep.filter.return_value = [obj]

    _upsert(nb, {"address:10.0.0.1/24": {"dns_name": "new.example.com"}})

    ep.filter.assert_called_once_with(address="10.0.0.1/24")
    ep.create.assert_not_called()
    obj.update.assert_called_once_with({"dns_name": "new.example.com"})


def test_upsert_form_creates_missing():
    """'model:lookup' creates the object with the lookup value when missing."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    _upsert(nb, {"address:10.0.0.2/24": {"dns_name": "b.example.com"}})

    ep.create.assert_called_once_with(address="10.0.0.2/24", dns_name="b.example.com")


def test_upsert_form_repeated_lookup_field_stays_scalar():
    """Repeating the lookup field in explicit upsert data must not listify it."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    _upsert(
        nb,
        {"address:10.0.0.2/24": {"address": "10.0.0.2/24", "dns_name": "b.example.com"}},
    )

    ep.create.assert_called_once_with(address="10.0.0.2/24", dns_name="b.example.com")


def test_upsert_form_ipv6_lookup_value():
    """IPv6 addresses survive the 'model:lookup' split."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    _upsert(nb, {"address:2001:db8::1/64": {"status": "active"}})

    ep.filter.assert_called_once_with(address="2001:db8::1/64")
    ep.create.assert_called_once_with(address="2001:db8::1/64", status="active")


def test_nested_address_under_prefix_scopes_lookup_by_parent():
    """Existence check uses the 'parent' filter, not the invalid 'prefix' field."""
    nb = _netbox()
    nb.ipam.prefixes.filter.return_value = [_prefix_obj("10.0.9.0/24")]
    nb.ipam.ip_addresses.filter.return_value = []

    _upsert(
        nb,
        {"prefix:10.0.9.0/24": {"status": "active", "address:10.0.9.1/24": {"dns_name": "x"}}},
    )

    nb.ipam.ip_addresses.filter.assert_called_once_with(parent="10.0.9.0/24", address="10.0.9.1/24")
    nb.ipam.ip_addresses.create.assert_called_once_with(address="10.0.9.1/24", dns_name="x")


def test_nested_address_list_under_prefix():
    """List-form children under a prefix get literal 'address' fields."""
    nb = _netbox()
    nb.ipam.prefixes.filter.return_value = [_prefix_obj("10.0.9.0/24")]
    nb.ipam.ip_addresses.filter.return_value = []

    _upsert(
        nb,
        {
            "prefix:10.0.9.0/24": {
                "address": [
                    {"address": "10.0.9.5/24", "dns_name": "n1"},
                    {"address": "10.0.9.6/24"},
                ]
            }
        },
    )

    assert nb.ipam.ip_addresses.filter.call_args_list == [
        call(parent="10.0.9.0/24", address="10.0.9.5/24"),
        call(parent="10.0.9.0/24", address="10.0.9.6/24"),
    ]
    nb.ipam.ip_addresses.create.assert_has_calls(
        [call(address="10.0.9.5/24", dns_name="n1"), call(address="10.0.9.6/24")]
    )


def test_caret_still_skips_parent_scoping():
    """The 'model:lookup^' escape hatch keeps parent args out of the lookup filter."""
    nb = _netbox()
    nb.ipam.prefixes.filter.return_value = [_prefix_obj("10.0.9.0/24")]
    nb.ipam.ip_addresses.filter.return_value = []

    _upsert(nb, {"prefix:10.0.9.0/24": {"address:10.0.9.2/24^": {}}})

    nb.ipam.ip_addresses.filter.assert_called_once_with(address="10.0.9.2/24")
    nb.ipam.ip_addresses.create.assert_called_once_with(address="10.0.9.2/24")


def test_null_field_is_literal_data():
    """'site: null' is literal data - not a reference that filters all sites."""
    nb = _netbox()

    _upsert(nb, {"device": [{"name": "web-1", "site": None}]})

    nb.dcim.sites.filter.assert_not_called()
    nb.dcim.devices.create.assert_called_once_with(name="web-1", site=None)


def test_run_skips_empty_yaml_documents(tmp_path):
    """A trailing '---' (empty document) must not crash create."""
    import argparse

    from nbcli.commands.create import CreateSubCommand

    yml = tmp_path / "create.yml"
    yml.write_text("region:\n- name: NY\n  slug: ny\n---\n")

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    cmd = CreateSubCommand(subparsers)
    cmd.netbox = _netbox()
    cmd.logger = _LOGGER
    cmd.args = parser.parse_args(["create", str(yml)])

    cmd.run()

    cmd.netbox.dcim.regions.create.assert_called_once_with(name="NY", slug="ny")


def test_literal_role_field_is_data_not_reference():
    """'role: vip' on an address is a choice field - never an ipam.roles lookup."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses

    _upsert(nb, {"address": [{"address": "10.0.0.3/24", "role": "vip"}]})

    nb.ipam.roles.filter.assert_not_called()
    ep.create.assert_called_once_with(address="10.0.0.3/24", role="vip")


def test_role_field_resolves_to_device_role_id():
    """'role: X' on a device resolves via the nested dcim.device_roles entry."""
    nb = _netbox()
    role = MagicMock(name="role")
    role.id = 9
    nb.dcim.device_roles.filter.return_value = [role]

    _upsert(nb, {"device": [{"name": "web-1", "role": "server"}]})

    nb.dcim.device_roles.filter.assert_called_once_with(name="server")
    nb.dcim.devices.create.assert_called_once_with(name="web-1", role=9)


def test_device_role_field_uses_netbox4_name():
    """'device_role: X' resolves and sends 'role' (NetBox 4.x field name)."""
    nb = _netbox()
    role = MagicMock(name="role")
    role.id = 9
    nb.dcim.device_roles.filter.return_value = [role]

    _upsert(nb, {"device": [{"name": "web-1", "device_role": "server"}]})

    nb.dcim.device_roles.filter.assert_called_once_with(name="server")
    nb.dcim.devices.create.assert_called_once_with(name="web-1", role=9)


def test_non_mapping_list_item_skipped(caplog):
    """'region: [foo]' logs an error instead of crashing on .items()."""
    nb = _netbox()

    with caplog.at_level(logging.ERROR, logger="nbcli.test"):
        _upsert(nb, {"region": ["foo"]})

    assert "non-mapping" in caplog.text
    nb.dcim.regions.create.assert_not_called()


def test_scalar_model_data_skipped(caplog):
    """'region: foo' logs an error instead of crashing on .items()."""
    nb = _netbox()

    with caplog.at_level(logging.ERROR, logger="nbcli.test"):
        _upsert(nb, {"region": "foo"})

    assert "must be a mapping" in caplog.text
    nb.dcim.regions.create.assert_not_called()


def test_list_form_updates_existing_lookup_match():
    """List-form objects with their lookup field upsert instead of duplicating."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    obj = MagicMock(name="address")
    ep.filter.return_value = [obj]

    _upsert(nb, {"address": [{"address": "10.30.30.30/25", "dns_name": "new.example.com"}]})

    ep.filter.assert_called_once_with(address="10.30.30.30/25")
    ep.create.assert_not_called()
    obj.update.assert_called_once_with(
        {"address": "10.30.30.30/25", "dns_name": "new.example.com"}
    )


def test_tag_names_resolve_to_ids():
    """Tag names in the universal 'tags' list are resolved before create/update."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    tag1 = MagicMock(name="tag-internal")
    tag1.id = 11
    tag2 = MagicMock(name="tag-production")
    tag2.id = 12
    nb.extras.tags.filter.side_effect = [[tag1], [tag2]]

    _upsert(
        nb,
        {
            "address": [
                {
                    "address": "10.30.30.31/25",
                    "tags": ["Internal", "Production"],
                }
            ]
        },
    )

    assert nb.extras.tags.filter.call_args_list == [
        call(name="Internal"),
        call(name="Production"),
    ]
    ep.create.assert_called_once_with(address="10.30.30.31/25", tags=[11, 12])


def test_tag_slug_fallback_resolves_to_id():
    """A tag value that is not a name is tried as a slug before giving up."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    tag = MagicMock(name="tag-internal")
    tag.id = 11
    nb.extras.tags.filter.side_effect = [[], [tag]]

    _upsert(nb, {"address": [{"address": "10.30.30.32/25", "tags": ["internal"]}]})

    assert nb.extras.tags.filter.call_args_list == [
        call(name="internal"),
        call(slug="internal"),
    ]
    ep.create.assert_called_once_with(address="10.30.30.32/25", tags=[11])


def test_unresolved_tag_skips_tags_field(caplog):
    """An unresolvable tag must not be sent as an invalid string value."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    nb.extras.tags.filter.return_value = []

    with caplog.at_level(logging.WARNING, logger="nbcli.test"):
        _upsert(nb, {"address": [{"address": "10.30.30.36/25", "tags": ["Missing"]}]})

    assert "Skipping 'tags'" in caplog.text
    ep.create.assert_called_once_with(address="10.30.30.36/25")


def test_null_tags_clear_the_relation():
    """'tags: null' clears tags instead of attempting tag resolution."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    _upsert(nb, {"address": [{"address": "10.30.30.37/25", "tags": None}]})

    nb.extras.tags.filter.assert_not_called()
    ep.create.assert_called_once_with(address="10.30.30.37/25", tags=[])


def test_choice_labels_normalize_to_api_values():
    """Display labels shown in table output round-trip to API choice values."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    ep.choices.return_value = {
        "status": [{"value": "active", "display_name": "Active"}],
        "role": [{"value": "vip", "display_name": "VIP"}],
    }

    _upsert(
        nb,
        {"address": [{"address": "10.30.30.33/25", "status": "Active", "role": "VIP"}]},
    )

    ep.create.assert_called_once_with(address="10.30.30.33/25", status="active", role="vip")


def test_choice_label_matches_the_correct_entry():
    """A label must resolve to its own choice, not the first entry in metadata."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    ep.choices.return_value = {
        "status": [
            {"value": "active", "label": "Active"},
            {"value": "deprecated", "label": "Deprecated"},
        ]
    }

    _upsert(nb, {"address": [{"address": "10.30.30.38/25", "status": "Deprecated"}]})

    ep.create.assert_called_once_with(address="10.30.30.38/25", status="deprecated")


def test_unknown_choice_label_passes_through_with_label_metadata():
    """An unmatched value must not be rewritten to the first available choice."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    ep.choices.return_value = {
        "status": [
            {"value": "active", "label": "Active"},
            {"value": "deprecated", "label": "Deprecated"},
        ]
    }

    _upsert(nb, {"address": [{"address": "10.30.30.39/25", "status": "Bogus"}]})

    ep.create.assert_called_once_with(address="10.30.30.39/25", status="Bogus")


def test_choice_mapping_shape_normalizes_to_api_value():
    """A value-to-label choice mapping is normalized as display metadata too."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    ep.choices.return_value = {"status": {"active": "Active"}}

    _upsert(nb, {"address": [{"address": "10.30.30.34/25", "status": "Active"}]})

    ep.create.assert_called_once_with(address="10.30.30.34/25", status="active")


def test_choice_metadata_failure_is_nonfatal():
    """If OPTIONS metadata is unavailable, the original value is sent."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []
    ep.choices.side_effect = ValueError("unexpected OPTIONS response")

    _upsert(nb, {"address": [{"address": "10.30.30.35/25", "status": "Active"}]})

    ep.create.assert_called_once_with(address="10.30.30.35/25", status="Active")


def test_caret_existing_child_applies_parent_args_once():
    """'model:lookup^' must not duplicate parent reply fields on PATCH data."""
    nb = _netbox()
    device_type = MagicMock(name="device_type")
    device_type.id = 5
    nb.dcim.device_types.filter.return_value = [device_type]
    template = MagicMock(name="interface_template")
    nb.dcim.interface_templates.filter.return_value = [template]

    _upsert(
        nb,
        {"device_type:T600": {"interface_template:Mgmt^": {"type": "1000base-t"}}},
    )

    nb.dcim.interface_templates.filter.assert_called_once_with(name="Mgmt")
    update_kwargs = template.update.call_args.args[0]
    assert update_kwargs["device_type"] == 5
