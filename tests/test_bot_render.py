"""Rendering and translation checks for the Telegram panel (no network)."""

from __future__ import annotations

import json
import re
from datetime import datetime, time
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tv_parental_control.bot import ControlBot
from tv_parental_control.config import SUPPORTED_LANGUAGES, load_config
from tv_parental_control.i18n import Texts
from tv_parental_control.schedule import TimeWindow
from tv_parental_control.service import Service
from tv_parental_control.state import StateStore

TZ = ZoneInfo("Europe/Berlin")
SRC = Path(__file__).resolve().parents[1] / "src" / "tv_parental_control"


def _locale(language: str) -> dict[str, str]:
    path = resources.files("tv_parental_control").joinpath("locales", f"{language}.json")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("language", SUPPORTED_LANGUAGES)
def test_locales_have_the_same_keys_and_placeholders(language: str) -> None:
    english = _locale("en")
    other = _locale(language)
    assert set(other) == set(english)
    for key, text in english.items():
        assert set(re.findall(r"\{(\w+)\}", other[key])) == set(re.findall(r"\{(\w+)\}", text)), key


def test_all_used_keys_exist() -> None:
    english = _locale("en")
    prefixes = "cmd|panel|label|mode|schedule|next|when|tv|settings|btn|duration|toast|pair"
    used: set[str] = set()
    for path in SRC.glob("*.py"):
        used |= set(re.findall(rf'"((?:{prefixes})_[a-z_]+)"', path.read_text(encoding="utf-8")))
    dynamic = {f"mode_{r}" for r in ("allowed", "blocked", "schedule_allowed", "schedule_blocked")}
    dynamic |= {f"toast_blocked_{r}" for r in ("turned_off", "blocked", "failed")}
    dynamic |= {f"toast_schedule_{r}" for r in ("allowed", "allowed_all_day", "turned_off", "blocked", "failed")}
    dynamic |= {f"schedule_error_{c}" for c in ("unrecognized", "invalid_time", "same")}
    not_text_keys = {"schedule_allowed", "schedule_blocked", "tv_name", "tv_paired", "toast_blocked", "toast_schedule"}
    # ^ enum values, state fields and key prefixes
    assert len(used) > 40
    assert not (used | dynamic) - not_text_keys - set(english)


def make_bot(tmp_path: Path, language: str, now: datetime) -> ControlBot:
    config = load_config(
        {
            "TELEGRAM_BOT_TOKEN": "123456789:AAH-example-token-for-tests",
            "TELEGRAM_ALLOWED_USERS": "123456789",
            "TV_HOST": "192.168.1.50",
            "DATA_DIR": str(tmp_path),
            "LANGUAGE": language,
            "ALLOW_DURATIONS": "30m,1h,1h30m,2h",
        }
    )
    service = Service(config, StateStore(config.state_file), clock=lambda: now)
    return ControlBot(service, Texts(language))


async def _follow(bot: ControlBot) -> None:
    await bot.service.follow_schedule()


@pytest.mark.parametrize("language", SUPPORTED_LANGUAGES)
async def test_render_panels(tmp_path: Path, language: str) -> None:
    bot = make_bot(tmp_path, language, datetime(2026, 12, 3, 22, 0, tzinfo=TZ))
    text, markup = bot.render_main()
    assert "{" not in text
    assert len(markup.inline_keyboard) == 6  # refresh, allow/block, schedule, 3 + 1 durations, settings

    bot.service.set_window(0, TimeWindow(time(15), time(20)))
    bot.service.set_window(2, TimeWindow(time(21), time(22)))
    await _follow(bot)
    text, _ = bot.render_main()
    assert "15:00" in text
    for render in (bot.render_settings, bot.render_schedule, bot.render_remove):
        text, markup = render()
        assert "{" not in text
    _, markup = bot.render_schedule()
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == ["s:edit:0", "s:edit:1", "s:edit:2", "v:remove", "v:settings"]
    _, markup = bot.render_remove()
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == ["s:rm:0", "s:rm:2", "s:rm:all", "v:schedule"]


async def test_render_english_texts(tmp_path: Path) -> None:
    bot = make_bot(tmp_path, "en", datetime(2026, 12, 3, 22, 0, tzinfo=TZ))
    text, markup = bot.render_main()
    assert "🟢 Allowed always" in text
    assert "Next change" not in text
    bot.service.set_window(0, TimeWindow(time(15), time(20)))
    await _follow(bot)
    text, markup = bot.render_main()
    assert "🔴 By schedule: blocked until tomorrow 15:00" in text
    assert "tomorrow 15:00 → allowed" in text
    assert "not connected" in text
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "⏱ 1 h 30 min" in labels

    bot.service.allow_for(60)
    text, _ = bot.render_main()
    assert "🟢 Allowed until 23:00, then by schedule" in text
    assert "23:00 → blocked" in text

    await bot.service.block()
    bot.service.allow_for(60)
    text, _ = bot.render_main()
    assert "🟢 Allowed until 23:00, then blocked" in text

    _, markup = bot.render_schedule()
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert labels[:3] == ["✏️ Change schedule (1)", "➕ Set schedule (2)", "➕ Set schedule (3)"]
    _, markup = bot.render_remove()
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert labels == ["Remove (1) 15:00\u201320:00", "⬅️ Back"]  # no "Remove all" for one window


async def test_render_ukrainian_overnight(tmp_path: Path) -> None:
    bot = make_bot(tmp_path, "uk", datetime(2026, 12, 3, 21, 0, tzinfo=TZ))
    bot.service.set_window(0, TimeWindow(time(20), time(1)))
    await _follow(bot)
    text, _ = bot.render_main()
    assert "За розкладом: дозволено до завтра 01:00" in text
    assert "20:00\u201301:00 (до наступного дня)" in text
