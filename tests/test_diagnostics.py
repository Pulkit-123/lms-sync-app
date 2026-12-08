"""The problem log a student sends: useful, and free of secrets."""
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("LMS_SYNC_DATA", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import diagnostics  # noqa: E402


class ProblemLogTest(unittest.TestCase):
    def test_tokens_and_account_name_are_hidden(self):
        home = "C:\\Users\\Asha Rao"
        text = diagnostics.redact(
            "GET https://x/f.pdf?token=abc123&a=1 wstoken: def456 MOODLE_WSTOKEN=ghi789\n"
            "saved C:\\Users\\Asha Rao\\ISB Courses and 'C:\\\\Users\\\\Asha Rao\\\\x' and c:/users/asha rao/y", home)
        for secret in ("abc123", "def456", "ghi789", "Asha", "asha"):
            self.assertNotIn(secret, text)
        self.assertIn("~\\ISB Courses", text)

    def test_recorded_entries_come_back_in_the_report_and_stay_bounded(self):
        diagnostics.record("folder window: opening")
        report = diagnostics.report("9.9.9", "Chrome")
        self.assertIn("LMS Sync 9.9.9", report)
        self.assertIn("folder window: opening", report)
        for _ in range(3):
            diagnostics.record("x" * diagnostics.MAX_BYTES)
        diagnostics.record("last")
        self.assertLess(diagnostics.LOG_PATH.stat().st_size, 2 * diagnostics.MAX_BYTES)

    def test_entries_written_at_the_same_moment_all_survive(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda n: diagnostics.record(f"entry-{n:03d}-end"), range(200)))
        logged = diagnostics.LOG_PATH.read_text(encoding="utf-8")
        self.assertEqual([n for n in range(200) if f"entry-{n:03d}-end\n" not in logged], [])


if __name__ == "__main__":
    unittest.main()
