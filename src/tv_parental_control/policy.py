"""Decides whether the TV is allowed right now.

Modes (see the state diagram in README.md):

* ``ALLOWED``   — allowed always (initial mode).
* ``BLOCKED``   — blocked always.
* ``SCHEDULE``  — allowed inside any of up to three daily windows.
* ``TEMPORARY`` — allowed until ``temp_until``. Afterwards the mode becomes ``SCHEDULE`` if the
  allowance was started from ``SCHEDULE`` and the schedule still has windows, otherwise ``BLOCKED``.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .schedule import Schedule, TimeWindow


class Mode(enum.StrEnum):
    ALLOWED = "allowed"
    BLOCKED = "blocked"
    SCHEDULE = "schedule"
    TEMPORARY = "temporary"


class Reason(enum.StrEnum):
    ALLOWED = "allowed"
    BLOCKED = "blocked"
    TEMPORARY = "temporary"
    SCHEDULE_ALLOWED = "schedule_allowed"
    SCHEDULE_BLOCKED = "schedule_blocked"


@dataclass
class Policy:
    """User-controlled settings. Times are timezone-aware."""

    mode: Mode = Mode.ALLOWED
    temp_until: datetime | None = None
    # True if the temporary allowance was started from SCHEDULE mode.
    temp_from_schedule: bool = False
    schedule: Schedule = field(default_factory=Schedule)

    @property
    def temp_returns_to_schedule(self) -> bool:
        return self.temp_from_schedule and not self.schedule.is_empty


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: Reason
    # When the current status ends (None = no planned change).
    until: datetime | None = None
    # Whether the TV will be allowed after ``until`` (None if ``until`` is None).
    then_allowed: bool | None = None
    # For TEMPORARY: True if the mode after ``until`` is SCHEDULE, False if BLOCKED.
    then_schedule: bool | None = None


def _schedule_decision(schedule: Schedule, now: datetime) -> Decision:
    allowed = schedule.contains(now.timetz())
    change = schedule.next_change(now)
    return Decision(
        allowed=allowed,
        reason=Reason.SCHEDULE_ALLOWED if allowed else Reason.SCHEDULE_BLOCKED,
        until=change[0] if change else None,
        then_allowed=change[1] if change else None,
    )


def normalize(policy: Policy, now: datetime) -> bool:
    """End an expired temporary allowance. Returns True if ``policy`` was changed."""
    if policy.mode is not Mode.TEMPORARY:
        return False
    if policy.temp_until is not None and now < policy.temp_until:
        return False
    policy.mode = Mode.SCHEDULE if policy.temp_returns_to_schedule else Mode.BLOCKED
    policy.temp_until = None
    policy.temp_from_schedule = False
    return True


def evaluate(policy: Policy, now: datetime) -> Decision:
    """Return the decision for ``now``. Call :func:`normalize` first to end allowances."""
    if policy.mode is Mode.ALLOWED:
        return Decision(allowed=True, reason=Reason.ALLOWED)
    if policy.mode is Mode.BLOCKED:
        return Decision(allowed=False, reason=Reason.BLOCKED)
    if policy.mode is Mode.TEMPORARY and policy.temp_until is not None and now < policy.temp_until:
        to_schedule = policy.temp_returns_to_schedule
        then_allowed = (
            policy.schedule.contains(policy.temp_until.astimezone(now.tzinfo).timetz()) if to_schedule else False
        )
        return Decision(
            allowed=True,
            reason=Reason.TEMPORARY,
            until=policy.temp_until,
            then_allowed=then_allowed,
            then_schedule=to_schedule,
        )
    return _schedule_decision(policy.schedule, now)


# ----------------------------------------------------------------- actions


def _end_temporary(policy: Policy) -> None:
    policy.temp_until = None
    policy.temp_from_schedule = False


def allow_always(policy: Policy) -> None:
    policy.mode = Mode.ALLOWED
    _end_temporary(policy)


def block_always(policy: Policy) -> None:
    policy.mode = Mode.BLOCKED
    _end_temporary(policy)


def follow_schedule(policy: Policy) -> None:
    """Switch to SCHEDULE mode. The schedule must have at least one window."""
    if policy.schedule.is_empty:
        raise ValueError("The schedule has no windows")
    policy.mode = Mode.SCHEDULE
    _end_temporary(policy)


def allow_for(policy: Policy, now: datetime, minutes: int) -> None:
    """Allow the TV for ``minutes`` from now. Pressing it again restarts the countdown."""
    if policy.mode is not Mode.TEMPORARY:
        policy.temp_from_schedule = policy.mode is Mode.SCHEDULE
    policy.mode = Mode.TEMPORARY
    policy.temp_until = now + timedelta(minutes=minutes)


def set_window(policy: Policy, index: int, window: TimeWindow) -> None:
    policy.schedule = policy.schedule.with_slot(index, window)


def remove_window(policy: Policy, index: int | None) -> None:
    """Remove one window (``index``) or all of them (``None``).

    If no windows are left while in SCHEDULE mode, the mode becomes ALLOWED.
    """
    schedule = policy.schedule
    for i in range(len(schedule.slots)) if index is None else (index,):
        schedule = schedule.with_slot(i, None)
    policy.schedule = schedule
    if schedule.is_empty and policy.mode is Mode.SCHEDULE:
        policy.mode = Mode.ALLOWED
