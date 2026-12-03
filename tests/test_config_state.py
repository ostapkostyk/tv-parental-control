from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tv_parental_control.config import ConfigError, load_config, parse_duration
from tv_parental_control.policy import Mode
from tv_parental_control.schedule import TimeWindow
from tv_parental_control.state import State, StateStore

BASE_ENV = {
    "TELEGRAM_BOT_TOKEN": "123456789:AAH-example-token",
    "TELEGRAM_ALLOWED_USERS": "123456789, 987654321",
    "TV_HOST": "192.168.1.50",
}


def test_minimal_config_defaults() -> None:
    config = load_config(BASE_ENV)
    assert config.allowed_users == {123456789, 987654321}
    assert config.language == "en"
    assert config.timezone == ZoneInfo("Europe/Berlin")
    assert config.allow_durations == (30, 60, 120)
    assert config.certfile == Path("data/cert.pem")


@pytest.mark.parametrize("missing", ["TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USERS", "TV_HOST"])
def test_required(missing: str) -> None:
    env = {k: v for k, v in BASE_ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        load_config(env)


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"LANGUAGE": "fr"}, "LANGUAGE"),
        ({"TIMEZONE": "Mars/Base"}, "TIMEZONE"),
        ({"TELEGRAM_ALLOWED_USERS": "abc"}, "TELEGRAM_ALLOWED_USERS"),
        ({"ALLOW_DURATIONS": "10x"}, "duration"),
        ({"CONNECT_TIMEOUT": "-1"}, "CONNECT_TIMEOUT"),
    ],
)
def test_invalid(override: dict[str, str], match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        load_config({**BASE_ENV, **override})


@pytest.mark.parametrize(("text", "minutes"), [("30m", 30), ("1h", 60), ("1h30m", 90), ("90", 90), (" 2H ", 120)])
def test_parse_duration(text: str, minutes: int) -> None:
    assert parse_duration(text) == minutes


def test_state_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.load().policy.mode is Mode.SCHEDULE

    state = State()
    state.policy.mode = Mode.TEMPORARY
    state.policy.temp_until = datetime(2026, 12, 3, 21, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    state.policy.schedule = TimeWindow(time(20), time(1))
    state.panels = {123456789: 42}
    store.save(state)

    loaded = store.load()
    assert loaded.policy == state.policy
    assert loaded.panels == {123456789: 42}


def test_corrupt_state_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    assert StateStore(path).load().policy.mode is Mode.SCHEDULE
