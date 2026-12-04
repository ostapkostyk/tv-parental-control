"""Telegram bot: one pinned control panel per chat that is edited in place."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from androidtvremote2 import CannotConnect, ConnectionClosed, InvalidAuth

from .i18n import Texts
from .policy import Decision, Reason
from .schedule import SLOT_COUNT, Schedule, ScheduleParseError, TimeWindow, format_time, parse_window
from .service import Service, SwitchResult
from .tv import EnforceResult, TvStatus

LOGGER = logging.getLogger(__name__)

PAIRING_CODE_TIMEOUT = 180  # seconds
_PAIRING_CODE_RE = re.compile(r"^[0-9A-F]{6}$")

VIEW_MAIN = "main"
VIEW_SETTINGS = "settings"
VIEW_SCHEDULE = "schedule"
VIEW_REMOVE = "remove"

# Where a schedule window dialog was started from
ORIGIN_SETTINGS = "settings"
ORIGIN_FOLLOW = "follow"  # "By schedule" pressed while the schedule is empty


class ScheduleInput(StatesGroup):
    waiting = State()


class PairingInput(StatesGroup):
    confirm = State()
    code = State()


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


class ControlBot:
    def __init__(self, service: Service, texts: Texts) -> None:
        self.service = service
        self.t = texts
        config = service.config
        self.bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher(storage=MemoryStorage())
        self._views: dict[int, str] = {}
        self._update_lock = asyncio.Lock()
        self._pairing_timeouts: dict[int, asyncio.Task[None]] = {}
        self._alerts: dict[int, list[int]] = {}
        self._register(config.allowed_users)

    # ================================================================ setup

    def _register(self, allowed: frozenset[int]) -> None:
        # Telegram's "pinned a message" service notices come from the bot itself.
        self.dp.message.register(self._on_pinned_notice, F.pinned_message, F.chat.id.in_(allowed))

        router = Router(name="owners")
        # Anyone not in TELEGRAM_ALLOWED_USERS is ignored silently.
        router.message.filter(F.from_user.id.in_(allowed))
        router.callback_query.filter(F.from_user.id.in_(allowed))

        router.message.register(self._on_menu, CommandStart())
        router.message.register(self._on_menu, Command("menu"))
        router.message.register(self._on_schedule_text, ScheduleInput.waiting)
        router.message.register(self._on_pairing_code, PairingInput.code)
        router.message.register(self._on_stray_message, PairingInput.confirm)

        cb = router.callback_query
        cb.register(self._cb_refresh, F.data == "p:refresh")
        cb.register(self._cb_allow, F.data == "p:allow")
        cb.register(self._cb_block, F.data == "p:block")
        cb.register(self._cb_follow, F.data == "p:schedule")
        cb.register(self._cb_allow_for, F.data.startswith("p:for:"))
        cb.register(self._cb_view, F.data.startswith("v:"))
        cb.register(self._cb_window_edit, F.data.startswith("s:edit:"))
        cb.register(self._cb_window_remove, F.data.startswith("s:rm:"))
        cb.register(self._cb_window_save, F.data == "s:save", ScheduleInput.waiting)
        cb.register(self._cb_pair_start, F.data == "pair:start")
        cb.register(self._cb_pair_yes, F.data == "pair:yes", PairingInput.confirm)
        cb.register(self._cb_cancel, F.data == "in:cancel")
        cb.register(self._cb_dismiss, F.data == "dismiss")
        cb.register(self._cb_expired)  # buttons of a finished dialog
        self.dp.include_router(router)

    async def run(self) -> None:
        self.service.on_update = self.update_panels
        self.service.on_pairing_lost = self._alert_pairing_lost
        await self.bot.set_my_commands([BotCommand(command="menu", description=self.t("cmd_menu"))])
        service_task = asyncio.create_task(self.service.run(), name="service")
        try:
            await self.dp.start_polling(self.bot, handle_signals=False)
        finally:
            service_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await service_task
            await self.bot.session.close()

    # ============================================================ rendering

    def _when(self, moment: datetime) -> str:
        local = moment.astimezone(self.service.config.timezone)
        today = self.service.now().date()
        clock = format_time(local)
        if local.date() == today:
            return self.t("when_today", time=clock)
        if local.date() == today + timedelta(days=1):
            return self.t("when_tomorrow", time=clock)
        return self.t("when_date", date=local.strftime(self.t("date_format")), time=clock)

    def _window_text(self, window: TimeWindow) -> str:
        if window.crosses_midnight:
            return self.t("window_overnight", window=window.format())
        return window.format()

    def _schedule_text(self, schedule: Schedule) -> str:
        if schedule.is_empty:
            return self.t("schedule_none")
        return ", ".join(self._window_text(w) for w in schedule.windows)

    def _slots_lines(self, schedule: Schedule) -> list[str]:
        return [
            f"({i + 1}) {self._window_text(w) if w else self.t('slot_empty')}" for i, w in enumerate(schedule.slots)
        ]

    def _mode_text(self, decision: Decision) -> str:
        until = self._when(decision.until) if decision.until else ""
        if decision.reason is Reason.TEMPORARY:
            key = "mode_temporary_schedule" if decision.then_schedule else "mode_temporary_blocked"
        elif decision.reason is Reason.SCHEDULE_ALLOWED and decision.until is None:
            key = "mode_schedule_allowed_all_day"
        else:
            key = f"mode_{decision.reason.value}"
        return self.t(key, until=until)

    def _tv_text(self) -> str:
        status = self.service.tv_status
        return self.t(
            {
                TvStatus.ON: "tv_on",
                TvStatus.OFF: "tv_off",
                TvStatus.UNREACHABLE: "tv_unreachable",
                TvStatus.NOT_PAIRED: "tv_not_paired",
                TvStatus.PAIRING_LOST: "tv_pairing_lost",
                TvStatus.PAIRING: "tv_pairing",
            }[status]
        )

    def render_main(self) -> tuple[str, InlineKeyboardMarkup]:
        decision = self.service.decision()
        lines = [
            self.t("panel_title"),
            "",
            f"<b>{self.t('label_mode')}:</b> {self._mode_text(decision)}",
            f"<b>{self.t('label_schedule')}:</b> {self._schedule_text(self.service.schedule)}",
        ]
        if decision.until is not None:
            key = "next_allowed" if decision.then_allowed else "next_blocked"
            lines.append(f"<b>{self.t('label_next')}:</b> {self.t(key, when=self._when(decision.until))}")
        lines.append(f"<b>{self.t('label_tv')}:</b> {self._tv_text()}")

        durations = [
            _button(self.t("btn_allow_for", duration=self.t.duration(m)), f"p:for:{m}")
            for m in self.service.config.allow_durations
        ]
        rows = [
            [_button(self.t("btn_refresh"), "p:refresh")],
            [_button(self.t("btn_allow"), "p:allow"), _button(self.t("btn_block"), "p:block")],
            [_button(self.t("btn_follow_schedule"), "p:schedule")],
            *[durations[i : i + 3] for i in range(0, len(durations), 3)],
            [_button(self.t("btn_settings"), "v:settings")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def render_settings(self) -> tuple[str, InlineKeyboardMarkup]:
        status = self.service.tv_status
        if status in (TvStatus.ON, TvStatus.OFF, TvStatus.UNREACHABLE):
            name = self.service.tv_name
            tv = self.t("settings_tv_paired_name", name=html.escape(name)) if name else self.t("settings_tv_paired")
        else:
            tv = self._tv_text()
        lines = [
            self.t("settings_title"),
            "",
            f"<b>{self.t('label_schedule')}:</b> {self._schedule_text(self.service.schedule)}",
            f"<b>{self.t('label_tv')}:</b> {tv}",
        ]
        rows = [
            [_button(self.t("btn_schedule"), "v:schedule")],
            [_button(self.t("btn_pair"), "pair:start")],
            [_button(self.t("btn_back"), "v:main")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def render_schedule(self) -> tuple[str, InlineKeyboardMarkup]:
        schedule = self.service.schedule
        lines = [self.t("schedule_title"), self.t("schedule_explain"), "", *self._slots_lines(schedule)]
        rows = [
            [_button(self.t("btn_window_change" if w else "btn_window_set", n=i + 1), f"s:edit:{i}")]
            for i, w in enumerate(schedule.slots)
        ]
        if not schedule.is_empty:
            rows.append([_button(self.t("btn_schedule_remove"), "v:remove")])
        rows.append([_button(self.t("btn_back"), "v:settings")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def render_remove(self) -> tuple[str, InlineKeyboardMarkup]:
        schedule = self.service.schedule
        if schedule.is_empty:
            return self.render_schedule()
        rows = [
            [_button(self.t("btn_window_remove", n=i + 1, window=self._window_text(w)), f"s:rm:{i}")]
            for i, w in enumerate(schedule.slots)
            if w is not None
        ]
        if len(schedule.windows) >= 2:
            rows.append([_button(self.t("btn_window_remove_all"), "s:rm:all")])
        rows.append([_button(self.t("btn_back"), "v:schedule")])
        return self.t("remove_title"), InlineKeyboardMarkup(inline_keyboard=rows)

    def render(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        view = self._views.get(chat_id, VIEW_MAIN)
        if view == VIEW_SETTINGS:
            return self.render_settings()
        if view == VIEW_SCHEDULE:
            return self.render_schedule()
        if view == VIEW_REMOVE:
            return self.render_remove()
        return self.render_main()

    # =============================================================== panels

    async def show_panel(self, chat_id: int) -> None:
        """Send a fresh panel, pin it and remove the previous one."""
        self._views[chat_id] = VIEW_MAIN
        text, markup = self.render(chat_id)
        message = await self.bot.send_message(chat_id, text, reply_markup=markup)
        old = self.service.state.panels.get(chat_id)
        self.service.set_panel(chat_id, message.message_id)
        with contextlib.suppress(TelegramAPIError):
            await self.bot.pin_chat_message(chat_id, message.message_id, disable_notification=True)
        if old is not None and old != message.message_id:
            with contextlib.suppress(TelegramAPIError):
                await self.bot.unpin_chat_message(chat_id, message_id=old)
            try:
                await self.bot.delete_message(chat_id, old)
            except TelegramAPIError:
                # Too old to delete: at least remove its buttons.
                with contextlib.suppress(TelegramAPIError):
                    await self.bot.edit_message_reply_markup(chat_id=chat_id, message_id=old, reply_markup=None)

    async def update_panels(self) -> None:
        async with self._update_lock:
            for chat_id, message_id in list(self.service.state.panels.items()):
                await self._edit_panel(chat_id, message_id)

    async def _edit_panel(self, chat_id: int, message_id: int) -> None:
        text, markup = self.render(chat_id)
        try:
            await self.bot.edit_message_text(text=text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
        except TelegramBadRequest as exc:
            if "not modified" in exc.message:
                return
            if "not found" in exc.message or "can't be edited" in exc.message:
                self.service.drop_panel(chat_id)
                return
            LOGGER.warning("Cannot update panel in chat %s: %s", chat_id, exc.message)
        except TelegramForbiddenError:
            self.service.drop_panel(chat_id)

    async def _refresh_from(self, callback: CallbackQuery) -> None:
        """Re-render the panel the button was pressed on, then the pinned panels."""
        message = callback.message
        if isinstance(message, Message) and self.service.state.panels.get(message.chat.id) != message.message_id:
            await self._edit_panel(message.chat.id, message.message_id)
        await self.update_panels()

    # ======================================================= input dialogs

    async def _track(self, state: FSMContext, *message_ids: int) -> None:
        data = await state.get_data()
        await state.update_data(msgs=[*data.get("msgs", []), *message_ids])

    async def _finish_dialog(self, chat_id: int, state: FSMContext) -> None:
        """Delete all intermediate messages of the current dialog and reset it."""
        if await state.get_state() in (PairingInput.code.state, PairingInput.confirm.state):
            self.service.tv.cancel_pairing()
        task = self._pairing_timeouts.pop(chat_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        data = await state.get_data()
        await state.clear()
        for message_id in data.get("msgs", []):
            with contextlib.suppress(TelegramAPIError):
                await self.bot.delete_message(chat_id, message_id)

    async def _send_tracked(
        self, state: FSMContext, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None
    ) -> Message:
        message = await self.bot.send_message(chat_id, text, reply_markup=markup)
        await self._track(state, message.message_id)
        return message

    async def _send_dismissible(self, chat_id: int, text: str) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[_button(self.t("btn_ok"), "dismiss")]])
        await self.bot.send_message(chat_id, text, reply_markup=markup)

    def _cancel_markup(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[[_button(self.t("btn_cancel"), "in:cancel")]])

    # ============================================================= handlers

    async def _on_pinned_notice(self, message: Message) -> None:
        with contextlib.suppress(TelegramAPIError):
            await message.delete()

    async def _on_menu(self, message: Message, state: FSMContext) -> None:
        await self._finish_dialog(message.chat.id, state)
        with contextlib.suppress(TelegramAPIError):
            await message.delete()
        await self.show_panel(message.chat.id)

    async def _on_stray_message(self, message: Message, state: FSMContext) -> None:
        await self._track(state, message.message_id)

    async def _cb_refresh(self, callback: CallbackQuery) -> None:
        await self._refresh_from(callback)
        await callback.answer(self.t("toast_refreshed"))

    async def _cb_allow(self, callback: CallbackQuery) -> None:
        self.service.allow_always()
        await callback.answer(self.t("toast_allowed_always"))
        await self._refresh_from(callback)

    async def _cb_allow_for(self, callback: CallbackQuery) -> None:
        assert callback.data is not None
        minutes = int(callback.data.rsplit(":", 1)[1])
        decision = self.service.allow_for(minutes)
        until = self._when(decision.until) if decision.until else ""
        await callback.answer(self.t("toast_allowed_until", until=until))
        await self._refresh_from(callback)

    async def _cb_block(self, callback: CallbackQuery) -> None:
        result = await self.service.block()
        await self._answer_switch(callback, result, prefix="toast_blocked")
        await self._refresh_from(callback)

    async def _cb_follow(self, callback: CallbackQuery, state: FSMContext) -> None:
        if self.service.schedule.is_empty:
            # Nothing to follow yet: ask for window 1 first; cancelling changes nothing.
            await self._start_window_dialog(callback, state, 0, ORIGIN_FOLLOW)
            return
        result = await self.service.follow_schedule()
        await self._answer_switch(callback, result, prefix="toast_schedule")
        await self._refresh_from(callback)

    async def _answer_switch(self, callback: CallbackQuery, result: SwitchResult, *, prefix: str) -> None:
        decision = result.decision
        until = self._when(decision.until) if decision.until else ""
        if result.enforce is None:  # allowed now (only possible for the schedule)
            key = f"{prefix}_allowed" if until else f"{prefix}_allowed_all_day"
        else:
            key = {
                EnforceResult.TURNED_OFF: f"{prefix}_turned_off",
                EnforceResult.ALREADY_OFF: f"{prefix}_blocked",
                EnforceResult.FAILED: f"{prefix}_failed",
            }[result.enforce]
        await callback.answer(self.t(key, until=until), show_alert=result.enforce is EnforceResult.FAILED)

    async def _cb_view(self, callback: CallbackQuery) -> None:
        assert callback.data is not None
        view = callback.data.split(":", 1)[1]
        message = callback.message
        if isinstance(message, Message) and view in (VIEW_MAIN, VIEW_SETTINGS, VIEW_SCHEDULE, VIEW_REMOVE):
            self._views[message.chat.id] = view
            await self._edit_panel(message.chat.id, message.message_id)
        await callback.answer()

    # ------------------------------------------------------------ schedule

    async def _cb_window_edit(self, callback: CallbackQuery, state: FSMContext) -> None:
        assert callback.data is not None
        index = int(callback.data.rsplit(":", 1)[1])
        if 0 <= index < SLOT_COUNT:
            await self._start_window_dialog(callback, state, index, ORIGIN_SETTINGS)
        else:
            await callback.answer()

    async def _start_window_dialog(self, callback: CallbackQuery, state: FSMContext, index: int, origin: str) -> None:
        chat_id = callback.from_user.id
        await self._finish_dialog(chat_id, state)
        await state.set_state(ScheduleInput.waiting)
        await state.update_data(slot=index, origin=origin)
        prompt = self.t(
            "window_prompt",
            n=index + 1,
            total=SLOT_COUNT,
            explain=self.t("schedule_explain_merge"),
            slots=" · ".join(self._slots_lines(self.service.schedule)),
        )
        await self._send_tracked(state, chat_id, prompt, self._cancel_markup())
        await callback.answer()

    async def _on_schedule_text(self, message: Message, state: FSMContext) -> None:
        await self._track(state, message.message_id)
        data = await state.get_data()
        try:
            window = parse_window(message.text or "")
        except ScheduleParseError as exc:
            error = self.t(f"schedule_error_{exc.code}", token=html.escape(exc.detail))
            await self._send_tracked(
                state, message.chat.id, f"{error}\n{self.t('schedule_error_hint')}", self._cancel_markup()
            )
            return
        await state.update_data(window=window.to_dict())
        key = "window_confirm_overnight" if window.crosses_midnight else "window_confirm"
        text = self.t(key, n=data.get("slot", 0) + 1, start=format_time(window.start), end=format_time(window.end))
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[_button(self.t("btn_save"), "s:save"), _button(self.t("btn_cancel"), "in:cancel")]]
        )
        await self._send_tracked(state, message.chat.id, text, markup)

    async def _cb_window_save(self, callback: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        if "window" not in data:
            await callback.answer()
            return
        index = int(data.get("slot", 0))
        window = TimeWindow.from_dict(data["window"])
        chat_id = callback.from_user.id
        self.service.set_window(index, window)
        await self._finish_dialog(chat_id, state)
        if data.get("origin") == ORIGIN_FOLLOW:
            self._views[chat_id] = VIEW_MAIN
            result = await self.service.follow_schedule()
            await self._answer_switch(callback, result, prefix="toast_schedule")
        else:
            await callback.answer(self.t("toast_window_saved", n=index + 1, window=window.format()))
        await self.update_panels()

    async def _cb_window_remove(self, callback: CallbackQuery) -> None:
        assert callback.data is not None
        target = callback.data.rsplit(":", 1)[1]
        if target == "all":
            self.service.remove_window(None)
            toast = self.t("toast_schedule_removed")
        else:
            index = int(target)
            if not (0 <= index < SLOT_COUNT) or self.service.schedule.slots[index] is None:
                await callback.answer()
                await self._refresh_from(callback)
                return
            self.service.remove_window(index)
            toast = self.t("toast_window_removed", n=index + 1)
        message = callback.message
        if isinstance(message, Message):
            self._views[message.chat.id] = VIEW_SCHEDULE
        await callback.answer(toast)
        await self._refresh_from(callback)

    # ------------------------------------------------------------- pairing

    async def _cb_pair_start(self, callback: CallbackQuery, state: FSMContext) -> None:
        chat_id = callback.from_user.id
        if self.service.tv.pairing_active:
            await callback.answer(self.t("toast_pairing_busy"), show_alert=True)
            return
        await self._finish_dialog(chat_id, state)
        await state.set_state(PairingInput.confirm)
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[_button(self.t("btn_yes"), "pair:yes"), _button(self.t("btn_no"), "in:cancel")]]
        )
        await self._send_tracked(state, chat_id, self.t("pair_confirm"), markup)
        await callback.answer()

    async def _cb_pair_yes(self, callback: CallbackQuery, state: FSMContext) -> None:
        chat_id = callback.from_user.id
        if self.service.tv.pairing_active:
            await callback.answer(self.t("toast_pairing_busy"), show_alert=True)
            return
        await callback.answer()
        message = callback.message
        if isinstance(message, Message):
            with contextlib.suppress(TelegramAPIError):
                await message.edit_text(self.t("pair_connecting"))
        await self.update_panels()
        if not await self._start_pairing(chat_id, state):
            return
        await state.set_state(PairingInput.code)
        await self._send_tracked(state, chat_id, self.t("pair_prompt"), self._cancel_markup())
        self._pairing_timeouts[chat_id] = asyncio.create_task(self._pairing_timeout(chat_id))

    async def _start_pairing(self, chat_id: int, state: FSMContext) -> bool:
        try:
            await self.service.tv.start_pairing()
        except (CannotConnect, ConnectionClosed, OSError) as exc:
            LOGGER.info("Pairing could not start: %r", exc)
            await self._finish_dialog(chat_id, state)
            await self._send_dismissible(chat_id, self.t("pair_unreachable"))
            await self.update_panels()
            return False
        return True

    async def _on_pairing_code(self, message: Message, state: FSMContext) -> None:
        chat_id = message.chat.id
        await self._track(state, message.message_id)
        code = re.sub(r"\s", "", message.text or "").upper()
        if not _PAIRING_CODE_RE.match(code):
            await self._send_tracked(state, chat_id, self.t("pair_error_format"), self._cancel_markup())
            return
        try:
            await self.service.tv.finish_pairing(code)
        except InvalidAuth:
            await self._send_tracked(state, chat_id, self.t("pair_error_wrong"), self._cancel_markup())
            return
        except ConnectionClosed:
            if await self._start_pairing(chat_id, state):
                await self._send_tracked(state, chat_id, self.t("pair_restarted"), self._cancel_markup())
            return
        await self._finish_dialog(chat_id, state)
        await self._clear_alerts()
        await self.update_panels()

    async def _pairing_timeout(self, chat_id: int) -> None:
        await asyncio.sleep(PAIRING_CODE_TIMEOUT)
        state = self.dp.fsm.get_context(self.bot, chat_id=chat_id, user_id=chat_id)
        if await state.get_state() != PairingInput.code.state:
            return
        await self._finish_dialog(chat_id, state)
        await self._send_dismissible(chat_id, self.t("pair_timeout"))
        await self.update_panels()

    async def _alert_pairing_lost(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[_button(self.t("btn_pair"), "pair:start")]])
        for user_id in self.service.config.allowed_users:
            try:
                message = await self.bot.send_message(user_id, self.t("pair_lost_alert"), reply_markup=markup)
            except TelegramAPIError as exc:
                LOGGER.warning("Cannot notify user %s: %s", user_id, exc)
                continue
            self._alerts.setdefault(user_id, []).append(message.message_id)

    async def _clear_alerts(self) -> None:
        alerts, self._alerts = self._alerts, {}
        for chat_id, message_ids in alerts.items():
            for message_id in message_ids:
                with contextlib.suppress(TelegramAPIError):
                    await self.bot.delete_message(chat_id, message_id)

    # -------------------------------------------------------------- common

    async def _cb_cancel(self, callback: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        if data.get("origin") == ORIGIN_FOLLOW:
            self._views[callback.from_user.id] = VIEW_MAIN
        await self._finish_dialog(callback.from_user.id, state)
        if isinstance(callback.message, Message):  # e.g. a prompt left over from before a restart
            with contextlib.suppress(TelegramAPIError):
                await callback.message.delete()
        await callback.answer()
        await self.update_panels()

    async def _cb_dismiss(self, callback: CallbackQuery) -> None:
        if isinstance(callback.message, Message):
            with contextlib.suppress(TelegramAPIError):
                await callback.message.delete()
        await callback.answer()

    async def _cb_expired(self, callback: CallbackQuery) -> None:
        if isinstance(callback.message, Message):
            with contextlib.suppress(TelegramAPIError):
                await callback.message.delete()
        await callback.answer()
