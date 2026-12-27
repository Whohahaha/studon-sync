"""What the last syncs brought in, across all courses: the "New files" list and the notification text."""

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from ..i18n import t
from .filestate import CourseState
from .settings import Course

if TYPE_CHECKING:
    from .runner import SyncResult

DAYS = 14
KINDS = {"new", "updated", "version"}  # version: saved next to the copy the user edited

NOTIFY_COURSES, NOTIFY_FILES, NOTIFY_CHARS = 3, 2, 40


def _valid_date(value: Any) -> bool:
    """True for the local dates state.json holds; anything else is a damaged record."""
    try:
        return datetime.fromisoformat(value).tzinfo is None
    except (TypeError, ValueError):
        return False


def _within_root(root: Path, rel: str) -> bool:
    """True if `rel` stays inside the course folder, also after following links."""
    base = root.resolve()
    try:
        return (base / rel).resolve().is_relative_to(base)
    except (OSError, RuntimeError, ValueError):
        return False


def _arrival(path: str, entry: Any, state: CourseState) -> Optional[tuple[str, str, str]]:
    """(when, kind, file to open) of the last download for `path`, or None."""
    if not isinstance(entry, dict):
        return None
    if "arrived" in entry:
        arrived = entry["arrived"]  # None: the file was already there, nothing was downloaded
        if not isinstance(arrived, dict) or not _valid_date(arrived.get("at")):
            return None
        kind, file = arrived.get("kind"), arrived.get("file", path)
        if not isinstance(kind, str) or kind not in KINDS or not isinstance(file, str):
            return None
        return arrived["at"], kind, file
    # Downloaded before arrivals were recorded: the day it appeared on StudOn is close enough.
    remote = state.remote.get(path)
    if entry.get("adopted") or not isinstance(remote, dict):  # adopted: the user's own copy
        return None
    first_seen, since = remote.get("first_seen"), state.data.get("catalog_since")
    if _valid_date(first_seen) and _valid_date(since) and first_seen > since:
        return first_seen, "new", path
    return None


def _natural(path: str) -> list[tuple[int, int, str]]:
    """Sort key that puts "Sheet 2" before "Sheet 10"."""
    return [(0, int(s), "") if s.isdecimal() else (1, 0, s.casefold()) for s in re.split(r"(\d+)", path) if s]


def recent_files(courses: list[Course], now: Optional[datetime] = None) -> list[dict]:
    """Downloads of the last DAYS days that are still in the course folders, newest sync first.

    One group per course and sync: {"ref_id", "title", "at", "files": [{"path", "kind"}]}."""
    oldest = (now or datetime.now()) - timedelta(days=DAYS)
    groups: dict[tuple[str, str], dict] = {}
    for c in courses:
        root = Path(c.target_dir).expanduser()
        state = CourseState(root)
        for path, entry in sorted(state.files.items(), key=lambda item: _natural(item[0])):
            arrival = _arrival(path, entry, state)
            if arrival is None or datetime.fromisoformat(arrival[0]) < oldest:
                continue
            at, kind, file = arrival
            if not _within_root(root, file) or not (root / file).is_file():
                continue  # moved or deleted by the user since
            group = groups.setdefault((at, c.ref_id), {"ref_id": c.ref_id, "title": c.title, "at": at, "files": []})
            group["files"].append({"path": file, "kind": kind})
    return sorted(groups.values(), key=lambda g: g["at"], reverse=True)


def _short(text: str) -> str:
    return text if len(text) <= NOTIFY_CHARS else text[: NOTIFY_CHARS - 1].rstrip() + "…"


def notification_text(result: "SyncResult") -> str:
    """Counts first, then the file names per course: "Deep Learning: Sheet05.pdf, Slides06.pdf +2"."""
    text = t("notify.new", added=result.added, changed=result.changed)
    if result.kept_edited:
        text += " · " + t("notify.kept_edited", n=result.kept_edited)
    lines = []
    for cr in result.courses:
        s = cr.summary
        names = [Path(p).name for p in [*s.added, *(alt for _, alt in s.kept_edited), *s.updated]]
        if names:
            more = f" +{len(names) - NOTIFY_FILES}" if len(names) > NOTIFY_FILES else ""
            lines.append(f"{_short(cr.course.title)}: {', '.join(map(_short, names[:NOTIFY_FILES]))}{more}")
    if len(lines) > NOTIFY_COURSES:
        lines[NOTIFY_COURSES:] = ["…"]
    return "\n".join([text, *lines])
