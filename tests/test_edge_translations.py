"""Edge-кейсы переводов (QA S8): ru/en совпадают со strings.json, ключи ошибок есть."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from custom_components.tracker_ru.heartbeat import PingResult

COMPONENT = Path(__file__).parent.parent / "custom_components" / "tracker_ru"


def _load(name: str) -> dict:
    return json.loads((COMPONENT / name).read_text(encoding="utf-8"))


def _keys(tree: dict, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in tree.items():
        path = f"{prefix}{key}"
        keys.add(path)
        if isinstance(value, dict):
            keys |= _keys(value, f"{path}.")
    return keys


def _placeholders(tree: dict, prefix: str = "") -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            result |= _placeholders(value, f"{path}.")
        elif isinstance(value, str):
            result[path] = set(re.findall(r"\{(\w+)\}", value))
    return result


@pytest.mark.parametrize("language", ["en", "ru"])
def test_translation_matches_strings(language: str) -> None:
    """Набор ключей и плейсхолдеров перевода совпадает со strings.json."""
    strings = _load("strings.json")
    translation = _load(f"translations/{language}.json")
    assert _keys(translation) == _keys(strings)
    assert _placeholders(translation) == _placeholders(strings)


def test_every_ping_result_has_service_error() -> None:
    """Сервис ping поднимает `ping_<result>` — перевод есть для каждого исхода."""
    exceptions = _load("strings.json")["exceptions"]
    for result in PingResult:
        if result is not PingResult.OK:
            assert f"ping_{result}" in exceptions


def test_translation_keys_used_in_code_exist() -> None:
    """Каждый literal translation_key/ключ ошибки из кода есть в strings.json."""
    strings = _load("strings.json")
    known = (
        set(strings["exceptions"])
        | set(strings["config"]["error"])
        | set(strings["config"]["abort"])
        | set(strings["issues"])
        | {key for platform in strings["entity"].values() for key in platform}
    )
    pattern = re.compile(
        r"(?:translation_key=|_validation_error\(|async_abort\(reason=|"
        r"errors\[[^\]]+\] = )\"(\w+)\""
    )
    used: set[str] = set()
    for path in COMPONENT.glob("*.py"):
        used |= set(pattern.findall(path.read_text(encoding="utf-8")))
    assert used, "регулярка ничего не нашла — проверить шаблон"
    assert used <= known, used - known
