"""Regression tests for macOS bug fixes (server security, downloads, updater)."""
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("LMS_SYNC_DATA", tempfile.mkdtemp())
SRC = Path(__file__).parent.parent / "src"
TESTS = Path(__file__).parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(TESTS))

import browser
import links
import moodle_client
import requests
import server
import state
import updater
from fake_github import FakeGitHub, make_zip


class ServerSecurityBugfixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.Server(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_empty_extension_token_file_is_regenerated_and_cannot_bypass_auth(self):
        token_file = Path(tempfile.mkdtemp()) / "extension_token"
        token_file.write_text("   \n", encoding="utf-8")
        with mock.patch.object(server, "TOKEN_PATH", token_file):
            resp = requests.get(f"{self.base}/api/ext/courses", timeout=5)
            self.assertEqual(resp.status_code, 403)
            self.assertTrue(server.extension_token())
            if os.name != "nt":  # Windows has no owner-only mode bits
                self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)

    def test_non_dict_json_body_returns_400_not_500(self):
        resp = requests.post(
            f"{self.base}/api/log",
            data="[]",
            headers={"Content-Type": "application/json"},
            timeout=5,
        )
        self.assertEqual(resp.status_code, 400)


class DownloadBugfixTest(unittest.TestCase):
    def test_download_via_wstoken_raises_invalid_token_on_json_error(self):
        err_resp = mock.Mock(
            content=b'{"error":"Invalid token","errorcode":"invalidtoken"}',
            headers={"content-type": "application/json"},
            json=lambda: {"error": "Invalid token", "errorcode": "invalidtoken"},
        )
        with (
            mock.patch.object(moodle_client, "WSTOKEN", "tok"),
            mock.patch.object(moodle_client.requests, "get", return_value=err_resp),
            self.assertRaises(moodle_client.InvalidTokenError),
        ):
            moodle_client.download_via_wstoken("https://elearn.isb.edu/webservice/pluginfile.php/1/f.pdf")

    def test_download_via_wstoken_allows_normal_json_file(self):
        ok_resp = mock.Mock(
            content=b'{"course":"Data","items":[1,2]}',
            headers={"content-type": "application/json"},
            json=lambda: {"course": "Data", "items": [1, 2]},
        )
        with mock.patch.object(moodle_client, "WSTOKEN", "tok"), \
             mock.patch.object(moodle_client.requests, "get", return_value=ok_resp):
            self.assertEqual(
                moodle_client.download_via_wstoken("https://elearn.isb.edu/webservice/pluginfile.php/1/data.json"),
                b'{"course":"Data","items":[1,2]}',
            )

    def test_browser_fetch_rejects_http_errors_and_treats_401_403_as_needs_login(self):
        ctx = mock.Mock()
        ctx.request.get.side_effect = [
            mock.Mock(url="https://elearn.isb.edu/mod/filewithwatermark/view.php?id=1", status=403, body=lambda: b"forbidden"),
            mock.Mock(url="https://elearn.isb.edu/mod/filewithwatermark/view.php?id=2", status=200, body=lambda: b"pdf"),
        ]
        out_wm = browser._fetch_watermarked(ctx, [
            browser.Job("wm:1", "watermarked", "https://elearn.isb.edu/1"),
            browser.Job("wm:2", "watermarked", "https://elearn.isb.edu/2"),
        ])
        self.assertEqual(out_wm.needs_login, {"wm:1", "wm:2"})
        self.assertEqual(out_wm.results, {})

        ctx.request.get.side_effect = [
            mock.Mock(url="https://x.sharepoint.com/a", status=404, headers={"content-type": "text/plain"}, body=lambda: b"missing"),
            mock.Mock(url="https://x.sharepoint.com/b", status=200, headers={"content-type": "Text/HTML"}, body=lambda: b"<html>"),
        ]
        sp_err = browser._fetch_sharepoint(ctx, browser.Job("l:1", "sharepoint", "https://x.sharepoint.com/:b:/r/sites/s/a.pdf?id=/sites/s/a.pdf"))
        self.assertEqual(sp_err.errors, {"l:1": "HTTP 404"})
        self.assertEqual(sp_err.results, {})
        sp_html = browser._fetch_sharepoint(ctx, browser.Job("l:2", "sharepoint", "https://x.sharepoint.com/:b:/r/sites/s/b.pdf?id=/sites/s/b.pdf"))
        self.assertEqual(sp_html.needs_login, {"l:2"})

    def test_download_direct_handles_mixed_case_html_content_type(self):
        html_resp = mock.Mock(content=b"<html>login</html>", headers={"content-type": "Text/HTML; charset=utf-8"})
        with (
            mock.patch.object(links.requests, "get", return_value=html_resp),
            self.assertRaises(ValueError),
        ):
            links.download_direct("https://example.com/file.pdf")


class UpdaterBugfixTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "VERSION").write_text("1.0.0", encoding="utf-8")
        (self.root / "data").mkdir()
        for p in (mock.patch.object(updater, "ROOT", self.root), mock.patch.object(state, "DATA_DIR", self.root / "data")):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_corrupt_zip_raises_update_error_and_auto_update_handles_it(self):
        fake = FakeGitHub("2.0.0", b"<html>not a zip</html>")
        self.addCleanup(fake.close)
        with mock.patch.object(updater, "API", fake.url):
            with self.assertRaises(updater.UpdateError):
                updater.install()
            self.assertIsNone(updater.install_if_automatic())

    def test_smoke_test_timeout_raises_update_error(self):
        fake = FakeGitHub("2.0.0", make_zip("2.0.0"))
        self.addCleanup(fake.close)
        with (
            mock.patch.object(updater, "API", fake.url),
            mock.patch.object(updater.subprocess, "run", side_effect=subprocess.TimeoutExpired(["py"], 120)),
            self.assertRaises(updater.UpdateError),
        ):
            updater.install()


if __name__ == "__main__":
    unittest.main()
