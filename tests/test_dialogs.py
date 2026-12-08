"""A folder window that fails to open must be an error, not a silent "cancelled"."""
import subprocess
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
