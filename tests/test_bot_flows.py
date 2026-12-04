"""End-to-end dialog tests: Telegram updates in, recorded Bot API calls out (no network)."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageText,
    PinChatMessage,
    SendMessage,
    TelegramMethod,
)
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from tv_parental_control import bot as bot_module
from tv_parental_control.bot import ControlBot
from tv_parental_control.config import load_config
from tv_parental_control.i18n import Texts
from tv_parental_control.policy import Reason
from tv_parental_control.schedule import TimeWindow
from tv_parental_control.service import Service
from tv_parental_control.state import StateStore
from tv_parental_control.tv import TvStatus

from .test_tv_service import FakeRemote, FakeTv

TZ = ZoneInfo("Europe/Berlin")
USER_ID = 123456789
STRANGER_ID = 555


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self._ids = itertools.count(1000)

    async def close(self) -> None:
        pass

    async def make_request(self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None) -> Any:
        self.calls.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=next(self._ids),
                date=datetime.now(UTC),
                chat=Chat(id=method.chat_id, type="private"),
                text=method.text,
            )
        return True

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:  # pragma: no cover
        yield b""

    def of(self, kind: type) -> list[Any]:
        return [c for c in self.calls if isinstance(c, kind)]


class Harness:
    def __init__(self, tmp_path: Path, world: FakeTv, paired: bool) -> None:
        config = load_config(
            {
                "TELEGRAM_BOT_TOKEN": "123456789:AAH-example-token-for-tests",
                "TELEGRAM_ALLOWED_USERS": str(USER_ID),
                "TV_HOST": "192.168.1.50",
                "DATA_DIR": str(tmp_path),
            }
        )
        store = StateStore(config.state_file)
        if paired:
            config.certfile.write_text("cert")
            config.keyfile.write_text("key")
            state = store.load()
            state.tv_paired = True
            store.save(state)
        self.now = datetime(2026, 12, 3, 22, 0, tzinfo=TZ)
        self.service = Service(
            config,
            store,
            remote_factory=lambda certfile, keyfile, host: FakeRemote(world, certfile),
            clock=lambda: self.now,
        )
        self.control = ControlBot(self.service, Texts("en"))
        self.session = FakeSession()
        self.control.bot.session = self.session
        self._ids = itertools.count(1)

    async def send(self, text: str, user_id: int = USER_ID) -> int:
        message_id = next(self._ids)
        user = User(id=user_id, is_bot=False, first_name="Parent")
        message = Message(
            message_id=message_id,
            date=datetime.now(UTC),
            chat=Chat(id=user_id, type="private"),
            from_user=user,
            text=text,
            entities=[{"type": "bot_command", "offset": 0, "length": len(text)}] if text.startswith("/") else None,
        )
        await self.control.dp.feed_update(self.control.bot, Update(update_id=message_id, message=message))
        return message_id

    async def press(self, data: str, message_id: int | None = None) -> None:
        message_id = message_id or self.service.state.panels.get(USER_ID, 1)
        user = User(id=USER_ID, is_bot=False, first_name="Parent")
        message = Message(
            message_id=message_id, date=datetime.now(UTC), chat=Chat(id=USER_ID, type="private"), text="x"
        )
        query = CallbackQuery(id=str(next(self._ids)), from_user=user, chat_instance="1", message=message, data=data)
        await self.control.dp.feed_update(self.control.bot, Update(update_id=next(self._ids), callback_query=query))

    def toasts(self) -> list[str | None]:
        return [c.text for c in self.session.of(AnswerCallbackQuery)]

    def sent_texts(self) -> list[str]:
        return [c.text for c in self.session.of(SendMessage)]


@pytest.fixture
def world() -> FakeTv:
    return FakeTv()


async def test_start_sends_pinned_panel_and_ignores_strangers(tmp_path: Path, world: FakeTv) -> None:
    h = Harness(tmp_path, world, paired=True)
    await h.send("/start", user_id=STRANGER_ID)
    assert h.session.calls == []

    command_id = await h.send("/start")
    panel = h.session.of(SendMessage)[0]
    assert "📺 <b>TV</b>" in panel.text
    panel_id = h.service.state.panels[USER_ID]
    assert h.session.of(PinChatMessage)[0].message_id == panel_id
    assert command_id in [c.message_id for c in h.session.of(DeleteMessage)]

    await h.send("/menu")  # a new panel replaces the old one
    assert h.service.state.panels[USER_ID] != panel_id
    assert panel_id in [c.message_id for c in h.session.of(DeleteMessage)]


async def test_schedule_menu_and_dialog(tmp_path: Path, world: FakeTv) -> None:
    h = Harness(tmp_path, world, paired=True)
    await h.send("/start")
    await h.press("v:settings")
    assert "⚙️ <b>Settings</b>" in h.session.of(EditMessageText)[-1].text
    await h.press("v:schedule")
    assert "(1) not set" in h.session.of(EditMessageText)[-1].text

    await h.press("s:edit:1")
    prompt = h.sent_texts()[-1]
    assert "window 2 of 3" in prompt
    assert "Overlapping or adjacent windows are merged" in prompt
    assert "<code>15:00-20:00</code> or <code>15-20</code>" in prompt
    first_user_msg = await h.send("25:00-20:00")
    assert "Invalid time: <b>25:00</b>" in h.sent_texts()[-1]
    second_user_msg = await h.send("20 – 1;")
    assert "Window 2: TV allowed from <b>20:00</b> to <b>01:00</b> (next day)" in h.sent_texts()[-1]

    deleted_before = {c.message_id for c in h.session.of(DeleteMessage)}
    await h.press("s:save")
    assert h.service.schedule.slots[1] == TimeWindow(time(20), time(1))
    assert h.toasts()[-1] == "Window (2) saved: 20:00–01:00"
    deleted = {c.message_id for c in h.session.of(DeleteMessage)} - deleted_before
    assert {first_user_msg, second_user_msg} <= deleted
    assert len(deleted) == 5  # prompt, error, confirm + two user messages
    assert "(2) 20:00–01:00 (next day)" in h.session.of(EditMessageText)[-1].text
    assert h.service.decision().reason is Reason.ALLOWED  # saving from settings keeps the mode

    await h.press("v:remove")
    await h.press("s:rm:1")
    assert h.toasts()[-1] == "Window (2) removed"
    assert h.service.schedule.is_empty
    assert "(2) not set" in h.session.of(EditMessageText)[-1].text


async def test_by_schedule_without_windows(tmp_path: Path, world: FakeTv) -> None:
    h = Harness(tmp_path, world, paired=True)
    await h.send("/start")
    await h.press("p:schedule")
    assert "window 1 of 3" in h.sent_texts()[-1]
    await h.press("in:cancel")  # refusing changes nothing
    assert h.service.decision().reason is Reason.ALLOWED

    await h.press("p:schedule")
    await h.send("15-20")
    await h.press("s:save")
    assert h.service.decision().reason is Reason.SCHEDULE_BLOCKED  # 22:00 is outside the window
    assert h.toasts()[-1] == "By schedule: blocked until tomorrow 15:00"


async def test_allow_block_buttons(tmp_path: Path, world: FakeTv) -> None:
    h = Harness(tmp_path, world, paired=True)
    h.service.set_window(0, TimeWindow(time(15), time(20)))
    await h.send("/start")
    await h.press("p:for:60")
    assert h.toasts()[-1] == "Allowed until 23:00"
    assert "then blocked" in h.session.of(EditMessageText)[-1].text  # started from "allowed always"
    await h.press("p:allow")
    assert h.toasts()[-1] == "Allowed always"
    await h.press("p:block")
    assert h.toasts()[-1] == "Blocked"  # TV is off
    h.now = datetime(2026, 12, 3, 16, 0, tzinfo=TZ)
    await h.press("p:schedule")
    assert h.toasts()[-1] == "By schedule: allowed until 20:00"
    await h.press("p:for:30")
    assert "then by schedule" in h.session.of(EditMessageText)[-1].text


async def test_pairing_dialog(tmp_path: Path, world: FakeTv) -> None:
    h = Harness(tmp_path, world, paired=False)
    world.on = True
    await h.send("/start")
    assert "not connected" in h.session.of(SendMessage)[0].text

    await h.press("pair:start")
    assert "Continue?" in h.sent_texts()[-1]
    await h.press("pair:yes")
    assert h.service.tv_status is TvStatus.PAIRING
    assert "e.g. <code>A1B2C3</code>" in h.sent_texts()[-1]

    await h.send("12 34")
    assert "must be 6 characters" in h.sent_texts()[-1]
    await h.send("123456")
    assert "Wrong code" in h.sent_texts()[-1]
    await h.send("ab cd ef")
    assert h.service.tv_status is TvStatus.UNREACHABLE  # paired; connection loop not running here
    assert h.service.state.tv_paired


async def test_pairing_unreachable_and_timeout(tmp_path: Path, world: FakeTv, monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(tmp_path, world, paired=False)
    await h.send("/start")
    await h.press("pair:start")
    await h.press("pair:yes")
    assert "Could not reach the TV" in h.sent_texts()[-1]
    assert h.service.tv_status is TvStatus.NOT_PAIRED

    monkeypatch.setattr(bot_module, "PAIRING_CODE_TIMEOUT", 0.05)
    world.on = True
    await h.press("pair:start")
    await h.press("pair:yes")
    await asyncio.sleep(0.2)
    assert "no code was entered within 3 minutes" in h.sent_texts()[-1]
    assert h.service.tv_status is TvStatus.NOT_PAIRED
