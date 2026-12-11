"""Shared fixtures for the plugin test suite."""

from __future__ import annotations

import pytest
from tests.helpers import create_ctfd, destroy_ctfd


@pytest.fixture()
def app():
    """A CTFd application with plugins enabled and a fresh database."""
    application = create_ctfd(enable_plugins=True)
    try:
        yield application
    finally:
        destroy_ctfd(application)
