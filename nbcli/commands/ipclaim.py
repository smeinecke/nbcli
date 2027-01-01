"""Sub command to claim an IP address in a NetBox prefix."""

import ipaddress

from pynetbox.core.query import RequestError
from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import (
    EXIT_CONFLICT,
    EXIT_INVALID_INPUT,
    EXIT_NOT_FOUND,
    exception_metadata,
)
from nbcli.core.ipam import free_hosts, is_usable_host, object_id, resolve_prefix, used_address_ints
from nbcli.core.output import OperationCollector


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
            help="Specific IP to claim (default: first free host in the prefix).",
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
            "--json", action="store_true", help="Display result as json string."
        )

    def run(self):
        """Claim an IP address in a prefix.

        Usage Examples:

        - Claim the next free address in a prefix:
          $ nbcli ipclaim 192.168.1.0/24 host1.example.com

        - Claim a specific address:
          $ nbcli ipclaim 192.168.1.0/24 host2.example.com --address 192.168.1.10

        - Claim with a description:
          $ nbcli ipclaim 192.168.1.0/24 host3.example.com --description "web server"
        """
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

        try:
            existing = list(
                self.netbox.ipam.ip_addresses.filter(parent=str(network), dns_name=self.args.fqdn)
            )
        except RequestError as exc:
            self._fail_exception(
                "Error querying addresses in %s: %s",
                network,
                exc,
                data=operations.data(),
            )

        if existing:
            self.fail(
                "FQDN %s already claimed by %s",
                self.args.fqdn,
                existing[0].address,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={"existing": {"id": existing[0].id, "address": existing[0].address}},
                data=operations.data(),
            )

        try:
            used = used_address_ints(self.netbox, network, vrf=getattr(nb_prefix, "vrf", None))
        except RequestError as exc:
            self._fail_exception(
                "Error querying addresses in %s: %s",
                network,
                exc,
                data=operations.data(),
            )

        if self.args.address:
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
            if int(pick) in used:
                self.fail(
                    "Address %s already in use",
                    pick,
                    kind="conflict",
                    exit_code=EXIT_CONFLICT,
                    data=operations.data(),
                )
        else:
            pick = next(free_hosts(network, used), None)
            if pick is None:
                self.fail(
                    "No free addresses in %s",
                    network,
                    kind="conflict",
                    exit_code=EXIT_CONFLICT,
                    data=operations.data(),
                )

        cidr = "{}/{}".format(pick, network.prefixlen)
        data = {
            "address": cidr,
            "dns_name": self.args.fqdn,
            "status": self.args.status,
            "description": self.args.description,
        }
        if vrf_id is not None:
            data["vrf"] = vrf_id

        try:
            result = self.netbox.ipam.ip_addresses.create(**data)
        except RequestError as exc:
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

        operations.add(
            "ipam.ip_addresses",
            "created",
            obj=result,
            lookup=cidr,
            dns_name=self.args.fqdn,
        )
        self.logger.info("Claimed %s for %s", cidr, self.args.fqdn)
        self._check_dns_record()

        if self.args.json:
            output = operations.data()
            output.update(
                {
                    "id": result.id,
                    "address": str(result.address),
                    "dns_name": self.args.fqdn,
                }
            )
            self.emit_json(output)
        else:
            print("{}  {}".format(result.address, self.args.fqdn))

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
