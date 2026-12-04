"""Configuration loaded from environment variables (usually from a .env file)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SUPPORTED_LANGUAGES = ("en", "uk", "de", "es", "fr", "pt-BR", "it", "pl", "nl", "ro", "el")
_LANGUAGES_BY_LOWER = {code.lower(): code for code in SUPPORTED_LANGUAGES}

_DURATION_RE = re.compile(r"^(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?$")


class ConfigError(ValueError):
    """Raised when the configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    bot_token: str
    allowed_users: frozenset[int]
    tv_host: str
    language: str = "en"
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Berlin"))
    allow_durations: tuple[int, ...] = (30, 60, 120)  # minutes
    data_dir: Path = Path("data")
    connect_timeout: float = 3.0
    retry_interval: float = 2.0
    log_level: str = "INFO"

    @property
    def certfile(self) -> Path:
        return self.data_dir / "cert.pem"

    @property
    def keyfile(self) -> Path:
        return self.data_dir / "key.pem"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"


def parse_duration(text: str) -> int:
    """Parse a duration like ``30m``, ``1h``, ``1h30m`` or ``90`` (minutes) into minutes."""
    value = text.strip().lower().replace(" ", "")
    if value.isdigit():
        minutes = int(value)
    else:
        match = _DURATION_RE.match(value)
        if not value or not match:
            raise ConfigError(f"Invalid duration: {text!r} (examples: 30m, 1h, 1h30m)")
        minutes = int(match.group("h") or 0) * 60 + int(match.group("m") or 0)
    if minutes <= 0:
        raise ConfigError(f"Duration must be positive: {text!r}")
    return minutes


def parse_durations(text: str) -> tuple[int, ...]:
    items = [item for item in text.split(",") if item.strip()]
    if not items:
        raise ConfigError("ALLOW_DURATIONS must contain at least one duration")
    durations = tuple(parse_duration(item) for item in items)
    if len(durations) > 6:
        raise ConfigError("ALLOW_DURATIONS supports at most 6 durations")
    return durations


def _required(env: dict[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is required (see .env.example)")
    return value


def _positive_float(env: dict[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {raw!r}")
    return value


def load_config(env: dict[str, str] | None = None) -> Config:
    """Build a :class:`Config` from ``env`` (defaults to ``os.environ``)."""
    env = dict(os.environ if env is None else env)

    token = _required(env, "TELEGRAM_BOT_TOKEN")

    users_raw = _required(env, "TELEGRAM_ALLOWED_USERS")
    try:
        users = frozenset(int(item.strip()) for item in users_raw.split(",") if item.strip())
    except ValueError as exc:
        raise ConfigError("TELEGRAM_ALLOWED_USERS must be a comma-separated list of numeric user IDs") from exc
    if not users:
        raise ConfigError("TELEGRAM_ALLOWED_USERS must contain at least one user ID")

    host = _required(env, "TV_HOST")

    language_raw = env.get("LANGUAGE", "").strip() or "en"
    language = _LANGUAGES_BY_LOWER.get(language_raw.lower().replace("_", "-"))
    if language is None:
        raise ConfigError(f"LANGUAGE must be one of {', '.join(SUPPORTED_LANGUAGES)}, got {language_raw!r}")

    tz_name = env.get("TIMEZONE", "").strip() or "Europe/Berlin"
    try:
        timezone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"Unknown TIMEZONE: {tz_name!r} (example: Europe/Berlin)") from exc

    durations_raw = env.get("ALLOW_DURATIONS", "").strip() or "30m,1h,2h"

    return Config(
        bot_token=token,
        allowed_users=users,
        tv_host=host,
        language=language,
        timezone=timezone,
        allow_durations=parse_durations(durations_raw),
        data_dir=Path(env.get("DATA_DIR", "").strip() or "data"),
        connect_timeout=_positive_float(env, "CONNECT_TIMEOUT", 3.0),
        retry_interval=_positive_float(env, "RETRY_INTERVAL", 2.0),
        log_level=(env.get("LOG_LEVEL", "").strip() or "INFO").upper(),
    )
