"""Shared fixtures.

The protocol tests run with plain pytest. The integration tests need
``pytest-homeassistant-custom-component`` (see requirements_test.txt).
"""

from __future__ import annotations

import contextlib

import pytest

try:
    import pytest_homeassistant_custom_component  # noqa: F401
except ImportError:  # plain pytest: only run the protocol tests
    collect_ignore = ["test_integration.py"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request: pytest.FixtureRequest) -> None:
    """Enable loading custom_components when the HA test plugin is present."""
    with contextlib.suppress(pytest.FixtureLookupError):
        request.getfixturevalue("enable_custom_integrations")
