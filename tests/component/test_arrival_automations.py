"""Execute the shipped Automation Editor examples with actual HA automation scripts."""

from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_mock_service

from .test_arrival_actions import CAMERA, setup_arrival

EXAMPLES = Path(__file__).parents[2] / "examples"


async def load_automation(hass, filename):
    config = yaml.safe_load((EXAMPLES / filename).read_text())
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()


@pytest.mark.parametrize("order", ["arrival_first", "camera_first"])
async def test_both_event_orders_unlock_once_per_individual_arrival(hass, aioclient_mock, freezer, order):
    hass.states.async_set(CAMERA, "off")
    hass.states.async_set("lock.front_door_bluetooth", "locked")
    hass.states.async_set("device_tracker.replace_with_your_phone", "home")
    hass.states.async_set("input_boolean.elevated_guest_access", "on")
    hass.states.async_set("input_boolean.standard_guest_access", "off")
    hass.states.async_set("input_boolean.guest_door_away_override", "off")
    hass.states.async_set("timer.elevated_guest_away_override", "idle")
    unlocks = async_mock_service(hass, "lock", "unlock")
    await load_automation(hass, "guest_arrival_unlock.yaml")

    async def camera_on():
        hass.states.async_set(CAMERA, "on")
        await hass.async_block_till_done()

    entry, _, _, _, _ = await setup_arrival(
        hass, aioclient_mock, freezer, before_arrival=camera_on if order == "camera_first" else None
    )
    if order == "arrival_first":
        await camera_on()
    await hass.async_block_till_done()
    assert len(unlocks) == 1
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=1))
    hass.states.async_set(CAMERA, "off")
    await hass.async_block_till_done()
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert len(unlocks) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("recovery", ["unknown", "unavailable"])
async def test_camera_recovery_is_not_a_detection(hass, aioclient_mock, freezer, recovery):
    hass.states.async_set(CAMERA, recovery)
    hass.states.async_set("lock.front_door_bluetooth", "locked")
    hass.states.async_set("device_tracker.replace_with_your_phone", "home")
    hass.states.async_set("input_boolean.elevated_guest_access", "on")
    hass.states.async_set("input_boolean.guest_door_away_override", "off")
    hass.states.async_set("timer.elevated_guest_away_override", "idle")
    unlocks = async_mock_service(hass, "lock", "unlock")
    await load_automation(hass, "guest_arrival_unlock.yaml")
    entry, _, _, _, _ = await setup_arrival(hass, aioclient_mock, freezer)
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert not unlocks
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_override_example_validates_and_fails_closed(hass):
    hass.states.async_set("input_boolean.guest_door_away_override", "off")
    hass.states.async_set("timer.elevated_guest_away_override", "idle")
    starts = async_mock_service(hass, "timer", "start")
    off = async_mock_service(hass, "input_boolean", "turn_off")
    cancel = async_mock_service(hass, "timer", "cancel")
    await load_automation(hass, "elevated_away_override.yaml")
    hass.states.async_set("input_boolean.guest_door_away_override", "on")
    await hass.async_block_till_done()
    assert len(starts) == 1 and starts[0].data["duration"] == "00:30:00"
    hass.states.async_set("timer.elevated_guest_away_override", "paused")
    await hass.async_block_till_done()
    assert len(off) == 1 and len(cancel) == 1


@pytest.mark.parametrize(
    ("level", "owner", "override", "enabled", "expected"),
    [
        ("standard", "home", "off", True, 1),
        ("standard", "home", "off", False, 0),
        ("standard", "not_home", "active", True, 0),
        ("elevated", "not_home", "active", True, 1),
        ("elevated", "not_home", "expired", True, 0),
        ("elevated", "not_home", "paused", True, 0),
        ("elevated", "not_home", "retroactive", True, 0),
        ("elevated", "not_home", "active", False, 0),
    ],
)
async def test_access_and_override_policy(hass, aioclient_mock, freezer, level, owner, override, enabled, expected):
    now = dt_util.utcnow()
    hass.states.async_set(CAMERA, "off")
    hass.states.async_set("lock.front_door_bluetooth", "locked")
    hass.states.async_set("device_tracker.replace_with_your_phone", owner)
    hass.states.async_set("input_boolean.elevated_guest_access", "on" if enabled else "off")
    hass.states.async_set("input_boolean.standard_guest_access", "on" if enabled else "off")
    hass.states.async_set(
        "input_boolean.guest_door_away_override", "on" if override in ["active", "expired", "paused"] else "off"
    )
    hass.states.async_set(
        "timer.elevated_guest_away_override",
        "paused" if override == "paused" else "active",
        {"finishes_at": (now + timedelta(seconds=200 if override == "expired" else 1800)).isoformat()},
    )
    unlocks = async_mock_service(hass, "lock", "unlock")
    await load_automation(hass, "guest_arrival_unlock.yaml")
    entry, _, _, _, _ = await setup_arrival(hass, aioclient_mock, freezer, level=level)
    if override == "retroactive":
        freezer.move_to(dt_util.utcnow() + timedelta(seconds=1))
        hass.states.async_set("input_boolean.guest_door_away_override", "on")
        hass.states.async_set("timer.elevated_guest_away_override", "idle")
        hass.states.async_set(
            "timer.elevated_guest_away_override",
            "active",
            {"finishes_at": (dt_util.utcnow() + timedelta(seconds=1800)).isoformat()},
        )
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert len(unlocks) == expected
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("level", "delay", "expected"),
    [
        ("elevated", 179, 1),
        ("elevated", 181, 0),
        ("standard", 29, 1),
        ("standard", 31, 0),
    ],
)
async def test_individual_windows(hass, aioclient_mock, freezer, level, delay, expected):
    hass.states.async_set(CAMERA, "off")
    hass.states.async_set("lock.front_door_bluetooth", "locked")
    hass.states.async_set("device_tracker.replace_with_your_phone", "home")
    hass.states.async_set("input_boolean.elevated_guest_access", "on")
    hass.states.async_set("input_boolean.standard_guest_access", "on")
    hass.states.async_set("input_boolean.guest_door_away_override", "off")
    hass.states.async_set("timer.elevated_guest_away_override", "idle")
    unlocks = async_mock_service(hass, "lock", "unlock")
    await load_automation(hass, "guest_arrival_unlock.yaml")
    entry, _, _, _, _ = await setup_arrival(hass, aioclient_mock, freezer, level=level)
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=delay))
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert len(unlocks) == expected
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unlock_failure_does_not_refund_claim(hass, aioclient_mock, freezer):
    from homeassistant.exceptions import HomeAssistantError

    from .test_arrival_actions import call

    hass.states.async_set(CAMERA, "off")
    hass.states.async_set("lock.front_door_bluetooth", "locked")
    hass.states.async_set("device_tracker.replace_with_your_phone", "home")
    hass.states.async_set("input_boolean.elevated_guest_access", "on")
    hass.states.async_set("input_boolean.guest_door_away_override", "off")
    hass.states.async_set("timer.elevated_guest_away_override", "idle")
    attempts = []

    async def fail(call):
        attempts.append(call)
        raise HomeAssistantError("Lock transport unavailable")

    hass.services.async_register("lock", "unlock", fail)
    await load_automation(hass, "guest_arrival_unlock.yaml")
    entry, _, _, _, _ = await setup_arrival(hass, aioclient_mock, freezer)
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert len(attempts) == 1
    assert not (await call(hass, "get_pending_arrivals", consumer_id="front_door"))["arrivals"]
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=1))
    hass.states.async_set(CAMERA, "off")
    await hass.async_block_till_done()
    hass.states.async_set(CAMERA, "on")
    await hass.async_block_till_done()
    assert len(attempts) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
