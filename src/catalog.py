"""Turns a course's live Moodle structure into sections of downloadable items.

Every item has a stable `key` (what the state file remembers it by — never a
local path, since the user moves files around freely) and a `name` that is
both what the UI shows and the filename it will get locally.

Item kinds:
  file             a regular resource / folder / book-chapter / page file, or a
                   file attached to an assignment's own instructions
  watermarked      a filewithwatermark module — no API, needs a browser session
  link             a Moodle "URL" resource (article, course pack, website):
                   `fileurl` is where it points. What gets saved depends on
                   links.classify — the file itself, or a PDF snapshot of the page.
                   Also every web link written into the course page's text (text
                   blocks, activity descriptions, section summaries)
  submission-file  a file the student (or their group) turned in
  submission-text  an online-text submission, saved as .html

Files attached to announcements aren't part of the course page; they come from
the Announcements forum and are listed as one extra "Announcements" section.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlparse

import download
import moodle_client

SUBMISSIONS_SECTION_ID = "submissions"
# Kept by default: switched off only by listing this id in a selection's `excluded`.
ANNOUNCEMENTS_SECTION_ID = "announcements"


@dataclass
class Item:
    key: str
    name: str
    size: int
    timemodified: int
    kind: str
    module_id: int
    module_name: str
    modname: str
    fileurl: str = ""
    inline: str = ""
    note: str = ""  # the activity's description on Moodle (shown once, on its first item)
    folders: list[str] = field(default_factory=list)  # Moodle folder the file sits in, outermost first


@dataclass
class Section:
    id: str
    name: str
    items: list[Item] = field(default_factory=list)
    parent: str = ""  # id of the section this one is nested in (a Moodle "subsection")


def _local_names(module_name: str, filenames: list[str]) -> list[str]:
    """Local filenames for one module's files, in Moodle's order. A Moodle
    "Book" exports every chapter as its own file all literally named
    index.html — genuinely different content, not duplicates — so those take
    the module's name plus a number; any other repeated name just gets a
    number."""
    totals = Counter(filenames)
    seen: Counter = Counter()
    out = []
    for fn in filenames:
        seen[fn] += 1
        n, multi = seen[fn], totals[fn] > 1
        if fn.lower() in ("index.html", "index.htm"):
            base = module_name or "page"
            out.append(f"{base} ({n}).html" if multi else f"{base}.html")
        elif multi:
            stem, ext = os.path.splitext(fn)
            out.append(f"{stem} ({n}){ext}")
        else:
            out.append(fn)
    return [download.safe_filename(x) for x in out]


def _folder_names(mname: str, files: list[dict]) -> tuple[list[list[str]], list[str]]:
    """For a Moodle folder: where each file sits (the folder's own name, then
    any sub-folders) and its local name. Names only need numbering when they
    repeat inside the same sub-folder."""
    paths = [[part for part in (f.get("filepath") or "/").split("/") if part] for f in files]
    groups: dict[tuple, list[int]] = {}
    for i, path in enumerate(paths):
        groups.setdefault(tuple(path), []).append(i)
    names = [""] * len(files)
    for members in groups.values():
        for i, name in zip(members, _local_names(mname, [files[i]["filename"] for i in members])):
            names[i] = name
    return [[mname or "Folder", *map(download.clean_text, path)] for path in paths], names


def _section_name(sec: dict) -> str:
    name = download.clean_text(sec.get("name", ""))
    return name or ("General" if sec.get("section") == 0 else f"Section {sec.get('section')}")


def _module_items(mod: dict, assigns: dict[int, dict]) -> list[Item]:
    mid, modname = mod["id"], mod.get("modname", "")
    mname = download.clean_text(mod.get("name", ""))

    if modname == "filewithwatermark":
        return [Item(f"wm:{mid}", mname or f"Locked file {mid}", 0, 0, "watermarked", mid, mname, modname)]

    if modname == "url":
        target = next((c.get("fileurl") for c in mod.get("contents") or [] if c.get("type") == "url" and c.get("fileurl")), "")
        if not target:
            return []
        return [Item(f"link:{mid}", mname or target, 0, 0, "link", mid, mname, modname, fileurl=target)]

    if modname == "assign":
        # Everything attached to the instructions: attachments, files embedded in
        # the description, and activity-instruction attachments. Only
        # mod_assign_get_assignments exposes these.
        assignment = assigns.get(mid, {})
        files = list({
            a["fileurl"]: {"filename": a["filename"], "fileurl": a["fileurl"], "filesize": a.get("filesize", 0),
                           "timemodified": a.get("timemodified", 0)}
            for field_name in ("introattachments", "introfiles", "activityattachments")
            for a in (assignment.get(field_name) or [])
        }.values())
    else:
        files = [
            c for c in (mod.get("contents") or []) if c.get("type") == "file" and c.get("fileurl")
        ]

    # Keys keep the old course-wide numbering so nothing already downloaded is fetched again.
    keys = _local_names(mname, [f["filename"] for f in files])
    folders, names = _folder_names(mname, files) if modname == "folder" else ([[] for _ in files], keys)
    return [
        Item(
            key=f"mod:{mid}:{key}",
            name=name,
            size=f.get("filesize", 0),
            timemodified=f.get("timemodified", 0),
            kind="file",
            module_id=mid,
            module_name=mname,
            modname=modname,
            fileurl=f["fileurl"],
            folders=inside,
        )
        for f, key, name, inside in zip(files, keys, names, folders)
    ]


def _submission_of(assignment: dict) -> tuple[dict, dict | None]:
    try:
        return assignment, moodle_client.get_submission_files(assignment["id"])
    except Exception:  # noqa: BLE001 — one unreadable assignment shouldn't hide the rest
        return assignment, None


def _submission_items(assigns: dict[int, dict]) -> list[Item]:
    items = []
    moodle_client.get_userid()  # cached once up front, not raced by the workers below
    # One Moodle round-trip per assignment — sequentially that's what made
    # assignment-heavy courses take ~9s to open.
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_submission_of, assigns.values()))
    for a, sub in results:
        if sub is None:
            continue
        aname = download.clean_text(a["name"])
        for f in sub["files"]:
            items.append(
                Item(
                    key=f"sub:{a['id']}:{f['filename']}",
                    name=download.safe_filename(f"Submitted - {f['filename']}"),
                    size=f["filesize"],
                    timemodified=f["timemodified"],
                    kind="submission-file",
                    module_id=a["cmid"],
                    module_name=aname,
                    modname="assign",
                    fileurl=f["fileurl"],
                )
            )
        if sub["onlinetext"]:
            items.append(
                Item(
                    key=f"sub:{a['id']}:onlinetext",
                    name=download.safe_filename(f"Submitted - {aname}.html"),
                    size=len(sub["onlinetext"]),
                    timemodified=0,
                    kind="submission-text",
                    module_id=a["cmid"],
                    module_name=aname,
                    modname="assign",
                    inline=sub["onlinetext"],
                )
            )
    return items


def _note_of(mod: dict) -> str:
    return " ".join(download.clean_text(mod.get("description", "")).split())[:600]


_BARE_URL = re.compile(r"https?://[^\s<>\"']+")
_ANCHOR = re.compile(r"<a\b.*?</a>", re.IGNORECASE | re.DOTALL)


def _link_name(label: str, url: str, context: str) -> str:
    """What to call a link written in text: its wording, else (when the wording
    is just the address) the words in the address, else where it was found."""
    context = " ".join(re.sub(r"\S*https?\b.*", "", context, flags=re.DOTALL).split())[:60]  # text blocks are named from their own text
    if label and not _BARE_URL.search(label):
        return label[:120]
    parts = urlparse(url)
    slug = os.path.splitext(unquote(parts.path).rstrip("/").rsplit("/", 1)[-1])[0]
    words = re.sub(r"[-_ ]+\d{5,}$", "", slug).replace("-", " ").replace("_", " ").strip()
    if len(words.split()) >= 3 and slug == slug.lower():  # capitals mean an ID, not words
        return words[:1].upper() + words[1:120]
    return f"{context} ({(parts.hostname or 'link').removeprefix('www.')})"


def _unwrapped(url: str) -> str:
    """The real address behind an Outlook "safelinks" wrapper (pasted from email)."""
    parts = urlparse(url)
    if (parts.hostname or "").endswith(".safelinks.protection.outlook.com"):
        return (parse_qs(parts.query).get("url") or [url])[0]
    return url


def _text_links(markup: str, key: str, module_id: int, context: str, modname: str, seen: set[str]) -> list[Item]:
    """The web links written into a piece of course-page text, as link items.
    Links back into Moodle are navigation or embedded files, not reading."""
    import board  # here because board imports this module

    found = [(a["url"], a["label"]) for a in board.to_text(markup)[1]]
    # Bare addresses only outside hyperlinks: two adjacent ones would read as one.
    unlinked = board.to_text(_ANCHOR.sub(" ", markup or ""))[0]
    found += [(url.rstrip(".,;:!?)]}"), "") for url in _BARE_URL.findall(unlinked)]
    moodle = urlparse(moodle_client.MOODLE_URL).hostname
    items = []
    for raw, label in found:
        url = _unwrapped(raw)
        if url in seen or urlparse(url).hostname in (None, moodle):
            continue
        seen.add(url)
        name = _link_name(" ".join(label.split()), url, context)
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
        items.append(Item(f"link:{key}:{digest}", name, 0, 0, "link", module_id, context, modname, fileurl=url))
    return items


def sections_from(contents: list[dict], assigns: dict[int, dict]) -> list[Section]:
    """Moodle's course structure as downloadable sections (pure). A nested
    "subsection" comes from Moodle as just another section at the end of the
    course; here it is put back under its parent and linked to it, so ticking
    the parent covers it. A parent with nothing of its own is kept for that."""
    parent_of: dict[str, str] = {}
    for sec in contents:
        for mod in sec.get("modules", []):
            if mod.get("modname") == "subsection":
                try:
                    parent_of[str(json.loads(mod.get("customdata") or "{}")["sectionid"])] = str(sec["id"])
                except (ValueError, KeyError, TypeError):
                    pass

    built: dict[str, Section] = {}
    # Links already listed, so a "URL" resource isn't repeated by text that mentions it.
    seen = {
        item.fileurl
        for sec in contents
        for mod in sec.get("modules", [])
        if mod.get("modname") == "url" and mod.get("uservisible") is not False
        for item in _module_items(mod, assigns)
    }
    for sec in contents:
        if sec.get("uservisible") is False:
            items = []
        else:
            items = _text_links(sec.get("summary", ""), f"s{sec['id']}", 0, _section_name(sec), "section", seen)
        for mod in sec.get("modules", []):
            if mod.get("uservisible") is False:
                continue
            mid, mname = mod["id"], download.clean_text(mod.get("name", ""))
            found = _module_items(mod, assigns)
            found += _text_links(mod.get("description", ""), str(mid), mid, mname, mod.get("modname", ""), seen)
            if found:
                found[0].note = _note_of(mod)
            items.extend(found)
        sid = str(sec["id"])
        built[sid] = Section(id=sid, name=_section_name(sec), items=items, parent=parent_of.get(sid, ""))

    children: dict[str, list[Section]] = {}
    for section in built.values():
        if section.parent in built and section.items:
            children.setdefault(section.parent, []).append(section)

    ordered = []
    for section in built.values():
        if section.parent in built:
            continue  # placed right after its parent below
        kids = children.get(section.id, [])
        if section.items or kids:
            ordered.append(section)
            ordered.extend(kids)
    return ordered


def announcement_forums(contents: list[dict]) -> list[dict]:
    return [
        mod
        for section in contents
        for mod in section.get("modules", [])
        if mod.get("modname") == "forum" and "announcement" in mod.get("name", "").lower() and mod.get("uservisible") is not False
    ]


def announcement_items(forum: dict, discussion: dict) -> list[Item]:
    """The files of one announcement: attached to it, or embedded in its text (pure)."""
    files = list({
        f["fileurl"]: f
        for field_name in ("attachments", "messageinlinefiles")
        for f in discussion.get(field_name) or []
        if f.get("fileurl") and f.get("filename")
    }.values())
    subject = download.clean_text(discussion.get("name") or discussion.get("subject") or "Announcement")
    names = _local_names(subject, [f["filename"] for f in files])
    return [
        Item(
            key=f"ann:{discussion['discussion']}:{name}",
            name=name,
            size=f.get("filesize", 0),
            timemodified=f.get("timemodified", 0),
            kind="file",
            module_id=forum["id"],
            module_name=subject,
            modname="forum",
            fileurl=f["fileurl"],
            note=f"From the announcement “{subject}”",
        )
        for f, name in zip(files, names)
    ]


def _announcement_files(contents: list[dict]) -> list[Item]:
    items = []
    for forum in announcement_forums(contents):
        try:
            discussions = moodle_client.get_forum_discussions(forum["instance"])
        except (moodle_client.NoTokenError, moodle_client.InvalidTokenError):
            raise
        except Exception:  # noqa: BLE001 — an unreadable forum shouldn't hide the course's other files
            continue
        for discussion in discussions:
            items.extend(announcement_items(forum, discussion))
    return items


def fetch(course_id: int) -> list[Section]:
    contents = moodle_client.get_course_contents(course_id)
    assigns = {a["cmid"]: a for a in moodle_client.get_assignments(course_id)}
    sections = sections_from(contents, assigns)

    announced = _announcement_files(contents)
    if announced:
        sections.append(Section(id=ANNOUNCEMENTS_SECTION_ID, name="Announcements", items=announced))

    submissions = _submission_items(assigns)
    if submissions:
        sections.append(Section(id=SUBMISSIONS_SECTION_ID, name="My submissions", items=submissions))
    return sections
