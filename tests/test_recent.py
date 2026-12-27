import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from studon_sync import __main__, i18n
from studon_sync.core.filestate import DOWNLOADING, CourseState, plan
from studon_sync.core.recent import notification_text, recent_files
from studon_sync.core.runner import CourseResult, SyncResult
from studon_sync.core.settings import Course, Settings
from studon_sync.ui import api as api_mod

V1, V2 = "2026-10-01T10:00:00", "2026-12-01T10:00:00"


def sync(root: Path, remote: dict[str, str]):
    state = CourseState(root)
    state.start_journal()
    for rel, mtime in remote.items():
        action, target = plan(state, rel, mtime, {}, "auto")
        if action in DOWNLOADING:
            (root / target).parent.mkdir(parents=True, exist_ok=True)
            (root / target).write_text(rel + mtime)
            stamp = datetime.fromisoformat(mtime).timestamp()
            os.utime(root / target, (stamp, stamp))
    return CourseState(root).apply_journal(crawl_ok=True, started=datetime.now())


def listed(course: Course, **kwargs) -> dict[str, str]:
    return {f["path"]: f["kind"] for g in recent_files([course], **kwargs) for f in g["files"]}


def test_lists_new_updated_and_kept_versions_in_natural_order(tmp_path):
    course = Course(ref_id="1", title="DL", target_dir=str(tmp_path))
    sync(tmp_path, {"s/Sheet 10.pdf": V1, "s/Sheet 2.pdf": V1, "s/Sheet 1.pdf": V1})
    assert list(listed(course)) == ["s/Sheet 1.pdf", "s/Sheet 2.pdf", "s/Sheet 10.pdf"]

    (tmp_path / "s/Sheet 2.pdf").write_text("my notes")
    sync(tmp_path, {"s/Sheet 10.pdf": V2, "s/Sheet 2.pdf": V2, "s/Sheet 1.pdf": V1})
    assert listed(course) == {
        "s/Sheet 1.pdf": "new",
        "s/Sheet 2 (StudOn 2026-12-01).pdf": "version",  # the file with the news, not the user's copy
        "s/Sheet 10.pdf": "updated",
    }


def test_leaves_out_old_and_deleted_files_and_survives_damaged_records(tmp_path):
    root = tmp_path / "course"
    course = Course(ref_id="1", title="DL", target_dir=str(root))
    sync(root, {f"{n}.pdf": V1 for n in "abcdefg"})
    assert listed(course, now=datetime.now() + timedelta(days=15)) == {}
    (root / "a.pdf").unlink()
    outside = tmp_path / "outside.pdf"
    outside.write_text("not a course file")
    file = root / ".studon-sync/state.json"
    data = json.loads(file.read_text())
    data["files"]["b.pdf"]["arrived"] = {"at": 5, "kind": ["x"]}
    data["files"]["c.pdf"]["arrived"]["file"] = "../outside.pdf"
    data["files"]["d.pdf"]["arrived"]["file"] = str(outside)
    del data["files"]["e.pdf"]["arrived"]
    data["remote"]["e.pdf"]["first_seen"] = 5
    data["files"]["f.pdf"] = None
    del data["files"]["g.pdf"]["arrived"]
    data["remote"]["g.pdf"] = None
    file.write_text(json.dumps(data))
    assert listed(course) == {}


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_leaves_out_links_that_lead_out_of_the_course_folder(tmp_path):
    root = tmp_path / "course"
    sync(root, {"a.pdf": V1})
    (tmp_path / "outside.pdf").write_text("not a course file")
    (root / "a.pdf").unlink()
    (root / "a.pdf").symlink_to(tmp_path / "outside.pdf")
    assert listed(Course(ref_id="1", title="DL", target_dir=str(root))) == {}


def test_api_lists_all_courses_and_opens_the_listed_file(tmp_path, monkeypatch):
    courses = [Course(ref_id=n, title=f"C{n}", target_dir=str(tmp_path / n)) for n in "12"]
    for c in courses:
        sync(Path(c.target_dir), {"s/a.pdf": V1})
    monkeypatch.setattr(api_mod.settings_mod, "load", lambda: Settings(courses=courses))
    opened = []
    monkeypatch.setattr(api_mod.system, "open_path", opened.append)
    api = api_mod.Api()
    groups = api.recent()
    assert sorted(g["title"] for g in groups) == ["C1", "C2"]
    for g in groups:
        api.open_file(g["ref_id"], g["files"][0]["path"])
    assert sorted(opened) == [tmp_path / "1/s/a.pdf", tmp_path / "2/s/a.pdf"]


def test_state_from_older_versions_uses_the_date_first_seen(tmp_path):
    course = Course(ref_id="1", title="DL", target_dir=str(tmp_path))
    (tmp_path / "mine.pdf").write_text("was already here")
    sync(tmp_path, {"mine.pdf": V1, "old.pdf": V1, "later.pdf": V1})
    file = tmp_path / ".studon-sync/state.json"
    data = json.loads(file.read_text())
    for path in ("mine.pdf", "old.pdf", "later.pdf"):
        del data["files"][path]["arrived"]
    data["catalog_since"] = (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds")
    data["remote"]["old.pdf"]["first_seen"] = data["catalog_since"]
    file.write_text(json.dumps(data))
    assert listed(course) == {"later.pdf": "new"}


def test_notification_names_files_per_course(tmp_path):
    i18n.set_language("en")
    summary = sync(tmp_path, {f"x/{n}.pdf": V1 for n in "abcd"})
    results = [CourseResult(Course(ref_id=str(i), title=f"C{i}", target_dir=""), summary) for i in range(4)]
    text = notification_text(SyncResult(True, tmp_path, results))
    assert text.split("\n") == ["16 new, 0 updated files"] + [f"C{i}: a.pdf, b.pdf +2" for i in range(3)] + ["…"]


def test_scheduled_sync_names_files_only_when_it_succeeds(tmp_path, monkeypatch):
    i18n.set_language("en")
    summary = sync(tmp_path, {"x/a.pdf": V1})
    result = SyncResult(True, tmp_path / "log", [CourseResult(Course(ref_id="1", title="DL", target_dir=""), summary)])
    sent = []
    monkeypatch.setattr("studon_sync.system.notify", lambda title, text, open_on_click=None: sent.append(text))
    monkeypatch.setattr("studon_sync.core.runner.run_sync", lambda **kwargs: result)
    __main__.cmd_scheduled(None)
    result.ok = False
    __main__.cmd_scheduled(None)
    assert sent == ["1 new, 0 updated files\nDL: a.pdf", i18n.t("notify.failed")]
