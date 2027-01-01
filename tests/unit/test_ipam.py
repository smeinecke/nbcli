"""Unit tests for nbcli.core.ipam helpers."""

import ipaddress
from unittest.mock import MagicMock

import pytest

from nbcli.core.ipam import find_free_blocks, free_hosts, is_usable_host, make_block, resolve_prefix


def test_find_free_blocks_all_free():
    """A fully unused network returns one block spanning all hosts."""
    network = ipaddress.ip_network("192.168.1.0/29")
    blocks = find_free_blocks(list(network.hosts()), set())
    assert blocks == [{"start": "192.168.1.1", "end": "192.168.1.6", "size": 6}]


def test_find_free_blocks_splits_on_used():
    """Used addresses split the free space into separate blocks."""
    network = ipaddress.ip_network("192.168.1.0/29")
    used = {int(ipaddress.ip_address("192.168.1.3"))}
    blocks = find_free_blocks(list(network.hosts()), used)
    assert blocks == [
        {"start": "192.168.1.1", "end": "192.168.1.2", "size": 2},
        {"start": "192.168.1.4", "end": "192.168.1.6", "size": 3},
    ]


def test_find_free_blocks_none_free():
    """A fully used network returns no blocks."""
    network = ipaddress.ip_network("192.168.1.0/30")
    used = {int(h) for h in network.hosts()}
    assert find_free_blocks(list(network.hosts()), used) == []


def test_free_hosts_skips_used():
    """free_hosts yields only unused addresses."""
    network = ipaddress.ip_network("192.168.1.0/30")
    used = {int(ipaddress.ip_address("192.168.1.1"))}
    assert [str(h) for h in free_hosts(network, used)] == ["192.168.1.2"]


def test_make_block_size():
    """make_block reports start, end and inclusive size."""
    start = ipaddress.ip_address("192.168.1.10")
    end = ipaddress.ip_address("192.168.1.12")
    assert make_block(start, end) == {
        "start": "192.168.1.10",
        "end": "192.168.1.12",
        "size": 3,
    }


def test_is_usable_host_ipv6_matches_hosts_semantics():
    """IPv6 has no broadcast address; only the subnet-router anycast is excluded."""
    network = ipaddress.ip_network("2001:db8::/126")
    assert not is_usable_host(network, ipaddress.ip_address("2001:db8::"))
    assert is_usable_host(network, ipaddress.ip_address("2001:db8::1"))
    assert is_usable_host(network, ipaddress.ip_address("2001:db8::3"))


def test_is_usable_host_point_to_point_prefixes():
    """/31 and /127 point-to-point networks have no unusable host addresses."""
    v4 = ipaddress.ip_network("192.0.2.0/31")
    v6 = ipaddress.ip_network("2001:db8::/127")
    assert all(is_usable_host(v4, addr) for addr in v4)
    assert all(is_usable_host(v6, addr) for addr in v6)


def test_resolve_prefix_rejects_ambiguous_matches():
    """The same prefix may exist in multiple VRFs; never pick one arbitrarily."""
    netbox = MagicMock(name="netbox")
    netbox.ipam.prefixes.filter.return_value = [MagicMock(id=1), MagicMock(id=2)]

    with pytest.raises(ValueError, match="Multiple prefixes"):
        resolve_prefix(netbox, ipaddress.ip_network("192.0.2.0/24"))
