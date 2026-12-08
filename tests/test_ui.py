"""The page in a real browser against the real server, started the way the Desktop
shortcut starts it (in the background, no console). Skipped if no browser."""
import os
import signal
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "src"))

import requests  # noqa: E402

import desktop  # noqa: E402

try:
    from playwright.sync_api import Error as BrowserError, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def launch(p):
    try:
        return p.chromium.launch(channel="chrome")
    except BrowserError:
        return p.chromium.launch()


@unittest.skipUnless(sync_playwright, "playwright not installed")
class PageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(tempfile.mkdtemp()).resolve()
        cls.port = free_port()
        cls.url = f"http://127.0.0.1:{cls.port}/"
        cls.log = cls.home / "app.log"
        desktop.spawn_detached([desktop.background_python(), str(TESTS / "fake_app.py"), str(cls.port), str(cls.home)],
                               TESTS, cls.log)
        for _ in range(80):
            time.sleep(0.25)
            try:
                if requests.get(cls.url + "api/ping", timeout=1).ok:
                    break
            except requests.RequestException:
                pass
        else:
            raise AssertionError("the app didn't start: " + cls.log.read_text(encoding="utf-8", errors="replace"))
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = launch(cls.playwright)
        except BrowserError as e:
            cls.playwright.stop()
            cls.stop_app()
            raise unittest.SkipTest(f"no browser: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.stop_app()

    @classmethod
    def stop_app(cls):
        os.kill(int((cls.home / "app.pid").read_text(encoding="utf-8")), signal.SIGTERM)

    def setUp(self):
        self.problems: list[str] = []
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 720})
        self.page.set_default_timeout(20000)
        self.page.on("pageerror", lambda e: self.problems.append(f"page error: {e}"))
        self.page.on("response", lambda r: self.problems.append(f"{r.status} {r.url}: {r.text()}") if r.status >= 400 else None)
        self.page.goto(self.url)
        self.page.wait_for_selector(".course", state="attached")
        self.page.evaluate("document.querySelectorAll('details.term').forEach(d => d.open = true)")

    def tearDown(self):
        self.page.close()

    def expect(self, selector: str):
        try:
            self.page.wait_for_selector(selector)
        except BrowserError:
            self.fail(f"never saw {selector}. {self.problems}\n{self.page.inner_text('body')[-1500:]}")

    def folder_of(self, course_id: int):
        return next(c for c in requests.get(self.url + "api/courses", timeout=10).json() if c["id"] == course_id)["folder"]

    def test_opening_a_course_lists_its_files(self):
        self.page.click('.course[data-id="101"]')
        self.expect('#detail .item:has-text("Slides- week 1-.pdf")')
        self.assertEqual(self.problems, [])

    def test_use_this_folder(self):
        self.page.click('input[data-sync="102"]')
        self.page.click('#modal [data-folder="suggested"]')
        self.expect('input[data-sync="102"]:checked')
        self.assertEqual(Path(self.folder_of(102)), self.home / "ISB Courses" / "T8" / "PRMS")
        self.assertEqual(self.problems, [])

    def test_choose_another_folder(self):
        self.page.click('input[data-sync="103"]')
        self.page.click('#modal [data-folder="browse"]')
        self.expect('input[data-sync="103"]:checked')
        self.assertEqual(Path(self.folder_of(103)), self.home / "Picked folder")
        self.assertEqual(self.problems, [])

    def test_a_failure_is_shown_in_the_popup_and_logged(self):
        broken = self.home / "dialog-broken"
        broken.touch()
        self.addCleanup(broken.unlink)
        self.page.click('input[data-sync="101"]')
        self.page.click('#modal [data-folder="browse"]')
        self.expect('#modalNote:has-text("blocked")')
        logged = (self.home / "data" / "problems.log").read_text(encoding="utf-8")
        self.assertIn('page: folder popup: "browse" clicked', logged)
        self.assertIn("/api/pick-folder -> 500", logged)

        self.page.click("#modal [data-report]")
        self.expect("#reportText")
        report = self.page.input_value("#reportText")
        self.assertIn("problem report", report)
        self.assertIn("Windows couldn't open the folder window: blocked", report)
        self.page.click("#copyReport")
        self.expect("#toast:visible")


if __name__ == "__main__":
    unittest.main()
