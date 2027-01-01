"""Sub command to claim a child prefix within a NetBox prefix."""

import ipaddress

from pynetbox.core.endpoint import DetailEndpoint
from pynetbox.core.query import AllocationError, RequestError
from nbcli.commands.base import BaseSubCommand
from nbcli.core.errors import (
    EXIT_CONFLICT,
    EXIT_INVALID_INPUT,
    EXIT_NOT_FOUND,
    exception_metadata,
)
from nbcli.core.ipam import object_id, resolve_prefix
from nbcli.core.output import OperationCollector
from nbcli.commands.ipclaim import _object_field, _wrap_response


class PrefixClaimSubCommand(BaseSubCommand):
    """Claim the next available child prefix of a given length.

    Allocates server-side via the NetBox available-prefixes endpoint, which
    is safe against concurrent allocations. With --reuse-existing, an
    existing child prefix matching --length and --description is returned
    as unchanged instead of allocating a new one.
    """

    name = "prefixclaim"
    parser_kwargs = dict(help="Claim a child prefix in a prefix.")

    def setup(self):
        """Add parser arguments for prefixclaim subcommand."""
        self.parser.add_argument("prefix", help="Parent prefix to allocate from.")

        self.parser.add_argument(
            "--length",
            type=int,
            required=True,
            metavar="L",
            help="Prefix length of the child prefix to claim.",
        )

        self.parser.add_argument(
            "--description", default="", help="Description for the child prefix."
        )

        self.parser.add_argument(
            "--status",
            default="active",
            metavar="STATUS",
            help="Prefix status (default: active).",
        )

        self.parser.add_argument(
            "--reuse-existing",
            action="store_true",
            help="Return an existing child prefix matching --length and"
            " --description as unchanged instead of allocating.",
        )

        self.parser.add_argument(
            "--json", action="store_true", help="Display result as json string."
        )

    def run(self):
        """Claim a child prefix in a prefix.

        Usage Examples:

        - Claim the next available /25 inside a /24:
          $ nbcli prefixclaim 10.0.0.0/24 --length 25 --description "dc1 loopbacks"

        - Idempotent claim (unchanged on re-run):
          $ nbcli prefixclaim 10.0.0.0/24 --length 25 --description "dc1" --reuse-existing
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

        if self.args.length <= network.prefixlen or self.args.length > network.max_prefixlen:
            self.fail(
                "Invalid length %s for %s (must be %s..%s)",
                self.args.length,
                network,
                network.prefixlen + 1,
                network.max_prefixlen,
                kind="invalid_input",
                exit_code=EXIT_INVALID_INPUT,
                data=operations.data(),
            )

        if self.args.reuse_existing and not self.args.description:
            self.fail(
                "--reuse-existing requires --description to identify the claim.",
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

        if self.args.reuse_existing:
            match = self._find_existing(network, nb_prefix, operations)
            if match is not None:
                match = _wrap_response(match)
                operations.add(
                    "ipam.prefixes",
                    "unchanged",
                    obj=match,
                    lookup=str(_object_field(match, "prefix")),
                )
                self.logger.info("Prefix %s already claimed", _object_field(match, "prefix"))
                self._output(match, operations)
                return

        payload = {
            "prefix_length": self.args.length,
            "description": self.args.description,
            "status": self.args.status,
        }
        try:
            result = DetailEndpoint(nb_prefix, "available-prefixes").create(payload)
        except (RequestError, AllocationError) as exc:
            operations.add(
                "ipam.prefixes",
                "failed",
                lookup="%s/%s" % (network, self.args.length),
                error=exc,
            )
            self._fail_exception(
                "Error allocating /%s in %s: %s",
                self.args.length,
                network,
                exc,
                data=operations.data(),
            )
        if isinstance(result, list):
            result = result[0] if result else None
        if not result:
            self.fail(
                "No available /%s prefixes in %s",
                self.args.length,
                network,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={"reason": "prefix_full"},
                data=operations.data(),
            )

        result = _wrap_response(result)
        operations.add(
            "ipam.prefixes",
            "created",
            obj=result,
            lookup=str(_object_field(result, "prefix")),
        )
        self.logger.info("Claimed %s", _object_field(result, "prefix"))
        self._output(result, operations)

    def _find_existing(self, network, nb_prefix, operations):
        """Return the single matching child prefix, or fail on ambiguity."""
        vrf_id = object_id(getattr(nb_prefix, "vrf", None))
        filters = {
            "within": str(network),
            "vrf_id": vrf_id if vrf_id is not None else "null",
        }
        try:
            children = list(self.netbox.ipam.prefixes.filter(**filters))
        except RequestError as exc:
            self._fail_exception(
                "Error querying child prefixes of %s: %s",
                network,
                exc,
                data=operations.data(),
            )
        matches = []
        for child in children:
            cidr = str(_object_field(child, "prefix"))
            try:
                child_net = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                continue
            if child_net.prefixlen != self.args.length:
                continue
            if str(_object_field(child, "description") or "") != self.args.description:
                continue
            matches.append(child)

        if len(matches) > 1:
            self.fail(
                "Multiple child prefixes in %s match --length %s --description %r",
                network,
                self.args.length,
                self.args.description,
                kind="conflict",
                exit_code=EXIT_CONFLICT,
                details={
                    "reason": "ambiguous_existing",
                    "matches": [
                        {"id": _object_field(m, "id"), "prefix": str(_object_field(m, "prefix"))}
                        for m in matches
                    ],
                },
                data=operations.data(),
            )
        return matches[0] if matches else None

    def _output(self, result, operations):
        """Print human or JSON output for created/unchanged results."""
        if self.args.json:
            output = operations.data()
            output.update(
                {
                    "id": _object_field(result, "id"),
                    "prefix": str(_object_field(result, "prefix")),
                    "description": self.args.description,
                }
            )
            self.emit_json(output)
        else:
            line = str(_object_field(result, "prefix"))
            if self.args.description:
                line += "  " + self.args.description
            print(line)

    def _fail_exception(self, message, *args, data=None):
        """Fail with semantic metadata mapped from the trailing exception."""
        exc = args[-1]
        kind, exit_code, details = exception_metadata(exc)
        self.fail(message, *args, kind=kind, exit_code=exit_code, details=details, data=data)
