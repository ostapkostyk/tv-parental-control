"""TV controller and service tests against a simulated TV (no network)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from androidtvremote2 import CannotConnect, InvalidAuth

from tv_parental_control import tv as tv_module
from tv_parental_control.config import load_config
from tv_parental_control.schedule import TimeWindow
from tv_parental_control.service import Service
from tv_parental_control.state import StateStore
from tv_parental_control.tv import EnforceResult, TvStatus

TZ = ZoneInfo("Europe/Berlin")


class FakeTv:
    """The 'physical' TV. In standby it is fully offline, like a TV in deep power saving."""

    def __init__(self) -> None:
        self.on = False
        self.trusts_client = True
        self.pairing_code = "ABCDEF"
        self.power_presses = 0
        self.remotes: list[FakeRemote] = []

    def press_remote_power(self) -> None:  # the child presses the button on the real remote
        self.on = True


class FakeProtocol:
    def __init__(self) -> None:
        self.on_con_lost: asyncio.Future[object] = asyncio.get_running_loop().create_future()


class FakeRemote:
    def __init__(self, world: FakeTv, certfile: str) -> None:
        self.world = world
        self.certfile = certfile
        self.is_on: bool | None = None
        self.device_info = {"manufacturer": "ACME", "model": "Test TV"}
        self._callbacks: list[Callable[[bool], None]] = []
        self._remote_message_protocol: FakeProtocol | None = None
        self._pairing = False
        world.remotes.append(self)

    async def async_generate_cert_if_missing(self) -> bool:
        path = Path(self.certfile)
        if path.exists():
            return False
        path.write_text("cert")
        path.with_name("key.pem").write_text("key")
        return True

    async def async_connect(self) -> None:
        if not self.world.on:
            await asyncio.sleep(3600)  # like an unanswered TCP SYN
        if not self.world.trusts_client:
            raise InvalidAuth("Need to pair")
        self._remote_message_protocol = FakeProtocol()
        self.is_on = True

    def add_is_on_updated_callback(self, callback: Callable[[bool], None]) -> None:
        self._callbacks.append(callback)

    def send_key_command(self, key_code: str, direction: str = "SHORT") -> None:
        assert key_code == "POWER"
        self.world.power_presses += 1
        self.world.on = False
        self.is_on = False
        for callback in self._callbacks:
            callback(False)
        protocol = self._remote_message_protocol
        if protocol and not protocol.on_con_lost.done():
            protocol.on_con_lost.set_result(None)  # TV goes offline

    async def async_start_pairing(self) -> None:
        if not self.world.on:
            raise CannotConnect
        self._pairing = True

    async def async_finish_pairing(self, pairing_code: str) -> None:
        if pairing_code != self.world.pairing_code:
            raise InvalidAuth("wrong code")
        self.world.trusts_client = True

    def disconnect(self) -> None:
        protocol = self._remote_message_protocol
        if protocol and not protocol.on_con_lost.done():
            protocol.on_con_lost.set_result(None)
        self._remote_message_protocol = None


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv_module, "POWER_COOLDOWN", 0.05)
    monkeypatch.setattr(tv_module, "OFF_CONFIRM_TIMEOUT", 0.2)
    monkeypatch.setattr("tv_parental_control.service.TICK_SECONDS", 0.02)


def make_service(tmp_path: Path, world: FakeTv, clock: Clock, *, paired: bool = True) -> Service:
    config = load_config(
        {
            "TELEGRAM_BOT_TOKEN": "123456789:AAH-example-token",
            "TELEGRAM_ALLOWED_USERS": "123456789",
            "TV_HOST": "192.168.1.50",
            "DATA_DIR": str(tmp_path),
            "CONNECT_TIMEOUT": "0.05",
            "RETRY_INTERVAL": "0.02",
        }
    )
    store = StateStore(config.state_file)
    if paired:
        config.certfile.write_text("cert")
        config.keyfile.write_text("key")
        state = store.load()
        state.tv_paired = True
        store.save(state)

    def factory(certfile: str, keyfile: str, host: str) -> FakeRemote:
        return FakeRemote(world, certfile)

    return Service(config, store, remote_factory=factory, clock=clock)


async def wait_for(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_blocked_tv_is_switched_off_quickly(tmp_path: Path) -> None:
    world = FakeTv()
    clock = Clock(datetime(2026, 12, 3, 22, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock)
    service.set_window(0, TimeWindow(time(15), time(20)))
    await service.follow_schedule()
    task = asyncio.create_task(service.run())
    try:
        await asyncio.sleep(0.2)  # several connect attempts time out while the TV is offline
        world.press_remote_power()
        await wait_for(lambda: world.power_presses == 1)
        await wait_for(lambda: service.tv_status is TvStatus.UNREACHABLE)
        await asyncio.sleep(0.2)
        assert world.power_presses == 1  # no extra toggle that would switch it back on
    finally:
        task.cancel()


async def test_allowed_tv_stays_on(tmp_path: Path) -> None:
    world = FakeTv()
    clock = Clock(datetime(2026, 12, 3, 16, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock)
    service.set_window(0, TimeWindow(time(15), time(20)))
    await service.follow_schedule()
    task = asyncio.create_task(service.run())
    try:
        world.press_remote_power()
        await wait_for(lambda: service.tv_status is TvStatus.ON)
        await asyncio.sleep(0.2)
        assert world.power_presses == 0
        # the window closes -> the TV is switched off by the periodic check
        clock.now = datetime(2026, 12, 3, 20, 0, tzinfo=TZ)
        await wait_for(lambda: world.power_presses == 1)
    finally:
        task.cancel()


async def test_temporary_allowance_then_schedule(tmp_path: Path) -> None:
    world = FakeTv()
    clock = Clock(datetime(2026, 12, 3, 21, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock)
    service.set_window(0, TimeWindow(time(15), time(20)))
    await service.follow_schedule()
    service.allow_for(30)
    task = asyncio.create_task(service.run())
    try:
        world.press_remote_power()
        await wait_for(lambda: service.tv_status is TvStatus.ON)
        clock.now = datetime(2026, 12, 3, 21, 30, tzinfo=TZ)
        await wait_for(lambda: world.power_presses == 1)
    finally:
        task.cancel()


async def test_block_and_schedule_buttons(tmp_path: Path) -> None:
    world = FakeTv()
    clock = Clock(datetime(2026, 12, 3, 22, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock)
    service.set_window(0, TimeWindow(time(15), time(20)))
    task = asyncio.create_task(service.run())
    try:
        world.press_remote_power()
        await wait_for(lambda: service.tv_status is TvStatus.ON)  # initial mode: allowed always
        result = await service.block()
        assert result.enforce is EnforceResult.TURNED_OFF
        assert (await service.block()).enforce is EnforceResult.ALREADY_OFF

        clock.now = datetime(2026, 12, 3, 16, 0, tzinfo=TZ)
        result = await service.follow_schedule()
        assert result.enforce is None
        assert result.decision.until == datetime(2026, 12, 3, 20, 0, tzinfo=TZ)

        service.remove_window(None)  # last window removed in schedule mode -> allowed always
        assert service.decision().allowed
    finally:
        task.cancel()


async def test_pairing_lost_and_repair(tmp_path: Path) -> None:
    world = FakeTv()
    world.trusts_client = False
    clock = Clock(datetime(2026, 12, 3, 22, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock)
    lost = asyncio.Event()

    async def on_lost() -> None:
        lost.set()

    service.on_pairing_lost = on_lost
    task = asyncio.create_task(service.run())
    try:
        world.on = True
        await asyncio.wait_for(lost.wait(), 2)
        assert service.tv_status is TvStatus.PAIRING_LOST
        assert not StateStore(service.config.state_file).load().tv_paired

        await service.tv.start_pairing()
        assert service.tv_status is TvStatus.PAIRING
        with pytest.raises(InvalidAuth):
            await service.tv.finish_pairing("000000")
        await service.tv.finish_pairing("ABCDEF")
        assert StateStore(service.config.state_file).load().tv_paired
        # reconnects and enforces the (default: no) schedule -> TV stays on
        await wait_for(lambda: service.tv_status is TvStatus.ON)
        assert service.tv_name == "ACME Test TV"
    finally:
        task.cancel()


async def test_first_pairing_creates_certificate(tmp_path: Path) -> None:
    world = FakeTv()
    world.on = True
    clock = Clock(datetime(2026, 12, 3, 12, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock, paired=False)
    assert service.tv_status is TvStatus.NOT_PAIRED
    await service.tv.start_pairing()
    assert service.config.certfile.exists()
    await service.tv.finish_pairing("ABCDEF")
    assert service.tv_status is TvStatus.UNREACHABLE  # paired, loop not running in this test


async def test_pairing_unreachable(tmp_path: Path) -> None:
    world = FakeTv()
    clock = Clock(datetime(2026, 12, 3, 12, 0, tzinfo=TZ))
    service = make_service(tmp_path, world, clock, paired=False)
    with pytest.raises(CannotConnect):
        await service.tv.start_pairing()
    assert service.tv_status is TvStatus.NOT_PAIRED
