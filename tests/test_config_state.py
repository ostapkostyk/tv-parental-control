from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tv_parental_control.config import ConfigError, load_config, parse_duration
from tv_parental_control.policy import Mode
from tv_parental_control.schedule import Schedule, TimeWindow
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
        ({"LANGUAGE": "xx"}, "LANGUAGE"),
        ({"TIMEZONE": "Mars/Base"}, "TIMEZONE"),
        ({"TELEGRAM_ALLOWED_USERS": "abc"}, "TELEGRAM_ALLOWED_USERS"),
        ({"ALLOW_DURATIONS": "10x"}, "duration"),
        ({"CONNECT_TIMEOUT": "-1"}, "CONNECT_TIMEOUT"),
    ],
)
def test_invalid(override: dict[str, str], match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        load_config({**BASE_ENV, **override})


@pytest.mark.parametrize(
    ("raw", "language"), [("pt-BR", "pt-BR"), ("pt-br", "pt-BR"), ("PT_BR", "pt-BR"), ("FR", "fr")]
)
def test_language_codes_are_case_insensitive(raw: str, language: str) -> None:
    assert load_config({**BASE_ENV, "LANGUAGE": raw}).language == language


@pytest.mark.parametrize(("text", "minutes"), [("30m", 30), ("1h", 60), ("1h30m", 90), ("90", 90), (" 2H ", 120)])
def test_parse_duration(text: str, minutes: int) -> None:
    assert parse_duration(text) == minutes


def test_state_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.load().policy.mode is Mode.ALLOWED

    state = State()
    state.policy.schedule = Schedule((TimeWindow(time(20), time(1)), None, TimeWindow(time(7), time(8))))
    state.policy.mode = Mode.TEMPORARY
    state.policy.temp_until = datetime(2026, 12, 3, 21, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    state.policy.temp_from_schedule = True
    state.panels = {123456789: 42}
    store.save(state)

    loaded = store.load()
    assert loaded.policy == state.policy
    assert loaded.panels == {123456789: 42}


@pytest.mark.parametrize(
    ("old", "mode", "from_schedule"),
    [
        ({"mode": "always", "schedule": {"start": "15:00", "end": "20:00"}}, Mode.ALLOWED, False),
        ({"mode": "schedule", "schedule": None}, Mode.ALLOWED, False),
        ({"mode": "schedule", "schedule": {"start": "15:00", "end": "20:00"}}, Mode.SCHEDULE, False),
        (
            {
                "mode": "temporary",
                "temp_until": "2026-12-03T21:00:00+01:00",
                "schedule": {"start": "15:00", "end": "20:00"},
            },
            Mode.TEMPORARY,
            True,
        ),
    ],
)
def test_migrates_version_1_state(old: dict[str, object], mode: Mode, from_schedule: bool) -> None:
    state = State.from_dict(old)
    assert state.policy.mode is mode
    assert state.policy.temp_from_schedule is from_schedule
    if old["schedule"]:
        assert state.policy.schedule.slots[0] == TimeWindow(time(15), time(20))


def test_corrupt_state_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    assert StateStore(path).load().policy.mode is Mode.ALLOWED
