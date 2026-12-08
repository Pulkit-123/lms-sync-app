"""A folder window that fails to open must be an error, not a silent "cancelled"."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import desktop  # noqa: E402


def finished(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class DialogResultTest(unittest.TestCase):
    def test_chosen_cancelled_and_broken(self):
        self.assertEqual(desktop._dialog_result(finished(out="C:\\A\\B\r\n"), "folder"), "C:\\A\\B")
        self.assertIsNone(desktop._dialog_result(finished(), "folder"))
        with self.assertRaisesRegex(OSError, "not allowed here"):
            desktop._dialog_result(finished(1, err="Add-Type : not allowed here"), "folder")


@unittest.skipUnless(desktop.WINDOWS and os.environ.get("CI"), "opens real windows: Windows CI only")
class RealDialogScriptTest(unittest.TestCase):
    def test_the_folder_and_file_windows_open_and_wait_for_a_choice(self):
        real = desktop._powershell
        for show in (desktop.pick_folder, desktop.pick_file):
            with self.subTest(show.__name__), mock.patch.object(
                    desktop, "_powershell", lambda script, args=(), timeout=0: real(script, args, timeout=25)):
                with self.assertRaises(subprocess.TimeoutExpired):  # a broken script would return at once
                    show()


if __name__ == "__main__":
    unittest.main()
