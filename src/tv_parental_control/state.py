"""Persistent state: the policy and the pinned panel messages. Stored as JSON in DATA_DIR."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .policy import Mode, Policy
from .schedule import TimeWindow

LOGGER = logging.getLogger(__name__)


@dataclass
class State:
    policy: Policy = field(default_factory=Policy)
    # chat_id -> message_id of the pinned panel in that chat
    panels: dict[int, int] = field(default_factory=dict)
    tv_paired: bool = False
    tv_name: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.policy.mode.value,
            "temp_until": self.policy.temp_until.isoformat() if self.policy.temp_until else None,
            "schedule": self.policy.schedule.to_dict() if self.policy.schedule else None,
            "panels": {str(chat): msg for chat, msg in self.panels.items()},
            "tv_paired": self.tv_paired,
            "tv_name": self.tv_name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> State:
        policy = Policy(mode=Mode(data.get("mode", Mode.SCHEDULE.value)))
        temp_until = data.get("temp_until")
        if isinstance(temp_until, str):
            policy.temp_until = datetime.fromisoformat(temp_until)
        schedule = data.get("schedule")
        if isinstance(schedule, dict):
            policy.schedule = TimeWindow.from_dict(schedule)
        panels_raw = data.get("panels") or {}
        panels = {int(chat): int(msg) for chat, msg in dict(panels_raw).items()}  # type: ignore[call-overload]
        tv_name = data.get("tv_name")
        return cls(
            policy=policy,
            panels=panels,
            tv_paired=bool(data.get("tv_paired", False)),
            tv_name=tv_name if isinstance(tv_name, str) else None,
        )


class StateStore:
    """Loads and atomically saves :class:`State`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> State:
        if not self.path.exists():
            return State()
        try:
            return State.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            LOGGER.exception("Cannot read %s, starting with default state", self.path)
            return State()

    def save(self, state: State) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state.to_dict(), indent=2, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix=".state-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
