"""
test_settings

Tests for settings.py: defaults without a config file, partial overrides,
event rules, and rejection of unknown or invalid settings.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import settings  # noqa: E402

######################################################################################
#                                Functions / Classes                                 #
######################################################################################


class SettingsTest(unittest.TestCase):
    """
    SettingsTest

    settings.load against temp config files.
    """

    def setUp(self):
        """
        setUp

        Creates a temp folder for config files.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.toml"

    def load(self, text):
        """
        load

        Writes a config file and loads it.

        Args:
            text (str): config.toml contents.

        Returns:
            settings.Settings: The result.
        """
        self.path.write_text(text, encoding="utf-8")
        return settings.load(self.path)

    def test_without_a_config_everything_is_enabled(self):
        """
        test_without_a_config_everything_is_enabled

        A missing config.toml gives every trigger, no rules, and both tasks.
        """
        config = settings.load(self.path)
        self.assertEqual(config.triggers, settings.TRIGGERS)
        self.assertEqual(config.rules, ())
        self.assertEqual(
            (config.folder, config.distro, config.keepalive, config.start_task_name,
             config.update, config.update_task_name),
            ("\\wsl2-systemd-windows-bridge\\", "", True, "Start WSL2", True, "Update WSL2"),
        )

    def test_example_config_matches_the_defaults(self):
        """
        test_example_config_matches_the_defaults

        config.example.toml documents exactly the defaults (its rules are commented out).
        """
        example = Path(__file__).resolve().parent.parent / "config.example.toml"
        self.assertEqual(settings.load(example), settings.load(self.path))

    def test_partial_overrides_keep_the_other_defaults(self):
        """
        test_partial_overrides_keep_the_other_defaults

        Disabled triggers drop out (order kept); unset task keys keep defaults.
        """
        config = self.load(
            "[triggers]\nidle = false\nconnect-remote = false\ndisconnect-remote = false\n"
            "[tasks]\nfolder = '\\Custom\\'\nupdate = false\n"
        )
        self.assertEqual(
            config.triggers,
            ("startup", "logon", "lock", "unlock", "connect-local", "disconnect-local", "resume"),
        )
        self.assertEqual((config.folder, config.update, config.keepalive), ("\\Custom\\", False, True))

    def test_root_folder_and_a_distro_are_accepted(self):
        """
        test_root_folder_and_a_distro_are_accepted

        '\\' is the Task Scheduler root; a distro name is passed through.
        """
        config = self.load("[tasks]\nfolder = '\\'\ndistro = \"Ubuntu-24.04\"\n")
        self.assertEqual((config.folder, config.distro), ("\\", "Ubuntu-24.04"))

    def test_event_rules(self):
        """
        test_event_rules

        A rule takes a source and/or id, or an XPath query.
        """
        config = self.load(
            "[[event_rule]]\nname = 'usb'\nlog = 'System'\nsource = 'Kernel-PnP'\nid = 400\n"
            "[[event_rule]]\nname = 'ps-start'\nlog = 'Windows PowerShell'\nid = 400\n"
            "[[event_rule]]\nname = 'custom'\nlog = 'Application'\nquery = '*[System[Level=2]]'\n"
        )
        self.assertEqual(config.rules, (
            settings.Rule(name="usb", log="System", source="Kernel-PnP", id=400, query=""),
            settings.Rule(name="ps-start", log="Windows PowerShell", source="", id=400, query=""),
            settings.Rule(name="custom", log="Application", source="", id=None, query="*[System[Level=2]]"),
        ))

    def test_keepalive_can_be_turned_off_with_update(self):
        """
        test_keepalive_can_be_turned_off_with_update

        Without the keep-alive task there is nothing for the update task to start.
        """
        config = self.load("[tasks]\nkeepalive = false\nupdate = false\n")
        self.assertEqual((config.keepalive, config.update), (False, False))

    def test_invalid_settings_are_rejected(self):
        """
        test_invalid_settings_are_rejected

        Unknown keys, wrong types, bad names, incomplete or conflicting rules,
        and update without keepalive all fail.
        """
        rule = "[[event_rule]]\nname = 'r'\nlog = 'System'\n"
        for text in (
            "colour = 1\n",
            "triggers = 5\n",
            "[events]\nlock = true\n",
            "[triggers]\nsuspend = true\n",
            "[triggers]\nlock = 'no'\n",
            "[tasks]\nenabled = true\n",
            "[tasks]\nupdate = 1\n",
            "[tasks]\nfolder = 'Custom'\n",
            "[tasks]\nfolder = '\\a\\b\\'\n",
            "[tasks]\nstart_task_name = \"it's\"\n",
            "[tasks]\nstart_task_name = ''\n",
            "[tasks]\ndistro = 'my distro'\n",
            "[tasks]\nstart_task_name = 'Same'\nupdate_task_name = 'Same'\n",
            "[tasks]\nkeepalive = false\n",
            "event_rule = 5\n",
            "[[event_rule]]\nlog = 'System'\nid = 1\n",
            "[[event_rule]]\nname = 'r'\nid = 1\n",
            rule,
            rule + "id = 1\nquery = '*'\n",
            rule + "id = true\n",
            rule + "source = \"it's\"\n",
            rule + "colour = 1\nid = 1\n",
            "[[event_rule]]\nname = 'Bad Name'\nlog = 'System'\nid = 1\n",
            rule + "id = 1\n" + rule + "id = 2\n",
            "not toml\n",
        ):
            with self.subTest(text=text), self.assertRaises(settings.SettingsError):
                self.load(text)


class PowershellTest(unittest.TestCase):
    """
    PowershellTest

    settings.powershell with wslpath faked.
    """

    def setUp(self):
        """
        setUp

        Clears the cached path before and after each test.
        """
        settings.powershell.cache_clear()
        self.addCleanup(settings.powershell.cache_clear)

    def test_path_comes_from_wslpath(self):
        """
        test_path_comes_from_wslpath

        wslpath maps the standard Windows location to this distro's mount.
        """
        result = mock.Mock(stdout="/win/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe\n")
        with mock.patch.object(settings.subprocess, "run", return_value=result) as run:
            path = settings.powershell()
        self.assertEqual(path, "/win/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
        self.assertEqual(run.call_args.args[0], ["wslpath", "-u", settings.POWERSHELL_WINDOWS])

    def test_missing_wslpath_is_a_settings_error(self):
        """
        test_missing_wslpath_is_a_settings_error

        Outside WSL (no wslpath) the error is reported, not raised raw.
        """
        with mock.patch.object(settings.subprocess, "run", side_effect=FileNotFoundError("wslpath")), \
                self.assertRaises(settings.SettingsError):
            settings.powershell()


if __name__ == "__main__":
    unittest.main()
