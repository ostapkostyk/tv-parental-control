"""Daily allowed time window: parsing user input and time arithmetic."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

# Characters people (and phone keyboards) use instead of a plain hyphen.
_DASHES = "‐‑‒–—―−"
_TIME_RE = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?$")


class ScheduleParseError(ValueError):
    """Raised when user input is not a valid time window.

    ``code`` is one of ``unrecognized``, ``invalid_time`` or ``same``; ``detail`` holds the
    offending time token for ``invalid_time``.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class TimeWindow:
    """Allowed window ``[start, end)`` in local time. ``end <= start`` means it crosses midnight."""

    start: time
    end: time

    @property
    def crosses_midnight(self) -> bool:
        return self.end <= self.start

    def contains(self, moment: time) -> bool:
        moment = moment.replace(second=0, microsecond=0, tzinfo=None)
        if self.crosses_midnight:
            return moment >= self.start or moment < self.end
        return self.start <= moment < self.end

    def next_boundary(self, now: datetime) -> tuple[datetime, bool]:
        """Return the next moment after ``now`` when the window opens or closes.

        The boolean is ``True`` if the TV becomes allowed at that moment (window opens).
        ``now`` must be timezone-aware; the result uses the same timezone.
        """
        tz = now.tzinfo
        assert tz is not None, "now must be timezone-aware"
        candidates: list[tuple[datetime, bool]] = []
        for offset in range(3):
            day = now.date() + timedelta(days=offset)
            candidates.append((_at(day, self.start, tz), True))
            candidates.append((_at(day, self.end, tz), False))
        future = [c for c in candidates if c[0] > now]
        return min(future, key=lambda c: c[0])

    def format(self) -> str:
        return f"{format_time(self.start)}–{format_time(self.end)}"

    def to_dict(self) -> dict[str, str]:
        return {"start": format_time(self.start), "end": format_time(self.end)}

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> TimeWindow:
        return cls(time.fromisoformat(data["start"]), time.fromisoformat(data["end"]))


def _at(day: date, moment: time, tz: tzinfo) -> datetime:
    return datetime.combine(day, moment, tzinfo=tz)


def format_time(moment: time | datetime) -> str:
    return f"{moment.hour:02d}:{moment.minute:02d}"


def _parse_time(token: str, *, is_end: bool) -> time:
    match = _TIME_RE.match(token)
    if not match:
        raise ScheduleParseError("unrecognized")
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if is_end and hour == 24 and minute == 0:
        return time(0, 0)  # "24:00" as end of day
    if hour > 23 or minute > 59:
        raise ScheduleParseError("invalid_time", token)
    return time(hour, minute)


def parse_window(text: str) -> TimeWindow:
    """Parse user input such as ``15:00-20:00``, ``15-20`` or ``9.30 - 20.00;`` (any dash)."""
    value = text.strip()
    for dash in _DASHES:
        value = value.replace(dash, "-")
    value = value.rstrip(" ;.,!").replace(" ", "")
    parts = value.split("-")
    if len(parts) != 2 or not all(parts):
        raise ScheduleParseError("unrecognized")
    start = _parse_time(parts[0], is_end=False)
    end = _parse_time(parts[1], is_end=True)
    if start == end:
        raise ScheduleParseError("same")
    return TimeWindow(start, end)
