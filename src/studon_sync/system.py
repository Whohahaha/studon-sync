"""OS integration: background scheduler and notifications."""

import plistlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

LABEL = "de.fau.studon-sync"
TASK_NAME = "StudOnSync"


def _command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "studon_sync", *args]


def _plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def scheduler_installed() -> bool:
    if sys.platform == "darwin":
        return _plist().exists()
    if sys.platform == "win32":
        return subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True).returncode == 0
    return False


def install_scheduler() -> None:
    """Schedule minute checks for a random window and 15-minute checks for fixed schedules."""
    from .core import schedule, settings

    plan = settings.load().schedule

    if sys.platform == "darwin":
        from .core import paths

        log = str(paths.log_dir() / "scheduler.log")
        plist = {
            "Label": LABEL,
            "ProgramArguments": _command("scheduled"),
            "RunAtLoad": True,
            "ProcessType": "Background",
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }
        if plan.mode == "window":
            start, end = schedule.window_bounds(datetime.now(), plan.time, plan.window_end)
            minutes = (start + offset * schedule.ONE_MINUTE for offset in range((end - start) // schedule.ONE_MINUTE))
            plist["StartCalendarInterval"] = [{"Hour": minute.hour, "Minute": minute.minute} for minute in minutes]
        else:
            plist["StartInterval"] = schedule.POLL_MINUTES * 60
        uninstall_scheduler()
        _plist().parent.mkdir(parents=True, exist_ok=True)
        _plist().write_bytes(plistlib.dumps(plist))
        subprocess.run(["launchctl", "bootstrap", f"gui/{_uid()}", str(_plist())], check=True, capture_output=True)
    elif sys.platform == "win32":
        minutes = 1 if plan.mode == "window" else schedule.POLL_MINUTES
        cmd = " ".join(f'"{a}"' for a in _command("scheduled"))
        subprocess.run(
            ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", str(minutes), "/TN", TASK_NAME, "/TR", cmd],
            check=True,
            capture_output=True,
        )
    else:
        raise NotImplementedError("automatic sync is not supported on this platform yet; use cron with `studon-sync scheduled`")


def uninstall_scheduler() -> None:
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "bootout", f"gui/{_uid()}/{LABEL}"], check=False, capture_output=True)
        _plist().unlink(missing_ok=True)
    elif sys.platform == "win32":
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], check=False, capture_output=True)


def _uid() -> int:
    import os

    return os.getuid()


def notify(title: str, text: str, open_on_click: Optional[Path] = None) -> None:
    """Shows a notification. On macOS, clicking it opens `open_on_click` (e.g. the log file)."""
    if sys.platform == "darwin":
        if _notify_native(title, text, open_on_click):
            return
        if open_on_click is not None:
            # AppleScript notifications belong to Script Editor (a click opens Script Editor), so
            # when the click has to do something, show a small alert with a button instead.
            # Started in the background: the scheduled job must not wait for the user.
            from .i18n import t

            open_btn, close_btn = _applescript_str(t("notify.open_log")), _applescript_str(t("notify.close"))
            script = (
                f"set r to display alert {_applescript_str(title)} message {_applescript_str(text)} "
                f"buttons {{{close_btn}, {open_btn}}} default button {open_btn} giving up after 21600\n"
                f"if button returned of r is {open_btn} then do shell script \"open \" & quoted form of "
                f"{_applescript_str(str(open_on_click))}"
            )
            subprocess.Popen(
                ["osascript", "-e", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        script = f"display notification {_applescript_str(text)} with title {_applescript_str(title)}"
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


last_notify_error: Optional[str] = None  # for `_test-notify`


def _native_notifications() -> bool:
    # UNUserNotificationCenter needs a bundle identifier, i.e. the packaged StudOn Sync.app.
    return sys.platform == "darwin" and getattr(sys, "frozen", False)


def _notify_native(title: str, text: str, open_on_click: Optional[Path]) -> bool:
    """Posts the notification as StudOn Sync itself (UserNotifications), so a click reaches this
    app (see install_notification_handler) instead of Script Editor. False if not possible."""
    if not _native_notifications():
        return False
    try:
        import threading
        import uuid

        import UserNotifications as UN

        center = UN.UNUserNotificationCenter.currentNotificationCenter()
        authorized, added = threading.Event(), threading.Event()
        state = {"granted": False, "error": True}

        def on_auth(granted, error):  # type: ignore[no-untyped-def]
            global last_notify_error
            last_notify_error = str(error) if error is not None else None
            state["granted"] = bool(granted)
            authorized.set()

        center.requestAuthorizationWithOptions_completionHandler_(
            UN.UNAuthorizationOptionAlert | UN.UNAuthorizationOptionSound, on_auth
        )
        if not authorized.wait(15) or not state["granted"]:
            return False

        content = UN.UNMutableNotificationContent.alloc().init()
        content.setTitle_(title)
        content.setBody_(text)
        if open_on_click is not None:
            content.setUserInfo_({"open": str(open_on_click)})
        request = UN.UNNotificationRequest.requestWithIdentifier_content_trigger_(str(uuid.uuid4()), content, None)

        def on_added(error):  # type: ignore[no-untyped-def]
            global last_notify_error
            last_notify_error = str(error) if error is not None else None
            state["error"] = error is not None
            added.set()

        center.addNotificationRequest_withCompletionHandler_(request, on_added)
        return added.wait(15) and not state["error"]
    except Exception as e:
        global last_notify_error
        last_notify_error = f"{type(e).__name__}: {e}"
        return False


_handler = None  # the delegate must stay alive while the app runs


def install_notification_handler() -> None:
    """Call before the UI's event loop starts: a click on our notification launches (or activates)
    the app, and this opens the file it carries (the log of a failed sync)."""
    global _handler
    if _handler is not None or not _native_notifications():
        return
    try:
        import UserNotifications as UN
        from Foundation import NSObject

        class NotificationHandler(NSObject):  # type: ignore[misc]
            def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(  # type: ignore[no-untyped-def]
                self, center, response, completion
            ):
                try:
                    info = response.notification().request().content().userInfo()
                    target = info.get("open") if info is not None else None
                    if target:
                        open_path(Path(str(target)))
                finally:
                    completion()

            def userNotificationCenter_willPresentNotification_withCompletionHandler_(  # type: ignore[no-untyped-def]
                self, center, notification, completion
            ):
                # also show the banner while the app window is open
                completion(UN.UNNotificationPresentationOptionBanner | UN.UNNotificationPresentationOptionList)

        _handler = NotificationHandler.alloc().init()
        UN.UNUserNotificationCenter.currentNotificationCenter().setDelegate_(_handler)
    except Exception:
        _handler = None


def _applescript_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_path(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    elif sys.platform == "win32":
        import os

        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.run(["xdg-open", str(path)], check=False)
