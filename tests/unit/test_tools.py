"""Unit tests for NbArgs resolution in commands/tools.py."""

import logging
from importlib.resources import files
from unittest.mock import MagicMock, patch

import pytest

import yaml

from nbcli.commands.tools import NbArgs
from nbcli.core.utils import ResMgr

_RESDICT = yaml.safe_load((files("nbcli.core") / "resolve_reference.yml").read_text())


def _netbox():
    nb = MagicMock(name="netbox")
    nb.nbcli.rm = ResMgr(**_RESDICT)
    nb.nbcli.logger = logging.getLogger("nbcli.test")
    return nb


def test_resolve_with_no_args_returns_empty():
    """An empty resolve must not fall through to an unrestricted filter()."""
    nb = _netbox()
    nb_args = NbArgs(nb)

    nba, result = nb_args.resolve("site")

    assert result == []
    assert nb_args.failed
    nb.dcim.sites.filter.assert_not_called()


def test_ipv6_literal_is_plain_arg():
    """An IPv6 address looks like 'model:value' - it must stay a plain arg."""
    nb = _netbox()
    nb_args = NbArgs(nb)

    nb_args.proc("2001:db8::1/64")

    assert nb_args.args == ["2001:db8::1/64"]
    assert not nb_args.failed


def test_mac_literal_is_plain_arg():
    """MAC addresses contain ':' too - keep them literal."""
    nb = _netbox()
    nb_args = NbArgs(nb)

    nb_args.proc("aa:bb:cc:dd:ee:ff")

    assert nb_args.args == ["aa:bb:cc:dd:ee:ff"]
    assert not nb_args.failed


def test_kwarg_value_may_contain_equals():
    """'k=a=b' should keep the full value instead of dropping the arg."""
    nb = _netbox()
    nb_args = NbArgs(nb)

    nb_args.proc("description=foo=bar")

    assert nb_args.kwargs == {"description": "foo=bar"}
    assert not nb_args.failed


def test_kwarg_value_may_be_empty():
    """'key=' is a valid empty-string value, especially for clearing fields."""
    nb = _netbox()
    nb_args = NbArgs(nb)

    nb_args.proc("description=")

    assert nb_args.kwargs == {"description": ""}
    assert not nb_args.failed


def test_res_arg_value_may_contain_colons():
    """'site:a:b' should filter name='a:b', not split the value."""
    nb = _netbox()
    nb.dcim.sites.filter.return_value = iter([MagicMock(id=5)])
    nb_args = NbArgs(nb)

    nb_args.proc("site:a:b")

    nb.dcim.sites.filter.assert_called_once_with(name="a:b")
    assert nb_args.kwargs == {"site_id": 5}
    assert not nb_args.failed


def test_res_arg_still_resolves():
    """'site:DC1' resolves to the site id as before."""
    nb = _netbox()
    nb.dcim.sites.filter.return_value = iter([MagicMock(id=7)])
    nb_args = NbArgs(nb)

    nb_args.proc("site:DC1")

    nb.dcim.sites.filter.assert_called_once_with(name="DC1")
    assert nb_args.kwargs == {"site_id": 7}
    assert not nb_args.failed


def test_literal_field_colon_becomes_kwarg():
    """'role:vip' on an address is a choice-field value, not an ipam.roles lookup."""
    nb = _netbox()
    nb_args = NbArgs(nb, model="address")

    nb_args.proc("role:vip")

    nb.ipam.roles.filter.assert_not_called()
    assert nb_args.kwargs == {"role": "vip"}
    assert not nb_args.failed


def test_model_scoped_res_arg_prefers_children():
    """'role:X' on a device resolves dcim.device_roles, not global ipam.roles."""
    nb = _netbox()
    nb.dcim.device_roles.filter.return_value = iter([MagicMock(id=9)])
    nb_args = NbArgs(nb, model="device")

    nb_args.proc("role:web")

    nb.dcim.device_roles.filter.assert_called_once_with(name="web")
    nb.ipam.roles.filter.assert_not_called()
    assert nb_args.kwargs == {"role_id": 9}
    assert not nb_args.failed


def test_prefix_role_resolves_ipam_roles_via_child():
    """'role:X' on a prefix resolves ipam.roles via its declared child."""
    nb = _netbox()
    nb.ipam.roles.filter.return_value = iter([MagicMock(id=4)])
    nb_args = NbArgs(nb, model="prefix")

    nb_args.proc("role:prod")

    nb.ipam.roles.filter.assert_called_once_with(name="prod")
    assert nb_args.kwargs == {"role_id": 4}
    assert not nb_args.failed


def test_rack_role_resolves_rack_roles_via_child():
    """'role:X' on a rack resolves dcim.rack_roles via its declared child."""
    nb = _netbox()
    nb.dcim.rack_roles.filter.return_value = iter([MagicMock(id=2)])
    nb_args = NbArgs(nb, model="rack")

    nb_args.proc("role:servers")

    nb.dcim.rack_roles.filter.assert_called_once_with(name="servers")
    assert nb_args.kwargs == {"role_id": 2}
    assert not nb_args.failed


def test_res_arg_without_model_uses_global_alias():
    """Without model context 'role:X' keeps resolving via the global alias."""
    nb = _netbox()
    nb.ipam.roles.filter.return_value = iter([MagicMock(id=4)])
    nb_args = NbArgs(nb)

    nb_args.proc("role:prod")

    nb.ipam.roles.filter.assert_called_once_with(name="prod")
    assert nb_args.kwargs == {"role_id": 4}
    assert not nb_args.failed


def test_tilde_stacks_resolve_values():
    """'rack:1.1~rack:1.2' stacks resolved ids into one filter list."""
    nb = _netbox()
    rack1 = MagicMock(id=1)
    rack2 = MagicMock(id=2)
    nb.dcim.racks.filter.side_effect = [[rack1], [rack2]]
    nb_args = NbArgs(nb)

    nb_args.proc("rack:1.1~rack:1.2")

    assert nb.dcim.racks.filter.call_args_list[0].kwargs == {"name": "1.1"}
    assert nb.dcim.racks.filter.call_args_list[1].kwargs == {"name": "1.2"}
    assert nb_args.kwargs == {"rack_id": [1, 2]}
    assert not nb_args.failed


def test_compound_resolve_returns_only_outermost_reply():
    """Compound resolution must not leak intermediate ids into the target filter."""
    nb = _netbox()
    rack = MagicMock(id=7)
    device = MagicMock(id=9)
    interface = MagicMock(id=11)
    nb.dcim.racks.filter.return_value = iter([rack])
    nb.dcim.devices.filter.return_value = iter([device])
    nb.dcim.interfaces.filter.return_value = iter([interface])
    nb_args = NbArgs(nb)

    nb_args.proc("interface::device::rack:1.1")

    nb.dcim.racks.filter.assert_called_once_with(name="1.1")
    nb.dcim.devices.filter.assert_called_once_with(rack_id=7)
    nb.dcim.interfaces.filter.assert_called_once_with(device_id=9)
    assert nb_args.kwargs == {"interface_id": 11}
    assert not nb_args.failed


def test_resolve_does_not_mutate_constraint_kwargs():
    """Lookup constraints used internally must not leak into the caller's kwargs."""
    nb = _netbox()
    device = MagicMock(id=9)
    nb.dcim.devices.filter.return_value = iter([device])
    constraints = {"rack_id": 7}
    nb_args = NbArgs(nb)

    nb_args.resolve("device", "web", kwargs=constraints)

    nb.dcim.devices.filter.assert_called_once_with(rack_id=7, name="web")
    assert constraints == {"rack_id": 7}
    assert nb_args.kwargs == {"device_id": 9}


def test_multi_match_reference_still_valid_for_get_filters():
    """Multiple matches remain an OR filter for reads; only writes require uniqueness."""
    nb = _netbox()
    site1 = MagicMock(id=1)
    site2 = MagicMock(id=2)
    nb.dcim.sites.filter.return_value = iter([site1, site2])
    nb_args = NbArgs(nb)

    nb_args.proc("site:shared-name")

    assert nb_args.kwargs == {"site_id": [1, 2]}
    assert not nb_args.failed


def test_compound_intermediate_matches_need_not_be_unique_for_writes():
    """Only the final write target must be unique; intermediate OR constraints may broaden."""
    nb = _netbox()
    rack1 = MagicMock(id=1)
    rack2 = MagicMock(id=2)
    device = MagicMock(id=9)
    nb.dcim.racks.filter.return_value = iter([rack1, rack2])
    nb.dcim.devices.filter.return_value = iter([device])
    nb_args = NbArgs(nb, action="patch")

    nb_args.proc("device::rack:1.1")

    nb.dcim.devices.filter.assert_called_once_with(rack_id=[1, 2])
    assert nb_args.kwargs == {"device": 9}
    assert not nb_args.failed


def test_tilde_missing_alternative_does_not_discard_matches():
    """Tilde stacking is an OR; an unmatched alternative must not erase matches."""
    nb = _netbox()
    rack = MagicMock(id=1)
    nb.dcim.racks.filter.side_effect = [[rack], []]
    nb_args = NbArgs(nb)

    nb_args.proc("rack:exists~rack:missing")

    assert nb_args.kwargs == {"rack_id": 1}
    assert not nb_args.failed


def test_tilde_alternatives_are_ambiguous_for_writes_even_when_each_is_unique():
    """Two different write targets matched through OR alternatives must abort."""
    nb = _netbox()
    rack1 = MagicMock(id=1)
    rack2 = MagicMock(id=2)
    nb.dcim.racks.filter.side_effect = [[rack1], [rack2]]
    nb_args = NbArgs(nb, action="patch")

    nb_args.proc("rack:one~rack:two")

    assert nb_args.kwargs == {}
    assert nb_args.failed


@pytest.mark.parametrize(
    ("model", "endpoint_path"),
    [
        ("location", ("dcim", "locations")),
        ("tenant_group", ("tenancy", "tenant_groups")),
        ("inventory_item", ("dcim", "inventory_items")),
    ],
)
def test_parent_reference_uses_same_model_not_region(model, endpoint_path):
    """Self-referential parent fields must not fall through to dcim.regions."""
    nb = _netbox()
    endpoint = getattr(nb, endpoint_path[0])
    for part in endpoint_path[1:]:
        endpoint = getattr(endpoint, part)
    endpoint.filter.return_value = iter([MagicMock(id=6)])
    nb_args = NbArgs(nb, model=model)

    nb_args.proc("parent:Parent")

    endpoint.filter.assert_called_once_with(name="Parent")
    nb.dcim.regions.filter.assert_not_called()
    assert nb_args.kwargs == {"parent_id": 6}


def test_nested_resolve_validates_reference_query():
    """Validation propagates into auto-resolve subqueries when enabled."""
    nb = _netbox()
    site = MagicMock(name="site")
    site.id = 3
    nb.dcim.sites.filter.return_value = [site]

    with patch("nbcli.commands.tools.validate_endpoint_filters") as validate:
        nba, result = NbArgs(nb, validate=True).resolve(
            "site",
            "dc1",
            kwargs={"region_id": 4},
        )

    validate.assert_called_once_with(
        nb,
        "dcim.sites",
        {"region_id": 4, "name": "dc1"},
        logger=nb.nbcli.logger,
    )
    nb.dcim.sites.filter.assert_called_once_with(region_id=4, name="dc1")
    assert result == [site]
    assert nba.kwargs == {"region_id": 4, "name": "dc1"}
