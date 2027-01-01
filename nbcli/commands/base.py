"""Base sub-command and tools for commands."""

import argparse
from argparse import RawTextHelpFormatter
import functools
import logging
import sys
from pydoc import getdoc
from textwrap import dedent
from nbcli.core.config import get_session
from nbcli.core.errors import (
    CommandExit,
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    exception_metadata,
)
from nbcli.core.output import LogCapture, error_object, print_json_envelope
from nbcli.core.utils import config_bool
from nbcli.views.tools import nbprint


def decode_delim(sep):
    """Decode delimiter escape sequences, keeping malformed escapes literal."""
    if sep is not None and sep.isascii():
        try:
            return sep.encode().decode("unicode_escape")
        except UnicodeDecodeError:
            return sep
    return sep


class ExtendAction(argparse.Action):
    """Argparse action extending values across repeated options."""

    def __call__(self, parser, namespace, values, _option_string=None):
        current = getattr(namespace, self.dest, None) or []
        setattr(namespace, self.dest, current + list(values))


def get_common_parser():
    """Create parser for handling verbose options."""
    common_parser = argparse.ArgumentParser(add_help=False)

    common_parser.add_argument("-v", "--verbose", action="count", help="Show more logging messages")

    common_parser.add_argument("-q", "--quiet", action="count", help="Show fewer logging messages")

    common_parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Never prompt; commands needing confirmation fail instead.",
    )

    common_parser.add_argument(
        "--profile",
        metavar="NAME",
        default=argparse.SUPPRESS,
        help="Use the named profile from user_config.yml (or NBCLI_PROFILE).",
    )

    return common_parser


def get_view_parser():
    """Create parser for handling view options."""
    view_parser = argparse.ArgumentParser(add_help=False)

    view_type = view_parser.add_mutually_exclusive_group()

    view_type.add_argument("--json", action="store_true", help="Display results as json string.")

    view_type.add_argument(
        "--detail", action="store_true", help="Display more detailed info for results."
    )

    view_parser.add_argument("--view", type=str, help="View model to use")

    view_parser.add_argument(
        "--cols",
        nargs="+",
        action=ExtendAction,
        help="Custom columns for table output. Also limits the fields "
        "of each object in --json output.",
    )

    view_parser.add_argument(
        "--sort",
        nargs="+",
        action=ExtendAction,
        metavar="FIELD",
        help="Sort results by attribute path(s) (e.g. 'address', 'vlan.vid'). "
        "IP addresses sort numerically; prefix FIELD with '-' for descending "
        "(use the --sort=-FIELD form).",
    )

    view_parser.add_argument(
        "--delim",
        metavar="SEP",
        help="Separate columns with SEP instead of a padded table "
        "(e.g. '|'; escapes like '\\t' are decoded).",
    )

    view_parser.add_argument(
        "--nh", "--no-header", action="store_true", help="Disable header row in results"
    )

    return view_parser


class BaseSubCommand:
    """Base sub-command to build commands from."""

    name = "base"
    parser_kwargs = dict(help="")
    view_options = False
    default_loglevel = logging.WARNING

    def __init__(self, subparser):
        """Add sub-command parser to subparser object."""
        parser_kwargs = dict(self.parser_kwargs)
        parents = list(parser_kwargs.get("parents", []))
        parents.append(get_common_parser())

        if self.view_options:
            parents.append(get_view_parser())
        parser_kwargs["parents"] = parents

        self.name = self.name.lower()

        if "formatter_class" not in parser_kwargs.keys():
            parser_kwargs["formatter_class"] = RawTextHelpFormatter

        if "description" not in parser_kwargs.keys():
            parser_kwargs["description"] = dedent(getdoc(self))

        if "epilog" not in parser_kwargs.keys():
            parser_kwargs["epilog"] = dedent(getdoc(self.run))

        # try to resolve conflicting sub_command names
        if self.name in dict(subparser._get_kwargs())["choices"].keys():
            if self.__module__.split(".")[0] == "user_commands":
                self.name = "user_{}".format(self.name)
            else:
                prefix = self.__module__.split(".")[0].replace("nbcli_", "")
                self.name = "{}_{}".format(prefix, self.name)

        self.parser = subparser.add_parser(self.name, **parser_kwargs)
        self.parser.set_defaults(func=self._pre_run_)
        self.setup()

    def _pre_run_(self, args):
        self.args = args
        self.logger = logging.getLogger("nbcli." + self.name)
        self._set_log_level_()
        capture = LogCapture()
        self._log_capture = capture
        nbcli_logger = logging.getLogger("nbcli")
        nbcli_logger.addHandler(capture)
        try:
            self.netbox = self.create_session()
            if self.view_options:
                sep = decode_delim(self.args.delim)
                nbopts = dict(
                    json_view=self.args.json,
                    detail_view=self.args.detail,
                    view_model=self.args.view,
                    cols=self.args.cols,
                    disable_header=self.args.nh,
                    sort=self.args.sort,
                    sep=sep,
                )

                self.nbprint = functools.partial(nbprint, **nbopts)
            self.logger.debug(args)

            self.run()
        except CommandExit as e:
            self._emit_json_error(
                e.kind,
                e.message,
                e.exit_code,
                details=e.details,
                data=e.data,
                capture=capture,
            )
            raise
        except SystemExit as e:
            exit_code = e.code if isinstance(e.code, int) else EXIT_ERROR
            if exit_code != 0:
                self._emit_json_error(
                    "command_exit",
                    f"Command exited with status {exit_code}",
                    exit_code,
                    capture=capture,
                )
            raise
        except Exception as e:
            from traceback import print_tb

            kind, exit_code, details = exception_metadata(e)
            self.logger.critical("%s: %s", type(e).__name__, str(e))

            if self.logger.parent.level <= 10:
                print_tb(e.__traceback__)
            if self.logger.parent.level == 1:
                try:
                    from ipdb import post_mortem
                except ModuleNotFoundError:
                    from pdb import post_mortem
                print("\n*** Entering debugger! (type '?' for help, or 'q' to quit) ***\n")
                post_mortem()

            self._emit_json_error(
                kind,
                e,
                exit_code,
                details=details,
                data=getattr(e, "data", None),
                capture=capture,
            )
            sys.exit(exit_code)
        except KeyboardInterrupt:
            self.logger.warning("Interrupted by user.")
            self._emit_json_error(
                "interrupted",
                "Interrupted by user.",
                EXIT_INTERRUPTED,
                capture=capture,
            )
            sys.exit(EXIT_INTERRUPTED)
        finally:
            nbcli_logger.removeHandler(capture)

    def _emit_json_error(
        self,
        kind,
        message,
        exit_code,
        details=None,
        data=None,
        capture=None,
    ):
        """Emit the uniform JSON error document when --json was requested."""
        if not getattr(self.args, "json", False):
            return
        errors = [error_object(kind, message, exit_code, details)]
        print_json_envelope(
            self.name,
            ok=False,
            data=data,
            warnings=capture.entries() if capture else [],
            errors=errors,
        )

    def emit_json(self, data):
        """Print a successful uniform JSON document for this command."""
        capture = getattr(self, "_log_capture", None)
        print_json_envelope(
            self.name,
            ok=True,
            data=data,
            warnings=capture.entries() if capture else [],
        )

    def _set_log_level_(self):
        """Set the loglevel based on the arguments passed."""
        level = self.default_loglevel

        if self.args.quiet:
            level = level + (10 * self.args.quiet)
            if level > 100:
                level = 100

        if self.args.verbose:
            level = level - (10 * self.args.verbose)
            if level < 1:
                level = 1

        self.logger.parent.setLevel(level)
        self.logger.root.setLevel(level)

    def fail(
        self,
        message,
        *args,
        kind="command_error",
        exit_code=EXIT_ERROR,
        details=None,
        data=None,
    ):
        """Log a fatal command error and exit with semantic error metadata."""
        self.logger.critical(message, *args)
        try:
            rendered = message % args if args else message
        except (TypeError, ValueError):
            rendered = str(message)
        raise CommandExit(
            rendered,
            exit_code=exit_code,
            kind=kind,
            details=details,
            data=data,
        )

    def _nbcli_conf(self):
        """Return the [nbcli] config section as a dict."""
        conf = getattr(getattr(self.netbox, "nbcli", None), "conf", None)
        section = getattr(conf, "nbcli", {})
        return section if isinstance(section, dict) else {}

    def _conf_bool(self, key, default=False):
        """Read a boolean nbcli config option."""
        return config_bool(self._nbcli_conf().get(key), default)

    def is_non_interactive(self):
        """Return whether prompts must be replaced by failures."""
        if getattr(self.args, "non_interactive", False):
            return True
        return self._conf_bool("non_interactive")

    def is_read_only(self):
        """Return whether NetBox writes are disabled for this session."""
        return self._conf_bool("read_only")

    def enforce_writable(self):
        """Fail the command when the session is configured read-only."""
        if self.is_read_only():
            self.fail(
                "NetBox writes are disabled (nbcli.read_only); '%s' cannot write.",
                self.name,
                kind="read_only",
                exit_code=EXIT_CONFLICT,
            )

    def create_session(self):
        """Return the NetBox session for this command; None to skip session setup."""
        profile = getattr(self.args, "profile", None)
        if profile:
            return get_session(profile=profile)
        return get_session()

    def setup(self):
        """Define additional parser options for sub command."""
        pass

    def run(self):
        """Execute subcommand."""
        pass
