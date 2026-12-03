"""Decides whether the TV is allowed right now."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime, timedelta

from .schedule import TimeWindow


class Mode(enum.StrEnum):
    SCHEDULE = "schedule"  # follow the daily schedule (default)
    TEMPORARY = "temporary"  # allowed until ``temp_until``, then back to the schedule
    ALWAYS = "always"  # allowed, schedule ignored


class Reason(enum.StrEnum):
    ALWAYS = "always"
    TEMPORARY = "temporary"
    NO_SCHEDULE = "no_schedule"
    SCHEDULE_ALLOWED = "schedule_allowed"
    SCHEDULE_BLOCKED = "schedule_blocked"


@dataclass
class Policy:
    """User-controlled settings. Times are timezone-aware."""

    mode: Mode = Mode.SCHEDULE
    temp_until: datetime | None = None
    schedule: TimeWindow | None = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: Reason
    # When the current status ends (None = no planned change).
    until: datetime | None = None
    # Whether the TV will be allowed after ``until`` (None if ``until`` is None).
    then_allowed: bool | None = None


def _schedule_decision(schedule: TimeWindow | None, now: datetime) -> Decision:
    if schedule is None:
        return Decision(allowed=True, reason=Reason.NO_SCHEDULE)
    allowed = schedule.contains(now.timetz())
    boundary, opens = schedule.next_boundary(now)
    return Decision(
        allowed=allowed,
        reason=Reason.SCHEDULE_ALLOWED if allowed else Reason.SCHEDULE_BLOCKED,
        until=boundary,
        then_allowed=opens,
    )


def normalize(policy: Policy, now: datetime) -> bool:
    """Drop an expired temporary allowance. Returns True if ``policy`` was changed."""
    if policy.mode is Mode.TEMPORARY and (policy.temp_until is None or now >= policy.temp_until):
        policy.mode = Mode.SCHEDULE
        policy.temp_until = None
        return True
    return False


def evaluate(policy: Policy, now: datetime) -> Decision:
    """Return the decision for ``now``. Call :func:`normalize` first to expire allowances."""
    if policy.mode is Mode.ALWAYS:
        return Decision(allowed=True, reason=Reason.ALWAYS)
    if policy.mode is Mode.TEMPORARY and policy.temp_until is not None and now < policy.temp_until:
        after = _schedule_decision(policy.schedule, policy.temp_until.astimezone(now.tzinfo))
        return Decision(
            allowed=True,
            reason=Reason.TEMPORARY,
            until=policy.temp_until,
            then_allowed=after.allowed,
        )
    return _schedule_decision(policy.schedule, now)


def allow_always(policy: Policy) -> None:
    policy.mode = Mode.ALWAYS
    policy.temp_until = None


def allow_for(policy: Policy, now: datetime, minutes: int) -> None:
    policy.mode = Mode.TEMPORARY
    policy.temp_until = now + timedelta(minutes=minutes)


def back_to_schedule(policy: Policy) -> None:
    policy.mode = Mode.SCHEDULE
    policy.temp_until = None
