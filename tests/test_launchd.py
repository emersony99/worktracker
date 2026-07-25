"""Tests for the launchd packaging (TASK 19).

Validates launchd/com.worktracker.agent.plist as a well-formed LaunchAgent
(parsed with plistlib) and checks that install.sh / uninstall.sh exist and
reference the job label. Pure stdlib; runs anywhere.
"""
from __future__ import annotations

import plistlib
import stat
from pathlib import Path

import pytest

LABEL = "com.worktracker.agent"

# launchd/ sits next to the tests/ directory at the project root.
LAUNCHD_DIR = Path(__file__).resolve().parent.parent / "launchd"
PLIST_PATH = LAUNCHD_DIR / "com.worktracker.agent.plist"
INSTALL_SH = LAUNCHD_DIR / "install.sh"
UNINSTALL_SH = LAUNCHD_DIR / "uninstall.sh"


@pytest.fixture(scope="module")
def plist() -> dict:
    """Parse the plist once via plistlib (also asserts it is valid XML plist)."""
    with PLIST_PATH.open("rb") as fh:
        return plistlib.load(fh)


def test_plist_file_exists():
    assert PLIST_PATH.is_file(), f"missing plist: {PLIST_PATH}"


def test_label(plist):
    assert plist["Label"] == LABEL


def test_program_arguments_run_daemon(plist):
    args = plist["ProgramArguments"]
    assert isinstance(args, list)
    assert args, "ProgramArguments must not be empty"
    # Must invoke `python3 -m worktracker.daemon`.
    assert "python3" in args
    assert "-m" in args
    assert "worktracker.daemon" in args
    # `-m` immediately precedes the module name.
    assert args[args.index("-m") + 1] == "worktracker.daemon"


def test_run_at_load_true(plist):
    assert plist["RunAtLoad"] is True


def test_process_type_background(plist):
    assert plist["ProcessType"] == "Background"


def test_low_priority_io(plist):
    assert plist["LowPriorityIO"] is True


def test_keep_alive_with_throttling(plist):
    # KeepAlive present (dict form here) and a sane throttle interval set.
    assert "KeepAlive" in plist
    assert isinstance(plist["ThrottleInterval"], int)
    assert plist["ThrottleInterval"] > 0


def test_log_paths_under_worktracker_dir(plist):
    for key in ("StandardOutPath", "StandardErrorPath"):
        path = plist[key]
        assert path.startswith("~/.worktracker/"), f"{key}={path!r}"


def test_install_script_exists_and_references_label():
    assert INSTALL_SH.is_file(), f"missing {INSTALL_SH}"
    text = INSTALL_SH.read_text()
    assert LABEL in text
    # Uses the modern bootstrap domain syntax.
    assert "bootstrap" in text
    assert "gui/" in text


def test_uninstall_script_exists_and_references_label():
    assert UNINSTALL_SH.is_file(), f"missing {UNINSTALL_SH}"
    text = UNINSTALL_SH.read_text()
    assert LABEL in text
    # Uses the modern bootout domain syntax.
    assert "bootout" in text
    assert "gui/" in text


def test_scripts_are_executable():
    """install/uninstall should be runnable shell scripts."""
    for script in (INSTALL_SH, UNINSTALL_SH):
        mode = script.stat().st_mode
        assert mode & stat.S_IXUSR, f"{script} is not user-executable"
