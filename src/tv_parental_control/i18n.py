"""User-facing texts. One JSON file per language in ``locales/``; missing keys fall back to English."""

from __future__ import annotations

import json
from functools import cache
from importlib import resources

FALLBACK = "en"


@cache
def _load(language: str) -> dict[str, str]:
    path = resources.files(__package__).joinpath("locales", f"{language}.json")
    return json.loads(path.read_text(encoding="utf-8"))


class Texts:
    def __init__(self, language: str) -> None:
        self.language = language
        self._texts = _load(language)
        self._fallback = _load(FALLBACK)

    def __call__(self, key: str, **kwargs: object) -> str:
        template = self._texts.get(key) or self._fallback[key]
        return template.format(**kwargs) if kwargs else template

    def duration(self, minutes: int) -> str:
        hours, mins = divmod(minutes, 60)
        if hours and mins:
            return self("duration_hm", h=hours, m=mins)
        if hours:
            return self("duration_h", h=hours)
        return self("duration_m", m=mins)
