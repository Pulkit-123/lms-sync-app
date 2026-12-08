"""The real app server with Moodle faked and the home folder moved somewhere
disposable, so the page can be driven end to end (see test_ui.py).

    python tests/fake_app.py PORT HOME_DIR
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

port, home = int(sys.argv[1]), Path(sys.argv[2]).resolve()
os.environ["LMS_SYNC_DATA"] = str(home / "data")
(home / "app.pid").write_text(str(os.getpid()), encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import desktop  # noqa: E402
import moodle_client  # noqa: E402
import server  # noqa: E402

COURSES = [
    {"id": 101, "shortname": "MCAP_PGP_2026_T8", "fullname": "Managing Capital (MCAP)", "startdate": 1790000000, "enddate": 0},
    {"id": 102, "shortname": "PRMS_PGP_2026_T8", "fullname": "Pricing: Models &amp; Strategy", "startdate": 1790000000, "enddate": 0},
    {"id": 103, "shortname": "DMGP_PGP_2026_T8", "fullname": "Digital Marketing / Growth", "startdate": 1790000000, "enddate": 0},
]
FILE = {"type": "file", "filename": "Slides: week 1?.pdf", "fileurl": "https://x/pluginfile.php/1/Slides.pdf",
        "filesize": 9, "timemodified": 1790000000}


def fake_call(wsfunction: str, **params):
    if wsfunction == "core_webservice_get_site_info":
        return {"userid": 7, "fullname": "Test Student"}
    if wsfunction == "core_enrol_get_users_courses":
        return COURSES
    if wsfunction == "core_course_get_contents":
        return [{"id": 1, "section": 0, "name": "General", "modules": [
            {"id": 11, "modname": "resource", "name": "Week 1", "contents": [FILE]},
            {"id": 12, "modname": "url", "name": "An article", "contents": [{"type": "url", "fileurl": "https://example.com/a"}]},
        ]}]
    if wsfunction == "mod_assign_get_assignments":
        return {"courses": [], "warnings": []}
    return {}


moodle_client._call = fake_call
moodle_client.download_via_wstoken = lambda url: b"%PDF-1.4\n"
server.HOME = home
server.COURSES_ROOT = home / "ISB Courses"


def fake_pick_folder(start=None):  # the real dialog needs a person
    if (home / "dialog-broken").exists():
        raise OSError("Windows couldn't open the folder window: blocked")
    return str(home / "Picked folder")


desktop.pick_folder = fake_pick_folder
desktop.notify = lambda title, message: None
server.run(port, open_browser=False)
