from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest

from tv_parental_control.policy import (
    Mode,
    Policy,
    Reason,
    allow_always,
    allow_for,
    block_always,
    evaluate,
    follow_schedule,
    normalize,
    remove_window,
    set_window,
)
from tv_parental_control.schedule import TimeWindow

TZ = ZoneInfo("Europe/Berlin")
WINDOW = TimeWindow(time(15), time(20))


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 3, hour, minute, tzinfo=TZ)


def scheduled() -> Policy:
    policy = Policy()
    set_window(policy, 0, WINDOW)
    follow_schedule(policy)
    return policy


def test_initial_mode_is_allowed_always() -> None:
    decision = evaluate(Policy(), at(12))
    assert decision.allowed
    assert decision.reason is Reason.ALLOWED
    assert decision.until is None


def test_block_and_allow_always_ignore_schedule() -> None:
    policy = scheduled()
    block_always(policy)
    assert evaluate(policy, at(16)).reason is Reason.BLOCKED
    assert not evaluate(policy, at(16)).allowed
    allow_always(policy)
    assert evaluate(policy, at(22)).reason is Reason.ALLOWED


def test_follow_schedule() -> None:
    policy = scheduled()
    blocked = evaluate(policy, at(12))
    assert (blocked.allowed, blocked.reason, blocked.until, blocked.then_allowed) == (
        False,
        Reason.SCHEDULE_BLOCKED,
        at(15),
        True,
    )
    allowed = evaluate(policy, at(16))
    assert (allowed.allowed, allowed.reason, allowed.until) == (True, Reason.SCHEDULE_ALLOWED, at(20))


def test_follow_schedule_needs_windows() -> None:
    with pytest.raises(ValueError):
        follow_schedule(Policy())


def test_temporary_from_schedule_returns_to_schedule() -> None:
    policy = scheduled()
    allow_for(policy, at(21), 60)
    decision = evaluate(policy, at(21, 30))
    assert decision.reason is Reason.TEMPORARY
    assert decision.then_schedule is True
    assert decision.then_allowed is False
    assert normalize(policy, at(22))
    assert policy.mode is Mode.SCHEDULE


@pytest.mark.parametrize("start", [allow_always, block_always])
def test_temporary_from_always_modes_ends_blocked(start) -> None:  # type: ignore[no-untyped-def]
    policy = scheduled()
    start(policy)
    allow_for(policy, at(16), 30)
    assert evaluate(policy, at(16)).then_schedule is False
    assert normalize(policy, at(16, 30))
    assert policy.mode is Mode.BLOCKED


def test_temporary_restart_keeps_origin() -> None:
    policy = scheduled()
    allow_for(policy, at(21), 30)
    allow_for(policy, at(21, 20), 30)
    assert policy.temp_until == at(21, 50)
    assert policy.temp_from_schedule
    normalize(policy, at(21, 50))
    assert policy.mode is Mode.SCHEDULE


def test_temporary_ends_blocked_when_windows_removed() -> None:
    policy = scheduled()
    allow_for(policy, at(21), 30)
    remove_window(policy, None)
    assert policy.mode is Mode.TEMPORARY
    assert evaluate(policy, at(21, 10)).then_schedule is False
    normalize(policy, at(21, 30))
    assert policy.mode is Mode.BLOCKED


def test_removing_last_window_in_schedule_mode_allows() -> None:
    policy = scheduled()
    set_window(policy, 2, TimeWindow(time(8), time(9)))
    remove_window(policy, 0)
    assert policy.mode is Mode.SCHEDULE
    remove_window(policy, 2)
    assert policy.mode is Mode.ALLOWED
    assert policy.schedule.is_empty


def test_removing_windows_in_blocked_mode_keeps_mode() -> None:
    policy = scheduled()
    block_always(policy)
    remove_window(policy, None)
    assert policy.mode is Mode.BLOCKED
