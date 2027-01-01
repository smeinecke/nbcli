"""Sub command to claim an IP address in a NetBox prefix."""

import ipaddress
import types

from pynetbox.core.endpoint import DetailEndpoint
from pynetbox.core.query import AllocationError, RequestError
from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import (
    EXIT_CONFLICT,
    EXIT_INVALID_INPUT,
    EXIT_NOT_FOUND,
    exception_metadata,
)
from nbcli.core.ipam import is_usable_host, object_id, resolve_prefix, used_address_ints
from nbcli.core.output import OperationCollector


def _object_field(obj, key):
    """Return a field from a Record or a plain response dict."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _wrap_response(result):
    """Adapt a detail-endpoint dict response into an attribute object."""
    if isinstance(result, dict):
        return types.SimpleNamespace(**result)
    return result


class IpClaimSubCommand(BaseSubCommand):
    """Claim the next free (or a given) IP address within a NetBox prefix.

    Creates an ipam.ip_addresses object carrying a dns_name; on NetBox
    installations with netbox-dns IPAM coupling enabled, managed A/PTR
    records are created automatically.
    """

    name = "ipclaim"
    parser_kwargs = dict(help="Claim an IP address in a prefix.")

    def setup(self):
        """Add parser arguments for ipclaim subcommand."""
        self.parser.add_argument("prefix", help="Prefix to claim the address in.")

        self.parser.add_argument("fqdn", help="DNS name (FQDN) for the address.")

        self.parser.add_argument(
            "--address",
            metavar="IP",
            help="Specific IP to claim (default: server-side next available).",
        )

        self.parser.add_argument(
            "--description", default="", help="Description for the IP address."
        )

        self.parser.add_argument(
            "--status",
            default="active",
            metavar="STATUS",
            help="IP address status (default: active).",
        )

        self.parser.add_argument(
            "--reuse-existing",
            action="store_true",
            help="Return an existing matching claim as unchanged instead of"
            " failing; conflicting claims still fail.",
        )

        self.parser.add_argument(
            "--json", action="store_true", help="Display result as json string."
        )

    def run(self):
        """Claim an IP address in a prefix.

        Usage Examples:

        - Claim the next free address in a prefix:
          $ nbcli ipclaim 192.168.1.0/24 host1.example.com

        - Claim a specific address:
          $ nbcli ipclaim 192.168.1.0/24 host2.example.com --address 192.168.1.10

        - Idempotent claim (unchanged on re-run):
          $ nbcli ipclaim 192.168.1.0/24 host3.example.com --reuse-existing
        """
        self.enforce_writable()
        operations = OperationCollector()
        try:
            network = ipaddress.ip_network(self.args.prefix, strict=False)
        except ValueError as exc:
            self.fail(
                "Invalid prefix: %s",
                exc,
                kind="invalid_input",
                exit_code=EXIT_INVALID_INPUT,
                data=operations.data(),
            )

        try:
            nb_prefix = resolve_prefix(self.netbox, network)
        except (RequestError, ValueError) as exc:
            self._fail_exception(
                "Error querying NetBox for prefix %s: %s",
                network,
                exc,
                data=operations.data(),
            )

        if nb_prefix is None:
            self.fail(
                "Prefix %s not found in NetBox",
                network,
                kind="not_found",
                exit_code=EXIT_NOT_FOUND,
                data=operations.data(),
            )

        vrf_id = object_id(getattr(nb_prefix, "vrf", None))

        requested_cidr = None
        if self.args.address:
            requested_cidr = self._requested_cidr(network, operations)

        existing = self._existing_claim(network, vrf_id, operations)
        if existing:
            self._handle_existing(existing, requested_cidr, operations)
            return

        if requested_cidr is not None:
            result = self._claim_specific(network, vrf_id, requested_cidr, operations)
        else:
            result = self._claim_next(nb_prefix, vrf_id, operations)

        result = _wrap_response(result)
        cidr = str(_object_field(result, "address"))
        operations.add(
            "ipam.ip_addresses",
            "created",
            obj=result,
            lookup=cidr,
            dns_name=self.args.fqdn,
        )
        self.logger.info("Claimed %s for %s", cidr, self.args.fqdn)
        self._check_dns_record()
        self._output(result, operations)

    def _requested_cidr(self, network, operations):
        """Validate --address and return its CIDR form within the prefix."""
        try:
            pick = ipaddress.ip_interface(self.args.address).ip
        except ValueError as exc:
            self.fail(
                "Invalid address: %s",
                exc,
                kind="invalid_input",
                exit_code=EXIT_INVALID_INPUT,
                data=operations.data(),
            )
        if pick not in network:
            self.fail(
                "Address %s not in prefix %s",
                pick,
                network,
                kind="invalid_input",
                exit_code=EXIT_INVALID_INPUT,
                data=operations.data(),
            )
        if not is_usable_host(network, pick):
            self.fail(
                "Address %s is not a usable host in %s",
                pick,
                network,
                kind="invalid_input",
                exit_code=EXIT_INVALID_INPUT,
                data=operations.data(),
            )
        return "{}/{}".format(pick, network.prefixlen)

    def _existing_claim(self, network, vrf_id, operations):
        """Return existing addresses for the FQDN scoped to prefix and VRF."""
        filters = {
            "parent": str(network),
            "dns_name": self.args.fqdn,
            "vrf_id": vrf_id if vrf_id is not None else "null",
        }
        try:
            return list(self.netbox.ipam.ip_addresses.filter(**filters))
        except RequestError as exc:
            self._fail_exception(
                "Error querying addresses in %s: %s",
                network,
                exc,
                data=operations.data(),
            )

    def _handle_existing(self, existing, requested_cidr, operations):
        """Fail or return an existing claim per --reuse-existing semantics."""
        addresses = [str(_object_field(obj, "address")) for obj in existing]
        details = {
            "existing": [
                {
                    "id": _object_field(obj, "id"),
                    "address": str(_object_field(obj, "address")),
                    "dns_name": _object_field(obj, "dns_name"),
                }
                for obj in existing
            ]
        }
        if not self.args.reuse_existing:
            details["reason"] = "fqdn_already_claimed"
            self.fail(
                "FQDN %s already claimed by %s",
                self.args.fqdn,
                ", ".join(addresses),
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details=details,
                data=operations.data(),
            )
        if requested_cidr is not None:
            matches = [obj for obj, addr in zip(existing, addresses) if addr == requested_cidr]
        else:
            matches = existing
        if requested_cidr is not None and not matches:
            details["reason"] = "address_mismatch"
            details["requested"] = requested_cidr
            self.fail(
                "FQDN %s is claimed by %s, not requested address %s",
                self.args.fqdn,
                ", ".join(addresses),
                requested_cidr,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details=details,
                data=operations.data(),
            )
        if len(matches) > 1:
            details["reason"] = "ambiguous_existing"
            self.fail(
                "FQDN %s is claimed by multiple addresses in %s",
                self.args.fqdn,
                self.args.prefix,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details=details,
                data=operations.data(),
            )
        existing_obj = _wrap_response(matches[0])
        existing_addr = str(_object_field(existing_obj, "address"))
        operations.add(
            "ipam.ip_addresses",
            "unchanged",
            obj=existing_obj,
            lookup=existing_addr,
            dns_name=self.args.fqdn,
        )
        self.logger.info("%s already claimed for %s", existing_addr, self.args.fqdn)
        self._output(existing_obj, operations)

    def _claim_specific(self, network, vrf_id, cidr, operations):
        """Create a specific address, pre-checking the used set for clarity."""
        try:
            used = used_address_ints(self.netbox, network, vrf=vrf_id)
        except RequestError as exc:
            self._fail_exception(
                "Error querying addresses in %s: %s",
                network,
                exc,
                data=operations.data(),
            )

        pick = ipaddress.ip_interface(cidr).ip
        if int(pick) in used:
            self.fail(
                "Address %s already in use",
                pick,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={"reason": "address_in_use", "address": cidr},
                data=operations.data(),
            )

        data = {
            "address": cidr,
            "dns_name": self.args.fqdn,
            "status": self.args.status,
            "description": self.args.description,
        }
        if vrf_id is not None:
            data["vrf"] = vrf_id

        try:
            return self.netbox.ipam.ip_addresses.create(**data)
        except (RequestError, AllocationError) as exc:
            operations.add(
                "ipam.ip_addresses",
                "failed",
                lookup=cidr,
                error=exc,
            )
            self._fail_exception(
                "Error creating address %s: %s",
                cidr,
                exc,
                data=operations.data(),
            )

    def _claim_next(self, nb_prefix, vrf_id, operations):
        """Allocate the next available address via the server-side endpoint."""
        payload = {
            "dns_name": self.args.fqdn,
            "status": self.args.status,
            "description": self.args.description,
        }
        if vrf_id is not None:
            payload["vrf"] = vrf_id
        try:
            result = DetailEndpoint(nb_prefix, "available-ips").create(payload)
        except (RequestError, AllocationError) as exc:
            operations.add(
                "ipam.ip_addresses",
                "failed",
                lookup=self.args.fqdn,
                error=exc,
            )
            self._fail_exception(
                "Error allocating address in %s: %s",
                self.args.prefix,
                exc,
                data=operations.data(),
            )
        if isinstance(result, list):
            result = result[0] if result else None
        if not result:
            self.fail(
                "No free addresses in %s",
                self.args.prefix,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={"reason": "prefix_full"},
                data=operations.data(),
            )
        return result

    def _output(self, result, operations):
        """Print human or JSON output for created/unchanged results."""
        if self.args.json:
            output = operations.data()
            output.update(
                {
                    "id": _object_field(result, "id"),
                    "address": str(_object_field(result, "address")),
                    "dns_name": self.args.fqdn,
                }
            )
            self.emit_json(output)
        else:
            print("{}  {}".format(_object_field(result, "address"), self.args.fqdn))

    def _fail_exception(self, message, *args, data=None):
        """Fail with semantic metadata mapped from the trailing exception."""
        exc = args[-1]
        kind, exit_code, details = exception_metadata(exc)
        self.fail(message, *args, kind=kind, exit_code=exit_code, details=details, data=data)

    def _check_dns_record(self):
        """Warn if no netbox-dns record appeared for the claimed FQDN."""
        try:
            records = list(
                self.netbox.plugins.netbox_dns.records.filter(fqdn=self.args.fqdn.rstrip(".") + ".")
            )
        except (AttributeError, RequestError):
            self.logger.debug("netbox-dns plugin not available, skipping record check")
            return

        if not records:
            self.logger.warning(
                "No DNS record found for %s - "
                "check that netbox-dns IPAM coupling is enabled for the zone",
                self.args.fqdn,
            )
