"""Ties together the persistent state, the policy and the TV connection."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from . import policy as pol
from .config import Config
from .policy import Decision
from .schedule import Schedule, TimeWindow
from .state import StateStore
from .tv import EnforceResult, RemoteFactory, TvController, TvStatus

LOGGER = logging.getLogger(__name__)

TICK_SECONDS = 1.0
# How long Block / By schedule wait for the TV to switch off before answering
# (Telegram expects a quick answer to a button press; enforcement continues in the background).
BLOCK_WAIT_SECONDS = 6.0


@dataclass(frozen=True)
class SwitchResult:
    """Result of a button that may switch the TV off (Block, By schedule)."""

    decision: Decision
    # None if the TV is allowed now; otherwise what happened to the TV.
    enforce: EnforceResult | None = None


class Service:
    def __init__(
        self,
        config: Config,
        store: StateStore,
        *,
        remote_factory: RemoteFactory | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self._store = store
        self.state = store.load()
        self._clock = clock or (lambda: datetime.now(config.timezone))
        self._changed = asyncio.Event()
        self._last_fingerprint: tuple[object, ...] | None = None
        self.on_update: Callable[[], Awaitable[None]] | None = None
        self.on_pairing_lost: Callable[[], Awaitable[None]] | None = None
        kwargs = {"remote_factory": remote_factory} if remote_factory else {}
        self.tv = TvController(
            host=config.tv_host,
            certfile=config.certfile,
            keyfile=config.keyfile,
            connect_timeout=config.connect_timeout,
            retry_interval=config.retry_interval,
            paired=self.state.tv_paired and config.certfile.exists(),
            is_allowed=self.is_allowed,
            on_change=self._changed.set,
            on_pairing_lost=self._handle_pairing_lost,
            on_paired=self._handle_paired,
            **kwargs,
        )

    # ------------------------------------------------------------- queries

    def now(self) -> datetime:
        return self._clock()

    @property
    def schedule(self) -> Schedule:
        return self.state.policy.schedule

    def decision(self) -> Decision:
        now = self.now()
        if pol.normalize(self.state.policy, now):
            LOGGER.info("Temporary allowance expired, back to schedule")
            self._save()
        return pol.evaluate(self.state.policy, now)

    def is_allowed(self) -> bool:
        return self.decision().allowed

    @property
    def tv_name(self) -> str | None:
        return self.tv.device_name or self.state.tv_name

    # ------------------------------------------------------------- actions

    def allow_always(self) -> None:
        pol.allow_always(self.state.policy)
        self._after_change()

    def allow_for(self, minutes: int) -> Decision:
        pol.allow_for(self.state.policy, self.now(), minutes)
        self._after_change()
        return self.decision()

    async def block(self) -> SwitchResult:
        """Block always and switch the TV off if it is on."""
        pol.block_always(self.state.policy)
        self._after_change()
        return await self._switch_result()

    async def follow_schedule(self) -> SwitchResult:
        """Follow the schedule (it must have windows); switch the TV off if it is blocked now."""
        pol.follow_schedule(self.state.policy)
        self._after_change()
        return await self._switch_result()

    async def _switch_result(self) -> SwitchResult:
        decision = self.decision()
        if decision.allowed:
            return SwitchResult(decision)
        try:
            result = await asyncio.wait_for(asyncio.shield(self.tv.enforce_now()), BLOCK_WAIT_SECONDS)
        except TimeoutError:
            result = EnforceResult.FAILED
        return SwitchResult(decision, result)

    def set_window(self, index: int, window: TimeWindow) -> None:
        pol.set_window(self.state.policy, index, window)
        self._after_change()

    def remove_window(self, index: int | None) -> None:
        """Remove window ``index`` or all windows (``None``)."""
        pol.remove_window(self.state.policy, index)
        self._after_change()

    # -------------------------------------------------------------- panels

    def set_panel(self, chat_id: int, message_id: int) -> None:
        self.state.panels[chat_id] = message_id
        self._save()

    def drop_panel(self, chat_id: int) -> None:
        if self.state.panels.pop(chat_id, None) is not None:
            self._save()

    # ---------------------------------------------------------------- loop

    async def run(self) -> None:
        tv_task = asyncio.create_task(self.tv.run(), name="tv-connection")
        try:
            while True:
                await self._tick()
                self._changed.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(), TICK_SECONDS)
        finally:
            tv_task.cancel()

    async def _tick(self) -> None:
        decision = self.decision()
        if not decision.allowed and self.tv.is_on:
            self.tv.request_enforce()
        if self.tv.device_name and self.tv.device_name != self.state.tv_name:
            self.state.tv_name = self.tv.device_name
            self._save()
        fingerprint = self._fingerprint(decision)
        if fingerprint != self._last_fingerprint:
            self._last_fingerprint = fingerprint
            if self.on_update is not None:
                try:
                    await self.on_update()
                except Exception:
                    LOGGER.exception("Panel update failed")

    def _fingerprint(self, decision: Decision) -> tuple[object, ...]:
        return (
            decision,
            self.schedule,
            self.tv.status,
            self.tv_name,
            self.now().date(),  # "tomorrow" in texts changes at midnight
        )

    # ------------------------------------------------------------- helpers

    def _after_change(self) -> None:
        self._save()
        self._changed.set()

    def _save(self) -> None:
        self._store.save(self.state)

    def _handle_paired(self, name: str | None) -> None:
        self.state.tv_paired = True
        if name:
            self.state.tv_name = name
        self._save()

    def _handle_pairing_lost(self) -> None:
        self.state.tv_paired = False
        self._save()
        if self.on_pairing_lost is not None:
            asyncio.get_running_loop().create_task(self.on_pairing_lost())

    @property
    def tv_status(self) -> TvStatus:
        return self.tv.status
