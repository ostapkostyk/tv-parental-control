from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from tv_parental_control.policy import (
    Mode,
    Policy,
    Reason,
    allow_always,
    allow_for,
    back_to_schedule,
    evaluate,
    normalize,
)
from tv_parental_control.schedule import TimeWindow

TZ = ZoneInfo("Europe/Berlin")
WINDOW = TimeWindow(time(15), time(20))


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 3, hour, minute, tzinfo=TZ)


def test_default_is_allowed_without_schedule() -> None:
    decision = evaluate(Policy(), at(12))
    assert decision.allowed
    assert decision.reason is Reason.NO_SCHEDULE
    assert decision.until is None


def test_schedule_blocked_and_allowed() -> None:
    policy = Policy(schedule=WINDOW)
    blocked = evaluate(policy, at(12))
    assert not blocked.allowed
    assert blocked.reason is Reason.SCHEDULE_BLOCKED
    assert blocked.until == at(15)
    assert blocked.then_allowed is True

    allowed = evaluate(policy, at(16))
    assert allowed.allowed
    assert allowed.reason is Reason.SCHEDULE_ALLOWED
    assert allowed.until == at(20)
    assert allowed.then_allowed is False


def test_always_ignores_schedule() -> None:
    policy = Policy(schedule=WINDOW)
    allow_always(policy)
    decision = evaluate(policy, at(22))
    assert decision.allowed
    assert decision.reason is Reason.ALWAYS


def test_temporary_then_back_to_schedule() -> None:
    policy = Policy(schedule=WINDOW)
    allow_for(policy, at(21), 60)
    decision = evaluate(policy, at(21, 30))
    assert decision.allowed
    assert decision.reason is Reason.TEMPORARY
    assert decision.until == at(22)
    assert decision.then_allowed is False

    assert not normalize(policy, at(21, 59))
    assert normalize(policy, at(22))
    assert policy.mode is Mode.SCHEDULE
    assert not evaluate(policy, at(22)).allowed


def test_temporary_restarts_from_now() -> None:
    policy = Policy(schedule=WINDOW)
    allow_for(policy, at(21), 30)
    allow_for(policy, at(21, 20), 30)
    assert policy.temp_until == at(21, 50)


def test_temporary_from_always_and_inside_window() -> None:
    policy = Policy(schedule=WINDOW)
    allow_always(policy)
    allow_for(policy, at(19, 30), 60)
    assert policy.mode is Mode.TEMPORARY
    assert policy.temp_until == at(19, 30) + timedelta(hours=1)
    decision = evaluate(policy, at(19, 45))
    assert decision.reason is Reason.TEMPORARY
    assert decision.until == at(20, 30)


def test_back_to_schedule() -> None:
    policy = Policy(schedule=WINDOW)
    allow_always(policy)
    back_to_schedule(policy)
    assert policy.mode is Mode.SCHEDULE
    assert not evaluate(policy, at(12)).allowed
