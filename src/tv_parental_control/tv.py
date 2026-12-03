"""Connection to the TV over the Android TV Remote protocol v2 and switching it off."""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from androidtvremote2 import AndroidTVRemote, CannotConnect, ConnectionClosed, InvalidAuth

LOGGER = logging.getLogger(__name__)

CLIENT_NAME = "TV Parental Control"
PAIRING_START_TIMEOUT = 15.0
OFF_CONFIRM_TIMEOUT = 5.0
# Minimum pause between two POWER key presses. POWER is a toggle: pressing it again while the
# TV is still shutting down would switch it back on.
POWER_COOLDOWN = 10.0
ENFORCE_ATTEMPTS = 3


class TvStatus(enum.StrEnum):
    NOT_PAIRED = "not_paired"  # no pairing yet
    PAIRING_LOST = "pairing_lost"  # TV rejected our certificate (pairing was reset on the TV)
    PAIRING = "pairing"  # pairing in progress
    UNREACHABLE = "unreachable"  # off (deep standby) or not in the network
    ON = "on"
    OFF = "off"  # connected, but the screen is off


class EnforceResult(enum.StrEnum):
    TURNED_OFF = "turned_off"
    ALREADY_OFF = "already_off"  # TV was already off or unreachable
    FAILED = "failed"


class RemoteLike(Protocol):  # the subset of AndroidTVRemote we use; eases testing
    is_on: bool | None

    @property
    def device_info(self) -> dict[str, str] | None: ...
    async def async_generate_cert_if_missing(self) -> bool: ...
    async def async_connect(self) -> None: ...
    async def async_start_pairing(self) -> None: ...
    async def async_finish_pairing(self, pairing_code: str) -> None: ...
    def add_is_on_updated_callback(self, callback: Callable[[bool], None]) -> None: ...
    def send_key_command(self, key_code: int | str, direction: int | str = ...) -> None: ...
    def disconnect(self) -> None: ...


RemoteFactory = Callable[..., RemoteLike]


def _default_factory(certfile: str, keyfile: str, host: str) -> RemoteLike:
    # enable_ime=False: we don't need the current app, and some TVs show an on-screen
    # "use keyboard on mobile device" prompt when IME is enabled.
    return AndroidTVRemote(CLIENT_NAME, certfile, keyfile, host, enable_ime=False)  # type: ignore[return-value]


class TvController:
    """Keeps a connection to the TV and switches it off when it is not allowed.

    The library's own reconnect loop has no connect timeout: when the TV is in deep standby it
    is fully offline and every attempt waits for the kernel TCP timeout (> 1 minute). This class
    uses its own loop with a short timeout per attempt instead.
    """

    def __init__(
        self,
        *,
        host: str,
        certfile: Path,
        keyfile: Path,
        connect_timeout: float,
        retry_interval: float,
        paired: bool,
        is_allowed: Callable[[], bool],
        on_change: Callable[[], None],
        on_pairing_lost: Callable[[], None],
        on_paired: Callable[[str | None], None],
        remote_factory: RemoteFactory = _default_factory,
    ) -> None:
        self._host = host
        self._certfile = certfile
        self._keyfile = keyfile
        self._connect_timeout = connect_timeout
        self._retry_interval = retry_interval
        self._paired = paired
        self._is_allowed = is_allowed
        self._on_change = on_change
        self._on_pairing_lost = on_pairing_lost
        self._on_paired = on_paired
        self._factory = remote_factory

        self._remote: RemoteLike | None = None
        self._is_on: bool | None = None
        self._auth_lost = False
        self._pairing_remote: RemoteLike | None = None
        self._pairing_active = False
        self._wake = asyncio.Event()  # interrupts waits in the connection loop
        self._drop = asyncio.Event()  # asks the loop to drop the current connection
        self._off_event = asyncio.Event()
        self._enforce_task: asyncio.Task[EnforceResult] | None = None
        self._last_power = 0.0
        self.device_name: str | None = None

    # ------------------------------------------------------------------ status

    @property
    def connected(self) -> bool:
        return self._remote is not None

    @property
    def is_on(self) -> bool:
        return self.connected and bool(self._is_on)

    @property
    def status(self) -> TvStatus:
        if self._pairing_active:
            return TvStatus.PAIRING
        if self._auth_lost:
            return TvStatus.PAIRING_LOST
        if not self._paired:
            return TvStatus.NOT_PAIRED
        if not self.connected:
            return TvStatus.UNREACHABLE
        return TvStatus.ON if self._is_on else TvStatus.OFF

    # ------------------------------------------------------------ connection

    async def run(self) -> None:
        """Connection loop; runs forever."""
        while True:
            if self._pairing_active or not self._paired or self._auth_lost:
                await self._sleep(3600)
                continue
            self._drop.clear()
            remote = self._factory(str(self._certfile), str(self._keyfile), self._host)
            try:
                await asyncio.wait_for(remote.async_connect(), self._connect_timeout)
            except InvalidAuth:
                remote.disconnect()
                LOGGER.warning("TV rejected the pairing certificate; pairing is needed again")
                self._auth_lost = True
                self._on_change()
                self._on_pairing_lost()
                continue
            except (CannotConnect, ConnectionClosed, TimeoutError, OSError) as exc:
                remote.disconnect()
                LOGGER.debug("TV not reachable: %r", exc)
                await self._sleep(self._retry_interval)
                continue

            if self._pairing_active or self._drop.is_set():
                remote.disconnect()  # pairing started while we were connecting
                continue
            LOGGER.info("Connected to the TV")
            self._remote = remote
            info = remote.device_info
            if info:
                self.device_name = " ".join(filter(None, (info.get("manufacturer"), info.get("model")))) or None
            remote.add_is_on_updated_callback(self._handle_is_on)
            self._handle_is_on(bool(remote.is_on))
            try:
                await self._wait_disconnected(remote)
            finally:
                remote.disconnect()
                self._remote = None
                self._is_on = None
                self._off_event.set()
                LOGGER.info("Disconnected from the TV")
                self._on_change()

    async def _sleep(self, seconds: float) -> None:
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)

    async def _wait_disconnected(self, remote: RemoteLike) -> None:
        drop = asyncio.ensure_future(self._drop.wait())
        lost = self._connection_lost_future(remote)
        try:
            if lost is not None:
                await asyncio.wait({drop, lost}, return_when=asyncio.FIRST_COMPLETED)
            else:  # fallback if the library internals change
                while not drop.done() and getattr(remote, "_remote_message_protocol", None):  # noqa: ASYNC110
                    await asyncio.sleep(1)
        finally:
            drop.cancel()

    @staticmethod
    def _connection_lost_future(remote: Any) -> asyncio.Future[Any] | None:
        # androidtvremote2 (0.3.x) has no public "wait until disconnected" API. Its protocol
        # object exposes ``on_con_lost``; it also closes idle connections after 16 s without
        # the TV's 5-second pings, so a TV that drops off the network is noticed.
        protocol = getattr(remote, "_remote_message_protocol", None)
        future = getattr(protocol, "on_con_lost", None)
        return future if isinstance(future, asyncio.Future) else None

    def _handle_is_on(self, is_on: bool) -> None:
        LOGGER.info("TV is_on: %s", is_on)
        self._is_on = is_on
        if is_on:
            self._off_event.clear()
        else:
            self._off_event.set()
        self._on_change()
        if is_on and not self._is_allowed():
            self.request_enforce()

    # ----------------------------------------------------------- enforcement

    def request_enforce(self) -> asyncio.Task[EnforceResult]:
        """Switch the TV off if it is on and not allowed. Reuses a running attempt."""
        if self._enforce_task is None or self._enforce_task.done():
            self._enforce_task = asyncio.create_task(self._enforce())
        return self._enforce_task

    async def enforce_now(self) -> EnforceResult:
        if not self.is_on:
            return EnforceResult.ALREADY_OFF
        return await asyncio.shield(self.request_enforce())

    async def _enforce(self) -> EnforceResult:
        turned_off = False
        for _ in range(ENFORCE_ATTEMPTS):
            remote = self._remote
            if remote is None or not self._is_on or self._is_allowed():
                return EnforceResult.TURNED_OFF if turned_off else EnforceResult.ALREADY_OFF
            wait = self._last_power + POWER_COOLDOWN - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            LOGGER.info("TV is on but not allowed: sending POWER")
            self._off_event.clear()
            try:
                remote.send_key_command("POWER")
            except ConnectionClosed:
                return EnforceResult.TURNED_OFF
            self._last_power = time.monotonic()
            turned_off = True
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._off_event.wait(), OFF_CONFIRM_TIMEOUT)
            if not self.is_on:
                return EnforceResult.TURNED_OFF
        LOGGER.warning("TV did not turn off after POWER")
        return EnforceResult.FAILED

    # --------------------------------------------------------------- pairing

    @property
    def pairing_active(self) -> bool:
        return self._pairing_active

    async def start_pairing(self) -> None:
        """Ask the TV to show a pairing code.

        :raises CannotConnect: the TV is not reachable.
        :raises ConnectionClosed: the TV did not answer.
        """
        self._pairing_active = True
        self._drop.set()  # pairing needs the TV; stop the normal connection meanwhile
        self._on_change()
        self._close_pairing_remote()
        self._certfile.parent.mkdir(parents=True, exist_ok=True)
        remote = self._factory(str(self._certfile), str(self._keyfile), self._host)
        try:
            if await remote.async_generate_cert_if_missing():
                for path in (self._certfile, self._keyfile):
                    with contextlib.suppress(OSError):
                        os.chmod(path, 0o600)
            await asyncio.wait_for(remote.async_start_pairing(), PAIRING_START_TIMEOUT)
        except TimeoutError as exc:
            remote.disconnect()
            self.cancel_pairing()
            raise ConnectionClosed("TV did not answer") from exc
        except BaseException:
            remote.disconnect()
            self.cancel_pairing()
            raise
        self._pairing_remote = remote

    async def finish_pairing(self, code: str) -> None:
        """Send the code shown on the TV.

        :raises InvalidAuth: wrong code (pairing stays active, the user may retry).
        :raises ConnectionClosed: the TV closed the pairing request; call :meth:`start_pairing`.
        """
        remote = self._pairing_remote
        if remote is None:
            raise ConnectionClosed("Pairing is not active")
        await remote.async_finish_pairing(code)
        self._pairing_remote = None
        remote.disconnect()
        self._paired = True
        self._auth_lost = False
        self._pairing_active = False
        LOGGER.info("Paired with the TV")
        self._on_paired(self.device_name)
        self._on_change()
        self._wake.set()

    def cancel_pairing(self) -> None:
        self._close_pairing_remote()
        if self._pairing_active:
            self._pairing_active = False
            self._on_change()
        self._wake.set()

    def _close_pairing_remote(self) -> None:
        if self._pairing_remote is not None:
            self._pairing_remote.disconnect()
            self._pairing_remote = None
