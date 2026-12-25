import plistlib
import time
from datetime import datetime, timedelta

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


def due_minutes(configuration: settings.Settings, start: datetime, minutes: int) -> list[datetime]:
    checks = [start + timedelta(minutes=offset) for offset in range(minutes)]
    return [check for check in checks if schedule.is_due(configuration, check)]


def test_overnight_window_keeps_its_minute_across_midnight():
    configuration = settings.Settings(
        schedule=settings.Schedule(mode="window", time="23:00", window_end="02:00", window_seed="example")
    )
    for day in range(20):
        opening = at("23:00") + timedelta(days=day)
        due = due_minutes(configuration, opening - timedelta(hours=1), 5 * 60)
        # one uninterrupted stretch from the chosen minute to the end of the window
        assert opening <= due[0]
        assert due[-1] == opening + timedelta(hours=3) - timedelta(minutes=1)
        assert len(due) == (due[-1] - due[0]) // timedelta(minutes=1) + 1


def test_editing_the_window_after_the_attempt_waits_for_the_next_day():
    configuration = settings.Settings(
        schedule=settings.Schedule(mode="window", time="14:00", window_end="16:00"),
        last_window_date="2026-12-06",  # attempted this morning, in the window before the edit
        last_sync="2026-12-06T08:30:00",
    )
    assert not schedule.is_due(configuration, at("15:59"))
    assert schedule.is_due(configuration, at("15:59") + timedelta(days=1))


def test_last_sync_from_a_wrong_clock_does_not_block_the_window():
    configuration = settings.Settings(schedule=settings.Schedule(mode="window"), last_sync="2030-01-01T00:00:00")
    assert schedule.is_due(configuration, at("09:59"))


@pytest.fixture
def berlin(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("the time zone cannot be changed on this platform")
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_minute_skipped_by_summer_time_is_never_chosen(berlin):
    # On 2027-03-28 the clock goes from 01:59 to 03:00, so this window closes after 01:59.
    for seed in range(50):
        configuration = settings.Settings(
            schedule=settings.Schedule(mode="window", time="01:30", window_end="03:00", window_seed=str(seed))
        )
        assert schedule.is_due(configuration, datetime(2027, 3, 28, 1, 59))
    # A window that does not exist at all that night is skipped without an error.
    configuration.schedule.time = "02:00"
    assert not schedule.is_due(configuration, datetime(2027, 3, 28, 2, 30))


def test_repeated_hour_in_autumn_does_not_repeat_the_sync(berlin):
    configuration = settings.Settings(
        schedule=settings.Schedule(mode="window", time="02:00", window_end="03:00"),
        last_window_date="2027-10-31",
    )
    assert not schedule.is_due(configuration, datetime(2027, 10, 31, 2, 59, fold=1))


def test_windows_checks_every_minute_only_for_a_window(monkeypatch):
    configuration = settings.Settings(schedule=settings.Schedule(mode="window"))
    calls = []
    monkeypatch.setattr(system.sys, "platform", "win32")
    monkeypatch.setattr(system.subprocess, "run", lambda command, **kwargs: calls.append(command))
    monkeypatch.setattr(settings, "load", lambda: configuration)
    system.install_scheduler()
    configuration.schedule.mode = "daily"
    system.install_scheduler()
    assert [command[command.index("/MO") + 1] for command in calls] == ["1", "15"]


def test_scheduled_check_is_silent_when_not_due_or_already_running(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "log_dir", lambda: tmp_path)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("must not start a sync"))
    assert runner.run_sync(scheduled=True).ok  # automatic sync is off

    settings.save(settings.Settings(schedule=settings.Schedule(mode="interval")))  # due
    lock = runner.FileLock(paths.lock_file())
    assert lock.acquire()
    try:
        assert runner.run_sync(scheduled=True).ok
        assert runner.run_sync().error
    finally:
        lock.release()
    assert not list(tmp_path.glob("*.log"))


def test_schedule_cannot_be_changed_during_a_background_sync(tmp_path, monkeypatch):
    # Reinstalling the LaunchAgent would kill the running sync after its window was used up.
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    monkeypatch.setattr("studon_sync.system.install_scheduler", lambda: None)
    api = Api()
    lock = runner.FileLock(paths.lock_file())
    assert lock.acquire()
    try:
        assert not api.set_schedule("window", "08:00", 6, "10:00")["ok"]
        assert settings.load().schedule.mode == "off"
        api._job = "sync"  # the app's own sync does not depend on the LaunchAgent
        assert api.set_schedule("window", "08:00", 6, "10:00")["ok"]
    finally:
        lock.release()
