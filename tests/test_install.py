"""
test_install

Tests for install.py. subprocess.run is replaced by a recording fake;
nothing touches the real user systemd instance or linger setting.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import install  # noqa: E402

######################################################################################
#                                      Globals                                       #
######################################################################################

LINKS = [("systemctl", "--user", "link", str(target)) for target in install.TARGET_FILES]
ENABLE = ("systemctl", "--user", "enable", "--now", str(install.SERVICE_FILE))
SHOW_LINGER = ("loginctl", "show-user", install.getpass.getuser(), "--property=Linger", "--value")
ENABLE_LINGER = ("loginctl", "enable-linger")
DISABLE_LINGER = ("loginctl", "disable-linger")
UNDO = [
    ("systemctl", "--user", "stop", install.SERVICE_FILE.name),
    ("systemctl", "--user", "disable", install.SERVICE_FILE.name),
    *(
        command
        for target in reversed(install.TARGET_FILES)
        for command in (("systemctl", "--user", "stop", target.name), ("systemctl", "--user", "disable", target.name))
    ),
]

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


class FakeRun:
    """
    FakeRun

    Stands in for subprocess.run: records every command and fails the ones
    that start with a configured prefix.

    Args:
        linger (str): What `loginctl show-user` reports ("yes" or "no").
        fail (tuple): Command prefixes (tuples) that exit non-zero.
    """

    def __init__(self, linger="no", fail=()):
        """
        __init__

        Stores the configured answers and starts an empty call record.

        Args:
            linger (str): What `loginctl show-user` reports.
            fail (tuple): Command prefixes that exit non-zero.
        """
        self.linger = linger
        self.fail = fail
        self.calls = []

    def __call__(self, args, capture_output, text):
        """
        __call__

        Records the command and returns a canned result.

        Args:
            args (list): The command line.
            capture_output (bool): Ignored.
            text (bool): Ignored.

        Returns:
            SimpleNamespace: returncode, stdout, stderr.
        """
        command = tuple(args)
        self.calls.append(command)
        failed = any(command[: len(prefix)] == prefix for prefix in self.fail)
        stdout = self.linger + "\n" if command[:2] == ("loginctl", "show-user") else ""
        return SimpleNamespace(returncode=1 if failed else 0, stdout=stdout, stderr="failed" if failed else "")


class InstallTest(unittest.TestCase):
    """
    InstallTest

    Install/uninstall behavior against a FakeRun.
    """

    def setUp(self):
        """
        setUp

        Points LINGER_MARKER at a temp folder so tests never write into the project.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(install, "LINGER_MARKER", Path(tmp.name) / "marker")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.marker = install.LINGER_MARKER

    def use(self, fake):
        """
        use

        Installs a FakeRun in place of subprocess.run for this test.

        Args:
            fake (FakeRun): The fake to use.

        Returns:
            FakeRun: The same fake.
        """
        patcher = mock.patch.object(install.subprocess, "run", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_every_target_file_is_found(self):
        """
        test_every_target_file_is_found

        The glob finds the seven event targets.
        """
        self.assertEqual(len(install.TARGET_FILES), 7)

    def test_install_and_uninstall_reverse_each_other_when_linger_was_off(self):
        """
        test_install_and_uninstall_reverse_each_other_when_linger_was_off

        Install links the targets, enables the service, then enables linger;
        uninstall undoes them in reverse.
        """
        fake = self.use(FakeRun(linger="no"))
        self.assertEqual(install.install(), 0)
        self.assertEqual(fake.calls, [*LINKS, ENABLE, SHOW_LINGER, ENABLE_LINGER])
        self.assertTrue(self.marker.exists())

        fake.calls.clear()
        self.assertEqual(install.uninstall(), 0)
        self.assertEqual(fake.calls, [DISABLE_LINGER, *UNDO])
        self.assertFalse(self.marker.exists())

    def test_linger_that_was_already_on_is_left_alone(self):
        """
        test_linger_that_was_already_on_is_left_alone

        Install does not enable linger and uninstall does not disable it.
        """
        fake = self.use(FakeRun(linger="yes"))
        install.install()
        self.assertEqual(fake.calls, [*LINKS, ENABLE, SHOW_LINGER])
        self.assertFalse(self.marker.exists())
        fake.calls.clear()
        install.uninstall()
        self.assertEqual(fake.calls, UNDO)

    def test_reinstall_keeps_ownership_of_linger(self):
        """
        test_reinstall_keeps_ownership_of_linger

        Installing again after install turned linger on still lets uninstall turn it off.
        """
        fake = self.use(FakeRun(linger="no"))
        install.install()
        fake.linger = "yes"
        install.install()
        fake.calls.clear()
        install.uninstall()
        self.assertEqual(fake.calls, [DISABLE_LINGER, *UNDO])

    def test_failed_link_rolls_back(self):
        """
        test_failed_link_rolls_back

        A failing first link returns 1 and runs the uninstall steps.
        """
        fake = self.use(FakeRun(fail=(LINKS[0],)))
        self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls, [LINKS[0], *UNDO])

    def test_failed_enable_rolls_back_the_links(self):
        """
        test_failed_enable_rolls_back_the_links

        A failing service enable undoes the target links.
        """
        fake = self.use(FakeRun(fail=(ENABLE,)))
        self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls, [*LINKS, ENABLE, *UNDO])

    def test_failed_enable_linger_rolls_back_everything(self):
        """
        test_failed_enable_linger_rolls_back_everything

        A failing enable-linger undoes everything and leaves no marker.
        """
        fake = self.use(FakeRun(fail=(ENABLE_LINGER,)))
        self.assertEqual(install.install(), 1)
        self.assertEqual(fake.calls[-len(UNDO) - 1:], [DISABLE_LINGER, *UNDO])
        self.assertFalse(self.marker.exists())

    def test_uninstall_when_nothing_is_installed_still_succeeds(self):
        """
        test_uninstall_when_nothing_is_installed_still_succeeds

        Failing undo steps are only warnings.
        """
        self.use(FakeRun(fail=(("systemctl",),)))
        self.assertEqual(install.uninstall(), 0)

    def test_marker_is_kept_when_disable_linger_fails(self):
        """
        test_marker_is_kept_when_disable_linger_fails

        The record that install owns linger survives a failed disable-linger.
        """
        self.use(FakeRun(fail=(DISABLE_LINGER,)))
        self.marker.touch()
        install.uninstall()
        self.assertTrue(self.marker.exists())

    def test_main_without_arguments_prints_help(self):
        """
        test_main_without_arguments_prints_help

        No arguments prints usage and returns 1 without running anything.
        """
        fake = self.use(FakeRun())
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["install.py"]), contextlib.redirect_stdout(out):
            self.assertEqual(install.main(), 1)
        self.assertIn("usage:", out.getvalue())
        self.assertEqual(fake.calls, [])

    def test_main_dispatches_the_action(self):
        """
        test_main_dispatches_the_action

        `install` and `uninstall` run the matching function.
        """
        fake = self.use(FakeRun(linger="yes"))
        with mock.patch.object(sys, "argv", ["install.py", "install"]):
            self.assertEqual(install.main(), 0)
        self.assertEqual(fake.calls, [*LINKS, ENABLE, SHOW_LINGER])
        fake.calls.clear()
        with mock.patch.object(sys, "argv", ["install.py", "uninstall"]):
            self.assertEqual(install.main(), 0)
        self.assertEqual(fake.calls, UNDO)


if __name__ == "__main__":
    unittest.main()
