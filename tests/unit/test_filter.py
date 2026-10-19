"""Unit tests for the filter subcommand."""

import logging
import types
from importlib.resources import files
from unittest.mock import MagicMock, patch

import yaml
from pynetbox.core.query import Request
from pynetbox.core.response import Record, RecordSet

from nbcli.commands.filter import Filter
from nbcli.core.utils import ResMgr

_RESDICT = yaml.safe_load((files("nbcli.core") / "resolve_reference.yml").read_text())


def _netbox():
    nb = MagicMock(name="netbox")
    nb.nbcli.conf = types.SimpleNamespace(nbcli={})
    nb.nbcli.logger = logging.getLogger("nbcli.test")
    nb.nbcli.rm = ResMgr(**_RESDICT)
    return nb


def _record_set(endpoint, filters=None):
    """Build a real RecordSet whose request has the given filters dict."""
    req = Request(
        filters=filters,
        base="http://netbox.example/api/dcim/devices/",
        token="t",
        http_session=MagicMock(),
    )
    req.get = MagicMock(return_value=iter([]))
    return RecordSet(endpoint, req)


def test_filter_bare_model_no_args():
    """'nbcli filter <model>' with no args must not crash on request.filters=None."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 0
    ep.filter.return_value = _record_set(ep)

    f = Filter(nb, "device", logging.getLogger("nbcli.test"), args=[])

    assert f.result == []


def test_filter_all_no_args():
    """'nbcli filter <model> --all' hits the same request.filters=None path."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 0
    ep.all.return_value = _record_set(ep)

    f = Filter(nb, "device", logging.getLogger("nbcli.test"), list_all=True)

    ep.all.assert_called_once_with()
    assert f.result == []


def test_update_aborts_cleanly_on_eof():
    """Without -y and no stdin, --ud aborts with a hint instead of an EOFError."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = [Record({"id": 1, "address": "10.0.0.1/24"}, None, None)]

    with patch("builtins.input", side_effect=EOFError):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            ud=["role=vip"],
        )

    assert "Aborting" in f.result
    assert "--yes" in f.result


def test_update_yes_skips_prompt():
    """'-y' applies the update without ever reading stdin."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = MagicMock(spec=Record)
    obj.id = 1
    ep.filter.return_value = [obj]

    with patch("builtins.input", side_effect=AssertionError("prompt must not run")):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            ud=["role=vip"],
            yes=True,
        )

    obj.update.assert_called_once_with({"role": "vip"})
    assert "Updated!" in f.result


def test_filter_role_arg_scoped_to_model():
    """'role:vip' on addresses stays a literal kwarg (ipam.roles untouched)."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 0
    ep.filter.return_value = _record_set(ep)

    Filter(nb, "address", logging.getLogger("nbcli.test"), args=["role:vip"])

    nb.ipam.roles.filter.assert_not_called()
    ep.filter.assert_called_once_with(role="vip")
