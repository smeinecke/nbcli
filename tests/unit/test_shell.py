"""Unit tests for the shell execution environment."""

import logging
from unittest.mock import MagicMock

from nbcli.commands.shell import Shell
from nbcli.core.utils import ResMgr


def _netbox():
    nb = MagicMock(name="netbox")
    nb.version = "4.5.0"
    nb.nbcli.rm = ResMgr()
    return nb


def test_python_script_runs_with_main_name(tmp_path, capsys):
    """Scripts executed through the shell get normal python -i script semantics."""
    script = tmp_path / "script.py"
    script.write_text(
        "import sys\n"
        "print('name:', __name__)\n"
        "print('argv0:', sys.argv[0])\n"
        "print('file:', __file__)\n"
    )
    shell = Shell(
        _netbox(),
        interactive_shell="python",
        script=str(script),
        logger=logging.getLogger("nbcli.test"),
    )

    shell.python()

    captured = capsys.readouterr()
    assert captured.out == (
        "name: __main__\nargv0: {}\nfile: {}\n".format(script, script)
    )
    assert "NameError" not in captured.err


def test_python_script_exception_propagates_as_command_failure(tmp_path):
    """A failing non-interactive script must not be swallowed with a success exit."""
    script = tmp_path / "failing.py"
    script.write_text("raise RuntimeError('boom')\n")
    shell = Shell(
        _netbox(),
        interactive_shell="python",
        script=str(script),
        logger=logging.getLogger("nbcli.test"),
    )

    try:
        shell.python()
    except RuntimeError as exc:
        assert str(exc) == "boom"
    else:
        raise AssertionError("script exception was swallowed")


def test_python_interactive_script_exception_still_enters_shell(tmp_path, monkeypatch):
    """python -i semantics keep the interactive shell open after script errors."""
    import code

    entered = []
    monkeypatch.setattr(
        code.InteractiveConsole,
        "interact",
        lambda console, banner="": entered.append(True),
    )
    script = tmp_path / "failing.py"
    script.write_text("raise RuntimeError('boom')\n")
    shell = Shell(
        _netbox(),
        interactive_shell="python",
        script=str(script),
        interact=True,
        logger=logging.getLogger("nbcli.test"),
    )

    shell.python()

    assert entered == [True]


def test_shell_rejects_script_and_command_together(tmp_path):
    """Two different programs must not be accepted with one silently ignored."""
    script = tmp_path / "script.py"
    script.write_text("print('script')\n")

    try:
        Shell(
            _netbox(),
            interactive_shell="python",
            script=str(script),
            cmd="print('cmd')",
            logger=logging.getLogger("nbcli.test"),
        )
    except ValueError as exc:
        assert "mutually exclusive" in str(exc)
    else:
        raise AssertionError("script and -c were accepted together")


def test_python_script_can_import_sibling_modules(tmp_path, capsys):
    """Script execution gets normal Python sys.path[0] behavior."""
    tmp_path.joinpath("helper_for_shell.py").write_text("VALUE = 'sibling-ok'\n")
    script = tmp_path / "uses_helper.py"
    script.write_text("import helper_for_shell\nprint(helper_for_shell.VALUE)\n")
    shell = Shell(
        _netbox(),
        interactive_shell="python",
        script=str(script),
        logger=logging.getLogger("nbcli.test"),
    )

    shell.python()

    assert "sibling-ok" in capsys.readouterr().out
