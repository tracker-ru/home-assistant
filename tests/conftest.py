"""Общие фикстуры тестов."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Разрешить загрузку custom_components во всех тестах."""
    return
