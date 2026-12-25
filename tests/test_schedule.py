import plistlib
from datetime import datetime

import pytest

from studon_sync.core import paths, runner, schedule, settings
from studon_sync import system
from studon_sync.ui.api import Api


def at(clock: str) -> datetime:
    return datetime.fromisoformat(f"2026-12-06T{clock}")


def test_daily_window_has_one_stable_start_and_skips_after_end():
    configuration = settings.Settings(schedule=settings.Schedule(mode="window", window_seed="example"))
    first_check = [schedule.is_due(configuration, at(f"08:{minute:02}")) for minute in range(60)]
    second_check = [schedule.is_due(configuration, at(f"08:{minute:02}")) for minute in range(60)]
    assert first_check == second_check == sorted(first_check)
    assert not schedule.is_due(configuration, at("07:59"))
    assert schedule.is_due(configuration, at("09:59"))
    assert not schedule.is_due(configuration, at("10:00"))


def test_manual_sync_and_previous_night_count_for_the_entire_overnight_window():
    configuration = settings.Settings(schedule=settings.Schedule(mode="window", time="23:00", window_end="02:00"))
    assert schedule.is_due(configuration, at("01:59"))
    configuration.last_window_date = "2026-12-05"
    assert not schedule.is_due(configuration, at("01:59"))
    assert schedule.is_due(configuration, datetime.fromisoformat("2026-12-07T01:59"))
    configuration.last_window_date = None
    configuration.last_sync = "2026-12-05T23:01:00"
    assert not schedule.is_due(configuration, at("01:59"))


def test_schedule_api_accepts_old_settings_and_rejects_equal_times(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr("studon_sync.system.install_scheduler", lambda: None)
    paths.settings_file().write_text('{"schedule":{"mode":"daily","time":"08:00","hours":6}}')
    api = Api()
    assert not api.set_schedule("window", "08:00", 6, "08:00")["ok"]
    assert settings.load().schedule.mode == "daily"
    assert api.set_schedule("window", "08:00", 6, "10:00")["ok"]
    saved = settings.load().schedule
    assert (saved.mode, saved.time, saved.window_end) == ("window", "08:00", "10:00")
    assert saved.window_seed
    assert api.set_schedule("window", "08:00", 6)["ok"]
    assert settings.load().schedule.window_seed == saved.window_seed


def test_macos_schedules_every_minute_in_the_window(tmp_path, monkeypatch):
    plist = tmp_path / "sync.plist"
    configuration = settings.Settings(schedule=settings.Schedule(mode="window", time="08:15", window_end="08:35"))
    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(system, "_plist", lambda: plist)
    monkeypatch.setattr(system, "_uid", lambda: 501)
    monkeypatch.setattr(system.subprocess, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(paths, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(settings, "load", lambda: configuration)

    system.install_scheduler()
    triggers = plistlib.loads(plist.read_bytes())
    assert "StartInterval" not in triggers
    assert triggers["StartCalendarInterval"] == [{"Hour": 8, "Minute": minute} for minute in range(15, 35)]


def test_scheduled_window_is_consumed_even_if_the_sync_process_fails_to_start(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "log_dir", lambda: tmp_path)

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at("08:00:20")

    def failed_start(*args, **kwargs):
        raise OSError("sync process could not start")

    monkeypatch.setattr(runner, "datetime", FrozenClock)
    monkeypatch.setattr(runner.subprocess, "Popen", failed_start)
    settings.save(settings.Settings(
        schedule=settings.Schedule(mode="window", window_end="08:01"),
        courses=[settings.Course("123", "Exercise", str(tmp_path / "course"))],
    ))
    with pytest.raises(OSError, match="could not start"):
        runner.run_sync(scheduled=True)
    assert settings.load().last_window_date == "2026-12-06"
    assert settings.load().last_sync is None
    assert runner.run_sync(scheduled=True).ok
