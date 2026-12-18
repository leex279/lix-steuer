"""Integration tests run against a test project: `uv run python scripts/testprojekt.py up`, then set STEUER_ENV."""

from __future__ import annotations

import os

import pytest

from steuer import settings as steuer_settings
from steuer.paperless import Paperless


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def settings() -> steuer_settings.Settings:
    if not os.environ.get("STEUER_ENV"):
        pytest.skip("STEUER_ENV is not set. Start a test project with scripts/testprojekt.py up.")
    loaded = steuer_settings.load()
    if not loaded["COMPOSE_PROJECT_NAME"].startswith("steuer-"):
        pytest.skip("STEUER_ENV does not belong to a test project (its name must start with steuer-).")
    return loaded


@pytest.fixture(scope="session")
def admin(settings) -> Paperless:
    url = settings.paperless_url
    return Paperless(url, Paperless.token(url, settings["ADMIN_USER"], settings["ADMIN_PASSWORD"], wait=120))
