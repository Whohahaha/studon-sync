"""Check whether an automatic sync is due when the OS starts the scheduled command."""

import random
from datetime import datetime, timedelta
from typing import Optional

from .settings import Settings

POLL_MINUTES = 15
ONE_MINUTE = timedelta(minutes=1)


def window_bounds(now: datetime, start_time: str, end_time: str) -> tuple[datetime, datetime]:
    start = datetime.combine(now.date(), datetime.strptime(start_time, "%H:%M").time())
    end = datetime.combine(now.date(), datetime.strptime(end_time, "%H:%M").time())
    if start == end:
        raise ValueError("Window start and end must differ")
    if end < start:
        if now < end:
            start -= timedelta(days=1)
        else:
            end += timedelta(days=1)
    return start, end


def is_due(settings: Settings, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now()
    sched = settings.schedule
    last = datetime.fromisoformat(settings.last_sync) if settings.last_sync else None

    if sched.mode == "interval":
        return last is None or now - last >= timedelta(hours=max(1, sched.hours))

    if sched.mode == "daily":
        hour, minute = (int(x) for x in sched.time.split(":"))
        today_slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        # Catches up if the computer was asleep/off at the scheduled time.
        return now >= today_slot and (last is None or last < today_slot)

    if sched.mode == "window":
        start, end = window_bounds(now, sched.time, sched.window_end)
        window_date = start.date().isoformat()
        if not start <= now < end or settings.last_window_date == window_date or (last and last >= start):
            return False
        # Pick the same minute across scheduler invocations, including after a restart.
        offset = random.Random(f"{sched.window_seed}:{window_date}").randrange((end - start) // ONE_MINUTE)
        return now >= start + offset * ONE_MINUTE

    return False
