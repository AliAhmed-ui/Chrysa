"""Windows shortcuts pick up a new icon after an update (chrysa.shortcuts)."""

import os
import time
import unittest
from unittest import mock

from chrysa import shortcuts
from tests.helpers import TempDirCase


class Shortcuts(TempDirCase):
    def setUp(self):
        super().setUp()
        self.icon = self.tmp / "chrysa.ico"
        self.icon.write_bytes(b"\0")
        self.link = self.tmp / "Chrysa.lnk"
        self.link.write_bytes(b"\0")

    def age(self, path, seconds):
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))

    def test_a_shortcut_older_than_the_icon_is_stale(self):
        self.age(self.link, 100)
        self.assertTrue(shortcuts.stale(self.link, self.icon))
        self.age(self.icon, 200)
        self.assertFalse(shortcuts.stale(self.link, self.icon))
        self.assertFalse(shortcuts.stale(self.tmp / "missing.lnk", self.icon))

    def test_the_command_only_changes_the_icon_and_quotes_paths(self):
        command = shortcuts.refresh_command(self.tmp / "it's.lnk", self.icon)
        self.assertEqual(command[0], "powershell.exe")
        self.assertIn("IconLocation", command[-1])
        self.assertIn("it''s.lnk", command[-1])
        self.assertNotIn("TargetPath", command[-1])

    def test_stale_shortcuts_are_refreshed_only_on_windows(self):
        self.age(self.icon, 50)
        self.age(self.link, 100)
        run = mock.Mock()
        with mock.patch.object(shortcuts, "windows_shortcuts", return_value=[self.link]), \
             mock.patch.object(shortcuts, "ICON", self.icon), \
             mock.patch.object(shortcuts, "refresh_command", side_effect=lambda link: ["x", str(link)]):
            with mock.patch.object(shortcuts.sys, "platform", "linux"):
                self.assertEqual(shortcuts.refresh_icons(run), 0)
            with mock.patch.object(shortcuts.sys, "platform", "win32"):
                self.assertEqual(shortcuts.refresh_icons(run), 1)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
