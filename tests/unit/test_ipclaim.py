"""Unit tests for the ipclaim and ipblocks subcommands."""

import argparse
import ipaddress
import json
import logging
import types
from unittest.mock import MagicMock

import pytest

from nbcli.commands.ipblocks import IpBlocksSubCommand
from nbcli.commands.ipclaim import IpClaimSubCommand


def _command(cls, argv):
    """Build a subcommand with parsed args, a mock netbox session and a logger."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = cls(subparsers)
    command.args = parser.parse_args([cls.name.lower()] + argv)
    command.netbox = MagicMock()
    command.logger = logging.getLogger("nbcli.test")
    return command


def test_ipblocks_has_pick_option():
    """The ipblocks parser should accept --pick."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = IpBlocksSubCommand(subparsers)
    option_strings = [
        option for action in command.parser._actions for option in action.option_strings
    ]
    assert "--pick" in option_strings
    assert "--ongoing" in option_strings


def test_ipblocks_pick_output(capsys):
    """--pick prints the first COUNT free IPs from one contiguous block."""
    command = _command(IpBlocksSubCommand, ["192.168.1.0/29", "--pick", "2"])
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    used = MagicMock()
    used.address = "192.168.1.1/29"
    command.netbox.ipam.ip_addresses.filter.return_value = iter([used])

    command.run()

    out = capsys.readouterr().out
    assert out == "192.168.1.2\n192.168.1.3\n"


@pytest.mark.parametrize("option", ["--ongoing", "--pick", "--limit"])
@pytest.mark.parametrize("value", ["0", "-1"])
def test_ipblocks_count_options_must_be_positive(option, value):
    """Count-valued ipblocks options reject zero and negative values."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    IpBlocksSubCommand(subparsers)

    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["ipblocks", "192.168.1.0/24", option, value])

    assert excinfo.value.code == 2


def test_ipclaim_parser_options():
    """The ipclaim parser should accept the documented options."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = IpClaimSubCommand(subparsers)
    option_strings = [
        option for action in command.parser._actions for option in action.option_strings
    ]
    for option in ("--address", "--description", "--status", "--json"):
        assert option in option_strings


def _prefix_mock(command, prefix_id=1, vrf=None):
    """Build a prefix mock wired to the command's api/http_session mocks."""
    prefix = MagicMock(id=prefix_id)
    prefix.vrf = vrf
    prefix.endpoint = command.netbox.ipam.prefixes
    prefix.api = command.netbox
    return prefix


def _available_ips_response(command, created):
    """Make the mocked http_session answer an available-ips POST."""
    response = MagicMock()
    response.ok = True
    response.json.return_value = created
    command.netbox.http_session.post.return_value = response


def test_ipclaim_creates_first_free(capsys):
    """ipclaim without --address allocates the first free host server-side."""
    command = _command(
        IpClaimSubCommand,
        ["192.168.1.0/24", "host1.example.com", "--description", "test host"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([])
    _available_ips_response(command, {"id": 42, "address": "192.168.1.2/24"})
    command.netbox.plugins.netbox_dns.records.filter.return_value = iter([MagicMock()])

    command.run()

    command.netbox.ipam.ip_addresses.create.assert_not_called()
    args, kwargs = command.netbox.http_session.post.call_args
    assert "available-ips" in args[0]
    assert kwargs["json"] == {
        "dns_name": "host1.example.com",
        "status": "active",
        "description": "test host",
    }
    assert "192.168.1.2/24" in capsys.readouterr().out


def test_ipclaim_specific_address():
    """--address claims the given IP with the prefix's mask."""
    command = _command(
        IpClaimSubCommand, ["192.168.1.0/24", "host2.example.com", "--address", "192.168.1.10"]
    )
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]
    result = MagicMock()
    result.address = "192.168.1.10/24"
    command.netbox.ipam.ip_addresses.create.return_value = result
    command.netbox.plugins.netbox_dns.records.filter.return_value = iter([MagicMock()])

    command.run()

    command.netbox.ipam.ip_addresses.create.assert_called_once_with(
        address="192.168.1.10/24",
        dns_name="host2.example.com",
        status="active",
        description="",
    )


def test_ipclaim_rejects_used_address(caplog):
    """--address fails when the IP is already in use."""
    command = _command(
        IpClaimSubCommand, ["192.168.1.0/24", "host3.example.com", "--address", "192.168.1.5"]
    )
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    used = MagicMock()
    used.address = "192.168.1.5/24"
    command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([used])]

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 5
    command.netbox.ipam.ip_addresses.create.assert_not_called()
    assert "already in use" in caplog.text


def test_ipclaim_rejects_address_outside_prefix(caplog):
    """--address fails when the IP is not in the prefix."""
    command = _command(
        IpClaimSubCommand, ["192.168.1.0/24", "host4.example.com", "--address", "10.0.0.5"]
    )
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 2
    command.netbox.ipam.ip_addresses.create.assert_not_called()
    assert "not in prefix" in caplog.text


def test_ipclaim_rejects_claimed_fqdn(caplog):
    """ipclaim fails when the FQDN is already claimed."""
    command = _command(IpClaimSubCommand, ["192.168.1.0/24", "host5.example.com"])
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    existing = MagicMock()
    existing.address = "192.168.1.9/24"
    command.netbox.ipam.ip_addresses.filter.return_value = iter([existing])

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 5
    command.netbox.ipam.ip_addresses.create.assert_not_called()
    assert "already claimed" in caplog.text


def test_ipclaim_network_addresses_not_usable(caplog):
    """--address rejects network and broadcast addresses."""
    for addr in ("192.168.1.0", "192.168.1.255"):
        command = _command(
            IpClaimSubCommand, ["192.168.1.0/24", "host6.example.com", "--address", addr]
        )
        command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
        command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]

        with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
            with pytest.raises(SystemExit) as excinfo:
                command.run()

        assert excinfo.value.code == 2
        command.netbox.ipam.ip_addresses.create.assert_not_called()
    assert "not a usable host" in caplog.text


def test_ipclaim_slash31_all_addresses_usable():
    """On a /31 link both addresses are usable hosts (RFC 3021)."""
    for addr in ("192.168.1.0", "192.168.1.1"):
        command = _command(
            IpClaimSubCommand, ["192.168.1.0/31", "ptp.example.com", "--address", addr]
        )
        command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
        command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]
        result = MagicMock()
        result.id = 1
        result.address = f"{addr}/31"
        command.netbox.ipam.ip_addresses.create.return_value = result

        command.run()

        command.netbox.ipam.ip_addresses.create.assert_called_once_with(
            address=f"{addr}/31",
            dns_name="ptp.example.com",
            status="active",
            description="",
        )


def test_ipclaim_ipv6_last_address_is_usable():
    """The last address of an IPv6 network is usable - IPv6 has no broadcast."""
    command = _command(
        IpClaimSubCommand,
        ["2001:db8::/126", "v6.example.com", "--address", "2001:db8::3"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]
    result = MagicMock()
    result.id = 1
    result.address = "2001:db8::3/126"
    command.netbox.ipam.ip_addresses.create.return_value = result

    command.run()

    command.netbox.ipam.ip_addresses.create.assert_called_once_with(
        address="2001:db8::3/126",
        dns_name="v6.example.com",
        status="active",
        description="",
    )


def test_ipblocks_invalid_prefix_exits_nonzero():
    """Invalid ipblocks input is a command failure, not a successful empty run."""
    command = _command(IpBlocksSubCommand, ["not-a-prefix"])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 2


def test_ipclaim_invalid_prefix_exits_nonzero():
    """Invalid ipclaim input is a command failure, not a successful empty run."""
    command = _command(IpClaimSubCommand, ["not-a-prefix", "host.example.com"])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 2


def test_ipblocks_missing_prefix_exits_nonzero():
    """A missing authoritative prefix is a command failure, not empty success."""
    command = _command(IpBlocksSubCommand, ["192.0.2.0/24"])
    command.netbox.ipam.prefixes.filter.return_value = []

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 4


def test_ipblocks_pick_without_suitable_block_exits_nonzero(monkeypatch):
    """--pick is imperative; failure to pick must not look like success."""
    command = _command(IpBlocksSubCommand, ["192.168.1.0/29", "--pick", "4"])
    command.netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([])
    monkeypatch.setattr("nbcli.commands.ipblocks.find_free_blocks", lambda hosts, used: [])

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 5


def test_ipclaim_assigns_prefix_vrf_to_claimed_address():
    """Claiming from a VRF prefix must create the address in that VRF."""
    command = _command(IpClaimSubCommand, ["192.168.1.0/24", "vrf-host.example.com"])
    vrf = MagicMock(id=7)
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command, vrf=vrf)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([])
    _available_ips_response(command, {"id": 5, "address": "192.168.1.1/24"})
    command.netbox.plugins.netbox_dns.records.filter.return_value = iter([MagicMock()])

    command.run()

    assert command.netbox.http_session.post.call_args.kwargs["json"]["vrf"] == 7


def test_used_addresses_are_scoped_to_prefix_vrf():
    """Occupancy checks must not mix global and VRF address namespaces."""
    from nbcli.core.ipam import used_address_ints

    netbox = MagicMock()
    vrf = MagicMock(id=7)
    netbox.ipam.ip_addresses.filter.return_value = iter([])

    used_address_ints(netbox, ipaddress.ip_network("192.168.1.0/24"), vrf=vrf)
    assert netbox.ipam.ip_addresses.filter.call_args.kwargs["vrf_id"] == 7

    netbox.ipam.ip_addresses.filter.reset_mock()
    used_address_ints(netbox, ipaddress.ip_network("192.168.1.0/24"), vrf=None)
    assert netbox.ipam.ip_addresses.filter.call_args.kwargs["vrf_id"] == "null"


def test_ipblocks_json_envelope(capsys):
    """ipblocks --json returns prefix context and structured free blocks."""
    command = _command(IpBlocksSubCommand, ["192.168.1.0/29", "--json"])
    command.netbox.ipam.prefixes.filter.return_value = [
        types.SimpleNamespace(id=1, vrf=None)
    ]
    used = MagicMock()
    used.address = "192.168.1.1/29"
    command.netbox.ipam.ip_addresses.filter.return_value = iter([used])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "ipblocks"
    assert payload["data"]["prefix"] == "192.168.1.0/29"
    assert payload["data"]["count"] == 1
    assert payload["data"]["results"] == [
        {"start": "192.168.1.2", "end": "192.168.1.6", "size": 5}
    ]


def test_ipclaim_json_envelope(capsys):
    """ipclaim --json reports the created address as a mutation operation."""
    command = _command(
        IpClaimSubCommand,
        ["192.168.1.0/24", "host-json.example.com", "--address", "192.168.1.7", "--json"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [
        types.SimpleNamespace(id=1, vrf=None)
    ]
    command.netbox.ipam.ip_addresses.filter.side_effect = [[], iter([])]
    result = types.SimpleNamespace(id=8, address="192.168.1.7/24")
    command.netbox.ipam.ip_addresses.create.return_value = result
    command.netbox.plugins.netbox_dns.records.filter.return_value = []

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "ipclaim"
    assert payload["data"]["id"] == 8
    assert payload["data"]["address"] == "192.168.1.7/24"
    assert payload["data"]["summary"]["created"] == 1
    assert payload["data"]["operations"][0]["action"] == "created"


def _existing_address(addr_id=9, address="192.168.1.9/24", dns_name="host5.example.com"):
    """Build a mock for an existing claimed address."""
    obj = MagicMock()
    obj.id = addr_id
    obj.address = address
    obj.dns_name = dns_name
    return obj


def test_ipclaim_reuse_existing_returns_unchanged(capsys):
    """--reuse-existing returns the existing claim as unchanged."""
    command = _command(
        IpClaimSubCommand, ["192.168.1.0/24", "host5.example.com", "--reuse-existing", "--json"]
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([_existing_address()])

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["id"] == 9
    assert payload["data"]["address"] == "192.168.1.9/24"
    assert payload["data"]["operations"][0]["action"] == "unchanged"
    command.netbox.ipam.ip_addresses.create.assert_not_called()
    command.netbox.http_session.post.assert_not_called()


def test_ipclaim_reuse_existing_matching_address(capsys):
    """--reuse-existing + matching --address is also unchanged."""
    command = _command(
        IpClaimSubCommand,
        ["192.168.1.0/24", "host5.example.com", "--reuse-existing", "--address", "192.168.1.9"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([_existing_address()])

    command.run()

    out = capsys.readouterr().out
    assert "192.168.1.9/24" in out


def test_ipclaim_reuse_existing_address_mismatch(caplog):
    """--reuse-existing + mismatched --address is a distinct conflict."""
    command = _command(
        IpClaimSubCommand,
        ["192.168.1.0/24", "host5.example.com", "--reuse-existing", "--address", "192.168.1.10"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([_existing_address()])

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 5
    assert "not requested address" in caplog.text


def test_ipclaim_existing_lookup_scoped_to_vrf():
    """The existing-FQDN lookup is scoped to the prefix's VRF."""
    command = _command(IpClaimSubCommand, ["192.168.1.0/24", "vrf.example.com", "--address", "192.168.1.10"])
    vrf = MagicMock(id=7)
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command, vrf=vrf)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter([])
    result = MagicMock()
    result.id = 1
    result.address = "192.168.1.10/24"
    command.netbox.ipam.ip_addresses.create.return_value = result
    command.netbox.plugins.netbox_dns.records.filter.return_value = iter([MagicMock()])

    command.run()

    first_call = command.netbox.ipam.ip_addresses.filter.call_args_list[0]
    assert first_call.kwargs["vrf_id"] == 7
    assert first_call.kwargs["dns_name"] == "vrf.example.com"


def test_ipclaim_read_only_rejected():
    """read_only config blocks ipclaim with exit 5."""
    command = _command(IpClaimSubCommand, ["192.168.1.0/24", "ro.example.com"])
    command.netbox.nbcli.conf = types.SimpleNamespace(nbcli={"read_only": True})

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 5


from nbcli.commands.prefixclaim import PrefixClaimSubCommand


def test_prefixclaim_parser_options():
    """The prefixclaim parser accepts the documented options."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = PrefixClaimSubCommand(subparsers)
    option_strings = [
        option for action in command.parser._actions for option in action.option_strings
    ]
    for option in ("--length", "--description", "--status", "--reuse-existing", "--json"):
        assert option in option_strings


def test_prefixclaim_allocates_via_available_prefixes(capsys):
    """prefixclaim POSTs to the parent's available-prefixes endpoint."""
    command = _command(
        PrefixClaimSubCommand,
        ["10.0.0.0/16", "--length", "24", "--description", "dc1 access"],
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    _available_ips_response(command, {"id": 12, "prefix": "10.0.5.0/24"})

    command.run()

    args, kwargs = command.netbox.http_session.post.call_args
    assert "available-prefixes" in args[0]
    assert kwargs["json"] == {
        "prefix_length": 24,
        "description": "dc1 access",
        "status": "active",
    }
    assert "10.0.5.0/24" in capsys.readouterr().out


def test_prefixclaim_reuse_existing_unchanged(capsys):
    """--reuse-existing returns the matching child prefix as unchanged."""
    command = _command(
        PrefixClaimSubCommand,
        ["10.0.0.0/16", "--length", "24", "--description", "dc1", "--reuse-existing", "--json"],
    )
    command.netbox.ipam.prefixes.filter.side_effect = [
        [_prefix_mock(command)],
        iter([types.SimpleNamespace(id=33, prefix="10.0.9.0/24", description="dc1")]),
    ]

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["id"] == 33
    assert payload["data"]["prefix"] == "10.0.9.0/24"
    assert payload["data"]["operations"][0]["action"] == "unchanged"
    command.netbox.http_session.post.assert_not_called()


def test_prefixclaim_reuse_requires_description(caplog):
    """--reuse-existing without --description is invalid input."""
    command = _command(
        PrefixClaimSubCommand, ["10.0.0.0/16", "--length", "24", "--reuse-existing"]
    )

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 2
    assert "requires --description" in caplog.text


def test_prefixclaim_invalid_length(caplog):
    """--length must be larger than the parent and within family bounds."""
    for bad in ("8", "16", "33"):
        command = _command(
            PrefixClaimSubCommand, ["10.0.0.0/16", "--length", bad]
        )
        with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
            with pytest.raises(SystemExit) as excinfo:
                command.run()
        assert excinfo.value.code == 2
    assert "Invalid length" in caplog.text


def test_prefixclaim_reuse_ambiguous_conflict(caplog):
    """Multiple matching child prefixes are an ambiguity conflict."""
    command = _command(
        PrefixClaimSubCommand,
        ["10.0.0.0/16", "--length", "24", "--description", "dc1", "--reuse-existing"],
    )
    children = [
        types.SimpleNamespace(id=1, prefix="10.0.1.0/24", description="dc1"),
        types.SimpleNamespace(id=2, prefix="10.0.2.0/24", description="dc1"),
    ]
    command.netbox.ipam.prefixes.filter.side_effect = [
        [_prefix_mock(command)],
        iter(children),
    ]

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 5
    assert "Multiple child prefixes" in caplog.text


def test_ipclaim_reuse_existing_ambiguous_claims(caplog):
    """--reuse-existing with several claims for the FQDN conflicts."""
    command = _command(
        IpClaimSubCommand, ["192.168.1.0/24", "host5.example.com", "--reuse-existing"]
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter(
        [
            _existing_address(addr_id=9, address="192.168.1.9/24"),
            _existing_address(addr_id=10, address="192.168.1.10/24"),
        ]
    )

    with caplog.at_level(logging.CRITICAL, logger="nbcli.test"):
        with pytest.raises(SystemExit) as excinfo:
            command.run()

    assert excinfo.value.code == 5
    assert "multiple addresses" in caplog.text


def test_ipclaim_reuse_existing_matches_second_claim(capsys):
    """--address matching any one of several claims returns unchanged."""
    command = _command(
        IpClaimSubCommand,
        [
            "192.168.1.0/24",
            "host5.example.com",
            "--reuse-existing",
            "--address",
            "192.168.1.10",
            "--json",
        ],
    )
    command.netbox.ipam.prefixes.filter.return_value = [_prefix_mock(command)]
    command.netbox.ipam.ip_addresses.filter.return_value = iter(
        [
            _existing_address(addr_id=9, address="192.168.1.9/24"),
            _existing_address(addr_id=10, address="192.168.1.10/24"),
        ]
    )

    command.run()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["id"] == 10
    assert payload["data"]["operations"][0]["action"] == "unchanged"


def test_prefixclaim_reuse_scoped_to_parent_vrf():
    """The existing-child lookup is scoped to the parent prefix's VRF."""
    command = _command(
        PrefixClaimSubCommand,
        ["10.0.0.0/16", "--length", "24", "--description", "dc1", "--reuse-existing"],
    )
    vrf = MagicMock(id=7)
    command.netbox.ipam.prefixes.filter.side_effect = [
        [_prefix_mock(command, vrf=vrf)],
        iter([types.SimpleNamespace(id=33, prefix="10.0.9.0/24", description="dc1")]),
    ]

    command.run()

    children_call = command.netbox.ipam.prefixes.filter.call_args_list[1]
    assert children_call.kwargs["vrf_id"] == 7
    assert children_call.kwargs["within"] == "10.0.0.0/16"
