"""Unit tests for the filter subcommand."""

import argparse
import io
import json
import logging
import types
from importlib.resources import files
from unittest.mock import MagicMock, patch

import pytest
import yaml
from pynetbox.core.query import Request
from pynetbox.core.response import Record, RecordSet

from nbcli.commands.filter import Filter, FilterSubCommand
from nbcli.core.errors import FilterValidationError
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


def test_update_choice_labels_normalize_to_api_values():
    """Display labels round-trip through '--ud' just as they do through create."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.choices.return_value = {"role": [{"value": "vip", "display_name": "VIP"}]}
    obj = MagicMock(spec=Record)
    obj.id = 1
    ep.filter.return_value = [obj]

    Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["role=VIP"],
        yes=True,
    )

    obj.update.assert_called_once_with({"role": "vip"})


def test_update_aborts_when_an_update_reference_cannot_resolve():
    """A failed auto-resolve must not apply the remaining partial update."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = MagicMock(spec=Record)
    obj.id = 1
    ep.filter.return_value = [obj]
    nb.tenancy.tenants.filter.return_value = []

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["description=partial", "tenant:missing"],
        yes=True,
    )

    obj.update.assert_not_called()
    assert "Aborting" in f.result


def test_update_aborts_when_an_update_reference_is_ambiguous():
    """A multi-match reference must not become an invalid list in PATCH data."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = MagicMock(spec=Record)
    obj.id = 1
    ep.filter.return_value = [obj]
    tenant1 = MagicMock(name="tenant-one")
    tenant1.id = 1
    tenant2 = MagicMock(name="tenant-two")
    tenant2.id = 2
    nb.tenancy.tenants.filter.return_value = [tenant1, tenant2]

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["tenant:shared-name"],
        yes=True,
    )

    obj.update.assert_not_called()
    assert "Aborting" in f.result


def test_update_aborts_on_positional_update_argument():
    """Plain positional strings are meaningless update input and must not be ignored."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = MagicMock(spec=Record)
    obj.id = 1
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["not-a-kwarg"],
        yes=True,
    )

    obj.update.assert_not_called()
    assert "Aborting" in f.result


def test_disable_limit_does_not_require_count_query():
    """'--dl' must not fail on an unnecessary supplementary count query."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.side_effect = RuntimeError("count unavailable")
    ep.filter.return_value = _record_set(ep)

    f = Filter(nb, "device", logging.getLogger("nbcli.test"), args=[], dl=True)

    ep.count.assert_not_called()
    assert f.result == []


def test_count_failure_still_returns_limited_filter_results():
    """The supplementary count query must not make otherwise usable results vanish."""
    nb = _netbox()
    ep = nb.dcim.devices
    response = MagicMock(name="response")
    response.status_code = 500
    response.reason = "Server Error"
    response.url = "http://netbox.example/api/dcim/devices/"
    response.text = "error"
    response.request.body = None
    response.json.side_effect = ValueError("not json")
    from pynetbox.core.query import RequestError

    ep.count.side_effect = RequestError(response)
    ep.filter.return_value = _record_set(ep)

    f = Filter(nb, "device", logging.getLogger("nbcli.test"), args=[])

    assert f.result == []


def test_filter_role_arg_scoped_to_model():
    """'role:vip' on addresses stays a literal kwarg (ipam.roles untouched)."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 0
    ep.filter.return_value = _record_set(ep)

    Filter(nb, "address", logging.getLogger("nbcli.test"), args=["role:vip"])

    nb.ipam.roles.filter.assert_not_called()
    ep.filter.assert_called_once_with(role="vip")


def test_count_zero_is_printed(capsys, monkeypatch):
    """'filter --count' must print a real zero count instead of only warning."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    cmd = FilterSubCommand(subparsers)
    cmd.args = parser.parse_args(["filter", "device", "--count"])
    cmd.netbox = _netbox()
    cmd.logger = logging.getLogger("nbcli.test")
    cmd.nbprint = lambda result, cols=None: print(result)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    fake_filter = MagicMock()
    fake_filter.result = 0
    fake_filter.action_failed = False
    with patch("nbcli.commands.filter.Filter", return_value=fake_filter):
        cmd.run()

    assert capsys.readouterr().out == "0\n"


def test_detail_endpoint_dict_result_is_not_mangled():
    """A mapping returned by a detail endpoint is one result, not a list of keys."""
    nb = _netbox()
    ep = nb.ipam.prefixes
    ep.count.return_value = 1
    obj = Record({"id": 1, "prefix": "10.0.0.0/24"}, None, None)
    detail = MagicMock()
    detail.list.return_value = {"available": 3}
    obj.available_ips = detail
    ep.filter.return_value = [obj]

    f = Filter(
        nb, "prefix", logging.getLogger("nbcli.test"), args=["10.0.0.0/24"], de=["available_ips"]
    )

    detail.list.assert_called_once_with()
    assert f.result == [{"available": 3}]


def test_detail_endpoint_iterable_result_is_expanded():
    """Generator/iterator detail results keep their existing expand semantics."""
    nb = _netbox()
    ep = nb.ipam.prefixes
    ep.count.return_value = 1
    obj = Record({"id": 1, "prefix": "10.0.0.0/24"}, None, None)
    detail = MagicMock()
    detail.list.return_value = iter([{"address": "10.0.0.1/24"}, {"address": "10.0.0.2/24"}])
    obj.available_ips = detail
    ep.filter.return_value = [obj]

    f = Filter(
        nb, "prefix", logging.getLogger("nbcli.test"), args=["10.0.0.0/24"], de=["available_ips"]
    )

    assert f.result == [{"address": "10.0.0.1/24"}, {"address": "10.0.0.2/24"}]


def test_detail_endpoint_aborts_on_positional_argument():
    """Positional detail-endpoint input is meaningless and must not be ignored."""
    nb = _netbox()
    ep = nb.ipam.prefixes
    ep.count.return_value = 1
    obj = Record({"id": 1, "prefix": "10.0.0.0/24"}, None, None)
    detail = MagicMock()
    detail.list.return_value = {"available": 3}
    obj.available_ips = detail
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "prefix",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.0/24"],
        de=["available_ips", "not-a-kwarg"],
    )

    detail.list.assert_not_called()
    assert "Aborting" in f.result


def test_update_and_detail_endpoint_require_arguments():
    """'--ud' and '--de' must not silently degenerate into a plain filter."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    FilterSubCommand(subparsers)

    for argv in (["filter", "device", "--ud"], ["filter", "device", "--de"]):
        try:
            parser.parse_args(argv)
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(f"{argv} unexpectedly parsed")


def test_cols_requires_at_least_one_column():
    """A bare '--cols' flag is a usage error rather than a silent no-op."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    FilterSubCommand(subparsers)

    try:
        parser.parse_args(["filter", "device", "--cols"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("bare --cols unexpectedly parsed")


def test_repeated_sort_options_accumulate_fields():
    """Repeating '--sort' keeps mixed ascending and descending fields."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    FilterSubCommand(subparsers)

    args = parser.parse_args(["filter", "device", "--sort", "name", "rack", "--sort=-address"])

    assert args.sort == ["name", "rack", "-address"]


def test_repeated_list_options_accumulate_values():
    """Repeating list-valued options must not silently discard earlier values."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    FilterSubCommand(subparsers)

    args = parser.parse_args(
        [
            "filter",
            "device",
            "--cols",
            "name",
            "--cols",
            "rack",
            "--ud",
            "status=active",
            "--ud",
            "description=x",
        ]
    )

    assert args.cols == ["name", "rack"]
    assert args.ud == ["status=active", "description=x"]


def test_filter_choice_labels_normalize_to_api_values():
    """Display labels round-trip through filter arguments just as through writes."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 0
    ep.choices.return_value = {"role": [{"value": "vip", "display_name": "VIP"}]}
    ep.filter.return_value = _record_set(ep)

    Filter(nb, "address", logging.getLogger("nbcli.test"), args=["role=VIP"])

    ep.filter.assert_called_once_with(role="vip")


def test_update_eof_abort_is_marked_as_action_failure():
    """An aborted noninteractive update must be visible as a failed action."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = [Record({"id": 1, "address": "10.0.0.1/24"}, None, None)]

    with patch("builtins.input", side_effect=EOFError):
        f = Filter(nb, "address", logging.getLogger("nbcli.test"), ud=["role=vip"])

    assert f.action_failed is True


def test_positional_update_abort_is_marked_as_action_failure():
    """Invalid update input must be visible as a failed action."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = [Record({"id": 1, "address": "10.0.0.1/24"}, None, None)]

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        ud=["positional"],
        yes=True,
    )

    assert f.action_failed is True


def test_filter_command_exits_nonzero_when_action_aborted(monkeypatch):
    """The CLI exit status must reflect an aborted destructive/update action."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    cmd = FilterSubCommand(subparsers)
    cmd.args = parser.parse_args(["filter", "device", "--ud", "status=active"])
    cmd.netbox = _netbox()
    cmd.logger = logging.getLogger("nbcli.test")
    cmd.nbprint = lambda result, cols=None: None
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    fake_filter = MagicMock()
    fake_filter.result = "Aborting! Could not resolve update arguments."
    fake_filter.action_failed = True
    with patch("nbcli.commands.filter.Filter", return_value=fake_filter):
        try:
            cmd.run()
        except SystemExit as exc:
            assert exc.code == 5
        else:
            raise AssertionError("aborted action unexpectedly exited successfully")


def test_detail_plain_attribute_result_is_returned():
    """Some modern pynetbox record attributes are plain data, not DetailEndpoints."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 1
    obj = Record({"id": 1, "name": "device-1"}, None, None)
    obj.config_context = {"env": "prod"}
    ep.filter.return_value = [obj]

    f = Filter(
        nb, "device", logging.getLogger("nbcli.test"), args=["device-1"], de=["config_context"]
    )

    assert f.result == [{"env": "prod"}]


def test_detail_hyphenated_name_resolves_underscore_attribute():
    """API detail names commonly use hyphens where pynetbox attributes use underscores."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 1
    obj = Record({"id": 1, "name": "device-1"}, None, None)
    obj.config_context = {"env": "prod"}
    ep.filter.return_value = [obj]

    f = Filter(
        nb, "device", logging.getLogger("nbcli.test"), args=["device-1"], de=["config-context"]
    )

    assert f.result == [{"env": "prod"}]


def test_delete_returning_false_is_action_failure():
    """A failed object deletion must make the command fail."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 1
    obj = Record({"id": 1, "name": "device-1"}, None, None)
    obj.delete = lambda: False
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "device",
        logging.getLogger("nbcli.test"),
        args=["device-1"],
        delete=True,
        yes=True,
    )

    assert "Error deleting" in f.result
    assert f.action_failed


def test_detail_plain_attribute_rejects_query_kwargs():
    """Query kwargs cannot be applied to plain embedded record data."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 1
    obj = Record({"id": 1, "name": "device-1"}, None, None)
    obj.config_context = {"env": "prod"}
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "device",
        logging.getLogger("nbcli.test"),
        args=["device-1"],
        de=["config_context", "env=prod"],
    )

    assert f.action_failed
    assert "queryable detail endpoint" in f.result


def test_filter_validation_receives_query_args_and_kwargs():
    """Filter validation sees named filters and positional q-style args."""
    nb = _netbox()
    ep = nb.dcim.devices
    ep.count.return_value = 1
    ep.filter.return_value = []
    logger = logging.getLogger("nbcli.test")

    with patch("nbcli.commands.filter.validate_endpoint_filters") as validate:
        Filter(
            nb,
            "device",
            logger,
            args=["web", "site_id=1"],
            validate=True,
        )

    validate.assert_called_once_with(
        nb,
        "device",
        {"site_id": "1"},
        args=["web"],
        logger=logger,
    )


def test_filter_command_no_validate_disables_schema_check(monkeypatch):
    """--no-validate bypasses schema metadata without changing query behavior."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    command.args = parser.parse_args(["filter", "device", "site_id=1", "--no-validate"])
    command.netbox = _netbox()
    command.logger = logging.getLogger("nbcli.test")
    command.nbprint = lambda result, cols=None: None
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    fake_filter = MagicMock()
    fake_filter.result = []
    fake_filter.action_failed = False
    with patch("nbcli.commands.filter.Filter", return_value=fake_filter) as filter_cls:
        command.run()

    assert filter_cls.call_args.kwargs["validate"] is False


def test_filter_json_emits_read_envelope(monkeypatch, capsys):
    """filter --json wraps results and pagination metadata in the envelope."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(["filter", "device", "name=web-1", "--json"])
    netbox = _netbox()
    netbox.nbcli.conf.nbcli = {"validate_filters": False}
    record = Record({"id": 7, "name": "web-1"}, None, None)
    netbox.dcim.devices.count.return_value = 1
    netbox.dcim.devices.filter.return_value = [record]
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    command._pre_run_(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "filter"
    assert payload["data"]["model"] == "dcim.devices"
    assert payload["data"]["count"] == 1
    assert payload["data"]["returned"] == 1
    assert payload["data"]["truncated"] is False
    assert payload["data"]["results"] == [{"id": 7, "name": "web-1"}]


def test_filter_validation_error_json_exit_code(monkeypatch, capsys):
    """Rejected filter names produce the dedicated JSON error and exit code."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(["filter", "device", "bogus=x", "--json"])
    netbox = _netbox()
    netbox.nbcli.conf.nbcli = {"validate_filters": True}
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    error = FilterValidationError("device", ["bogus"], ["name", "site_id"])

    with patch("nbcli.commands.filter.validate_endpoint_filters", side_effect=error):
        try:
            command._pre_run_(args)
        except SystemExit as exc:
            assert exc.code == 7
        else:
            raise AssertionError("invalid filter unexpectedly succeeded")

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"][0]["type"] == "filter_validation_error"
    assert payload["errors"][0]["exit_code"] == 7
    assert payload["errors"][0]["details"]["invalid_filters"] == ["bogus"]


def _address_records(*addrs):
    """Build real Record objects whose delete() succeeds."""
    records = []
    for i, a in enumerate(addrs):
        obj = Record({"id": i + 1, "address": a}, None, None)
        obj.delete = lambda: True
        records.append(obj)
    return records


def test_update_dry_run_records_would_update():
    """--ud --dry-run diffs each object without calling update()."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = Record({"id": 1, "address": "10.0.0.1/24", "description": "old"}, None, None)
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["description=new"],
        dry_run=True,
    )

    assert f.action_failed is False
    op = f.operations.operations[0]
    assert op["action"] == "would_update"
    assert op["diff"] == {"description": {"current": "old", "new": "new"}}


def test_update_dry_run_would_unchanged():
    """--ud --dry-run reports would_unchanged when values already match."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    obj = Record({"id": 1, "address": "10.0.0.1/24", "description": "same"}, None, None)
    ep.filter.return_value = [obj]

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        ud=["description=same"],
        dry_run=True,
    )

    assert f.operations.operations[0]["action"] == "would_unchanged"


def test_delete_dry_run_records_would_delete():
    """-D --dry-run records would_delete without prompting or deleting."""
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
            delete=True,
            dry_run=True,
        )

    assert f.action_failed is False
    assert f.operations.operations[0]["action"] == "would_delete"
    obj.delete.assert_not_called()


def test_delete_without_narrowing_args_requires_allow_all():
    """A mutation with zero filter args aborts as guard_failed."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = _address_records("10.0.0.1/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=[],
        delete=True,
        yes=True,
    )

    assert f.action_failed is True
    assert f.failure_kind == "guard_failed"
    assert f.failure_exit == 5
    assert "allow-all" in f.failure_message


def test_delete_allow_all_permits_empty_filter():
    """--allow-all lets an unfiltered mutation proceed."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = _address_records("10.0.0.1/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=[],
        delete=True,
        yes=True,
        allow_all=True,
    )

    assert f.action_failed is False
    assert f.operations.operations[0]["action"] == "deleted"


def test_max_objects_guard_aborts():
    """--max-objects aborts when the affected set is larger."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = _address_records("10.0.0.1/24", "10.0.0.2/24", "10.0.0.3/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.0/24"],
        delete=True,
        yes=True,
        max_objects=2,
    )

    assert f.action_failed is True
    assert f.failure_kind == "guard_failed"
    assert "3 objects match" in f.failure_message


def test_expect_count_guard_aborts():
    """--expect-count aborts when the affected set size differs."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = _address_records("10.0.0.1/24", "10.0.0.2/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.0/24"],
        delete=True,
        yes=True,
        expect_count=3,
    )

    assert f.action_failed is True
    assert f.failure_kind == "guard_failed"
    assert "expected 3" in f.failure_message


def test_expect_count_guard_passes_on_match():
    """--expect-count proceeds when the affected count matches."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = _address_records("10.0.0.1/24", "10.0.0.2/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.0/24"],
        delete=True,
        yes=True,
        expect_count=2,
    )

    assert f.action_failed is False
    assert f.operations.summary["deleted"] == 2


def test_non_interactive_requires_yes():
    """Non-interactive mutations fail fast instead of prompting."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", side_effect=AssertionError("prompt must not run")):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
            non_interactive=True,
        )

    assert f.action_failed is True
    assert f.failure_kind == "confirmation_required"
    assert f.failure_exit == 2
    assert "yes" in f.failure_message


def test_non_interactive_with_yes_proceeds():
    """-y satisfies non-interactive mode."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["10.0.0.1"],
        delete=True,
        yes=True,
        non_interactive=True,
    )

    assert f.action_failed is False
    assert f.operations.summary["deleted"] == 1


def test_filter_command_dry_run_json(monkeypatch, capsys):
    """filter --ud --dry-run --json emits would_update ops and dry_run marker."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(
        ["filter", "address", "10.0.0.1", "--ud", "description=new", "--dry-run", "--json"]
    )
    netbox = _netbox()
    obj = Record({"id": 1, "address": "10.0.0.1/24", "description": "old"}, None, None)
    netbox.ipam.ip_addresses.count.return_value = 1
    netbox.ipam.ip_addresses.filter.return_value = [obj]
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    command._pre_run_(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["dry_run"] is True
    op = payload["data"]["operations"][0]
    assert op["action"] == "would_update"
    assert op["diff"]["description"] == {"current": "old", "new": "new"}


def test_filter_command_guards_require_mutation(monkeypatch):
    """Guard flags without a mutation are invalid input (exit 2)."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    netbox = _netbox()
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    command.netbox = netbox
    command.logger = logging.getLogger("nbcli.test")
    for extra in (["--expect-count", "1"], ["--max-objects", "1"], ["--allow-all"], ["--dry-run"]):
        args = parser.parse_args(["filter", "device", "web"] + extra)
        command.args = args
        with pytest.raises(SystemExit) as excinfo:
            command.run()
        assert excinfo.value.code == 2


def test_filter_command_read_only_blocks_mutation(monkeypatch):
    """nbcli.read_only config blocks filter mutations with exit 5."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(["filter", "device", "web", "-D", "-y"])
    netbox = _netbox()
    netbox.nbcli.conf.nbcli = {"read_only": True}
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    command.args = args
    command.netbox = netbox
    command.logger = logging.getLogger("nbcli.test")

    with pytest.raises(SystemExit) as excinfo:
        command.run()

    assert excinfo.value.code == 5


def test_filter_command_read_only_allows_dry_run(monkeypatch, capsys):
    """read_only still permits --dry-run mutations (no writes)."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(["filter", "address", "10.0.0.1", "-D", "--dry-run", "--json"])
    netbox = _netbox()
    netbox.nbcli.conf.nbcli = {"read_only": True}
    netbox.ipam.ip_addresses.count.return_value = 1
    netbox.ipam.ip_addresses.filter.return_value = _address_records("10.0.0.1/24")
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    command._pre_run_(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["operations"][0]["action"] == "would_delete"


def test_filter_command_non_interactive_flag(monkeypatch):
    """--non-interactive on the command line fails unconfirmed mutations."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    command = FilterSubCommand(subparsers)
    args = parser.parse_args(["filter", "address", "10.0.0.1", "-D", "--non-interactive"])
    netbox = _netbox()
    netbox.ipam.ip_addresses.count.return_value = 1
    netbox.ipam.ip_addresses.filter.return_value = _address_records("10.0.0.1/24")
    monkeypatch.setattr("nbcli.commands.base.get_session", lambda: netbox)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    with pytest.raises(SystemExit) as excinfo:
        command._pre_run_(args)

    assert excinfo.value.code == 2


def test_expect_count_guard_fires_on_empty_result():
    """--expect-count must still abort when zero objects matched."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["no-such-address"],
        delete=True,
        yes=True,
        expect_count=3,
    )

    assert f.action_failed is True
    assert f.failure_kind == "guard_failed"
    assert "0 objects match" in f.failure_message


def test_expect_count_zero_allows_empty_result():
    """--expect-count 0 is satisfied by an empty result set."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=["no-such-address"],
        delete=True,
        yes=True,
        expect_count=0,
    )

    assert f.action_failed is False


def test_delete_empty_result_still_requires_allow_all():
    """An unfiltered mutation stays guarded even when the endpoint is empty."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.filter.return_value = []

    f = Filter(
        nb,
        "address",
        logging.getLogger("nbcli.test"),
        args=[],
        delete=True,
        yes=True,
    )

    assert f.action_failed is True
    assert f.failure_kind == "guard_failed"
    assert "allow-all" in f.failure_message


def test_require_confirmation_ignores_yes():
    """require_confirmation forces the prompt even when -y is passed."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", return_value="yes") as mock_input:
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
            yes=True,
            require_confirmation=True,
        )

    assert mock_input.called
    assert f.action_failed is False
    assert f.operations.summary["deleted"] == 1


def test_require_confirmation_non_interactive_still_fails():
    """require_confirmation + non-interactive fails even with -y."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", side_effect=AssertionError("prompt must not run")):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
            yes=True,
            non_interactive=True,
            require_confirmation=True,
        )

    assert f.action_failed is True
    assert f.failure_kind == "confirmation_required"
    assert "interactive confirmation" in f.failure_message


def test_require_confirmation_abort_on_wrong_answer():
    """Typing anything but yes aborts under require_confirmation."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", return_value="no"):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
            yes=True,
            require_confirmation=True,
        )

    assert f.action_failed is True


def test_eof_hint_with_require_confirmation():
    """A non-tty EOF with require_confirmation does not misleadingly suggest -y."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", side_effect=EOFError):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
            yes=True,
            require_confirmation=True,
        )

    assert f.action_failed is True
    assert "no terminal is available" in f.failure_message
    assert "'-y'" not in f.failure_message


def test_eof_hint_without_require_confirmation_suggests_yes():
    """Without require_confirmation the EOF hint still suggests -y."""
    nb = _netbox()
    ep = nb.ipam.ip_addresses
    ep.count.return_value = 1
    ep.filter.return_value = _address_records("10.0.0.1/24")

    with patch("builtins.input", side_effect=EOFError):
        f = Filter(
            nb,
            "address",
            logging.getLogger("nbcli.test"),
            args=["10.0.0.1"],
            delete=True,
        )

    assert f.action_failed is True
    assert "'-y'" in f.failure_message
