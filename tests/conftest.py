"""Shared by every level. The Home Assistant test plugin is loaded here because pytest only accepts
pytest_plugins in the top-level conftest; it also limits sockets to 127.0.0.1 in every test."""

pytest_plugins = "pytest_homeassistant_custom_component"
