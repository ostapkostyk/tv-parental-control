from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest

from tv_parental_control.schedule import ScheduleParseError, TimeWindow, parse_window

TZ = ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("15:00-20:00", time(15), time(20)),
        ("15-20", time(15), time(20)),
        ("15:00 - 20:00", time(15), time(20)),
        ("15:00–20:00", time(15), time(20)),  # en dash
        ("15:00 — 20:00", time(15), time(20)),  # em dash
        ("15.00-20.30", time(15), time(20, 30)),
        ("9:00-20:00", time(9), time(20)),
        ("9-20", time(9), time(20)),
        ("16:00-21:30;", time(16), time(21, 30)),
        ("16:00-21:30.", time(16), time(21, 30)),
        ("  16-21  ", time(16), time(21)),
        ("20:00-01:00", time(20), time(1)),
        ("15-24", time(15), time(0)),
        ("15:00-24:00", time(15), time(0)),
    ],
)
def test_parse_valid(text: str, start: time, end: time) -> None:
    assert parse_window(text) == TimeWindow(start, end)


@pytest.mark.parametrize(
    ("text", "code", "detail"),
    [
        ("sixteen", "unrecognized", ""),
        ("", "unrecognized", ""),
        ("15:00", "unrecognized", ""),
        ("15-20-21", "unrecognized", ""),
        ("15:0-20", "unrecognized", ""),
        ("25:00-20:00", "invalid_time", "25:00"),
        ("15:70-20:00", "invalid_time", "15:70"),
        ("24:00-20:00", "invalid_time", "24:00"),
        ("15:00-15:00", "same", ""),
        ("15-15", "same", ""),
    ],
)
def test_parse_invalid(text: str, code: str, detail: str) -> None:
    with pytest.raises(ScheduleParseError) as info:
        parse_window(text)
    assert info.value.code == code
    assert info.value.detail == detail


def test_contains_regular() -> None:
    window = TimeWindow(time(15), time(20))
    assert not window.contains(time(14, 59))
    assert window.contains(time(15))
    assert window.contains(time(19, 59))
    assert not window.contains(time(20))


def test_contains_over_midnight() -> None:
    window = TimeWindow(time(20), time(1))
    assert window.crosses_midnight
    assert window.contains(time(23))
    assert window.contains(time(0, 30))
    assert not window.contains(time(1))
    assert not window.contains(time(12))


def test_next_boundary_regular() -> None:
    window = TimeWindow(time(15), time(20))
    now = datetime(2026, 12, 3, 10, 0, tzinfo=TZ)
    assert window.next_boundary(now) == (datetime(2026, 12, 3, 15, 0, tzinfo=TZ), True)
    now = datetime(2026, 12, 3, 16, 0, tzinfo=TZ)
    assert window.next_boundary(now) == (datetime(2026, 12, 3, 20, 0, tzinfo=TZ), False)
    now = datetime(2026, 12, 3, 21, 0, tzinfo=TZ)
    assert window.next_boundary(now) == (datetime(2026, 12, 4, 15, 0, tzinfo=TZ), True)


def test_next_boundary_over_midnight() -> None:
    window = TimeWindow(time(20), time(1))
    now = datetime(2026, 12, 3, 23, 0, tzinfo=TZ)
    assert window.next_boundary(now) == (datetime(2026, 12, 4, 1, 0, tzinfo=TZ), False)


def test_format_and_dict_roundtrip() -> None:
    window = TimeWindow(time(9, 5), time(20))
    assert window.format() == "09:05–20:00"
    assert TimeWindow.from_dict(window.to_dict()) == window
