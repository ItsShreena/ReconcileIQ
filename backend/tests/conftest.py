"""Pytest configuration installing fail-closed test database guards before test imports."""
from __future__ import annotations

import os
import sys

_TESTS_DIR = os.path.dirname(__file__)
_BACKEND_DIR = os.path.abspath(os.path.join(_TESTS_DIR, ".."))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)


def pytest_configure(config) -> None:  # noqa: ARG001
    from tests._db_guard import (
        TestDatabaseSafetyError,
        activate_isolated_test_db_env,
        install_engine_safety_hook,
    )

    install_engine_safety_hook()
    if (os.getenv("TEST_DATABASE_URL") or "").strip():
        try:
            activate_isolated_test_db_env()
        except TestDatabaseSafetyError:
            # Fail closed when any DB/migration test or get_engine() is actually invoked.
            pass
