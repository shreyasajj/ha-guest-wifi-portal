"""Failure paths and edge cases, in a real Home Assistant core with the portal's HTTP API mocked."""

from __future__ import annotations

import copy
import logging
from types import SimpleNamespace

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from custom_components.guest_wifi import async_migrate_entry
from custom_components.guest_wifi.api import PortalClient
from custom_components.guest_wifi.const import DOMAIN
from custom_components.guest_wifi.coordinator import GuestWifiCoordinator
from custom_components.guest_wifi.entity import track_new

from .test_home_assistant import RID, SNAPSHOT, URL, _entity, _setup

MAYA = "device_tracker.guest_portal_person_maya_chen"


def _calls(aioclient_mock, method: str, suffix: str) -> list:
    return [c for c in aioclient_mock.mock_calls if c[0] == method and str(c[1]).endswith(suffix)]


# ------------------------------------------------------------------ config flow
async def test_config_flow_cannot_connect_and_duplicate(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/status", status=500)
    form = {"url": URL, "token": "t", "verify_ssl": False}
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "cannot_connect"}
    hass.config_entries.flow.async_abort(result["flow_id"])

    MockConfigEntry(domain=DOMAIN, data=form, unique_id=URL).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**form, "url": URL + "/"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_options_flow_sets_the_notify_target_and_reloads(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, notify="")
    async_mock_service(hass, "notify", "mobile_app_other_phone")
    async_mock_service(hass, "notify", "persistent_notification")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    # Only the mobile app targets are suggested.
    assert result["description_placeholders"] == {"services": "notify.mobile_app_other_phone, notify.mobile_app_phone"}
    first = entry.runtime_data
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify_service": "notify.mobile_app_other_phone"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "notify_service": "notify.mobile_app_other_phone",
        "passkey_notifications": True,
        "minimum_away_seconds": 300,
    }
    assert entry.runtime_data is not first  # reloaded with the new target
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_without_mobile_apps(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, notify="")
    hass.services.async_remove("notify", "mobile_app_phone")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["description_placeholders"] == {"services": "none found"}
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ setup
async def test_unreachable_portal_retries_setup(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/token", status=500)
    aioclient_mock.get(f"{URL}/api/snapshot", status=502)
    entry = MockConfigEntry(
        domain=DOMAIN, data={"url": URL, "token": "t", "verify_ssl": True}, unique_id=URL, minor_version=2
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.services.has_service(DOMAIN, "approve_request")


async def test_newer_config_entry_is_not_migrated(hass: HomeAssistant):
    """A downgrade: an entry written by a newer version of the integration."""
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "token": "t"}, unique_id=URL, version=2)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    # Home Assistant refuses it before asking the integration; the integration refuses it too.
    assert await async_migrate_entry(hass, entry) is False


async def test_current_config_entry_needs_no_migration(hass: HomeAssistant):
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "token": "t"}, unique_id=URL, minor_version=2)
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("binary_sensor", DOMAIN, "kept", config_entry=entry)
    assert await async_migrate_entry(hass, entry) is True
    assert er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, "kept")  # nothing to clean up


async def test_migration_keeps_ids_that_are_right_and_avoids_taken_ones(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": False})
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "token": "t", "verify_ssl": True}, unique_id=URL)
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    # Another integration already uses the ID Maya's tracker would move to.
    reg.async_get_or_create("device_tracker", "other", "x", suggested_object_id="guest_portal_person_maya_chen")
    reg.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{entry.entry_id}_person_u1",
        config_entry=entry,
        suggested_object_id="guest_wi_fi_maya_chen",
        original_name="Maya Chen",
    )
    # Already renamed by hand: left alone.
    reg.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{entry.entry_id}_person_u2",
        config_entry=entry,
        suggested_object_id="guest_portal_person_jordan_lee",
        original_name="Jordan Lee",
    )
    # A tracker of this entry that is not a person (none exist today): not touched.
    reg.async_get_or_create(
        "device_tracker", DOMAIN, f"{entry.entry_id}_hub", config_entry=entry, suggested_object_id="guest_wi_fi_hub"
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 2
    assert reg.async_get_entity_id("device_tracker", DOMAIN, f"{entry.entry_id}_person_u1") == f"{MAYA}_2"
    assert reg.async_get_entity_id("device_tracker", DOMAIN, f"{entry.entry_id}_person_u2") == (
        "device_tracker.guest_portal_person_jordan_lee"
    )
    assert reg.async_get("device_tracker.guest_wi_fi_hub")
    assert hass.states.get(f"{MAYA}_2").state == "home"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_second_admin_entry_shares_the_access_action(hass: HomeAssistant, aioclient_mock):
    other = "http://portal2.test:8080"
    for url in (URL, other):
        aioclient_mock.get(f"{url}/api/snapshot", json=SNAPSHOT)
        aioclient_mock.get(f"{url}/api/events", text=": ping\n\n")
        aioclient_mock.get(f"{url}/api/token", json={"can_change_access": True})
    entries = []
    for url in (URL, other):
        entry = MockConfigEntry(
            domain=DOMAIN, data={"url": url, "token": "t", "verify_ssl": True}, unique_id=url, minor_version=2
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        entries.append(entry)
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "set_access_level")
    for entry in entries:
        assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ services
async def test_services_without_a_loaded_entry(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="not set up"):
        await hass.services.async_call(DOMAIN, "deny_request", {"request_id": RID}, blocking=True)


async def test_service_errors(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", status=409, text="already denied")
    aioclient_mock.post(f"{URL}/api/approvals/other/approve", status=502, text="could not add the contact")
    aioclient_mock.post(f"{URL}/api/devices/7/revoke", json={"device_id": 7})
    entry, _ = await _setup(hass, aioclient_mock)

    async def call(service, **data):
        return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)

    with pytest.raises(HomeAssistantError, match="Already resolved: already denied"):
        await call("approve_request", request_id=RID)
    with pytest.raises(HomeAssistantError, match="HTTP 502 could not add the contact"):
        await call("approve_request", request_id="other", save_birthday=False, contact_uid="c2")
    assert _calls(aioclient_mock, "POST", "/approvals/other/approve")[0][2] == {
        "save_birthday": False,
        "contact_uid": "c2",
    }
    with pytest.raises(HomeAssistantError, match="Pass device_id or mac"):
        await call("revoke_device")
    assert await call("revoke_device", device_id=7) == {"device_id": 7}  # a device ID is sent as text
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_set_access_level_errors(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.put(f"{URL}/api/people/u1/access", status=500, text="database is locked")
    entry, _ = await _setup(hass, aioclient_mock, admin=True)
    hub = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)

    async def call(**data):
        await hass.services.async_call(DOMAIN, "set_access_level", {**data, "access_level": "elevated"}, blocking=True)

    with pytest.raises(HomeAssistantError, match=f"Device {hub.id} is not a Guest Wi-Fi person"):
        await call(device_id=hub.id)
    with pytest.raises(HomeAssistantError, match="Device nope is not a Guest Wi-Fi person"):
        await call(device_id="nope")
    with pytest.raises(HomeAssistantError, match="device_tracker.nobody is not a Guest Wi-Fi person"):
        await call(entity_id="device_tracker.nobody")
    with pytest.raises(HomeAssistantError, match="HTTP 500 database is locked"):
        await call(entity_id=MAYA)
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ coordinator
async def test_stop_before_start(hass: HomeAssistant):
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "token": "t"})
    coordinator = GuestWifiCoordinator(hass, entry, PortalClient(None, URL, "t"))
    await coordinator.stop()  # nothing to cancel


async def test_refresh_does_not_notify_twice(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock)
    assert len(notify_calls) == 1
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_live_updates_connect_and_disconnect(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    coord = entry.runtime_data
    pending = _entity(hass, "sensor", "pending_approvals").entity_id
    assert coord.connected is False
    await coord._on_connected(False)  # no change: nothing happens
    await coord._on_connected(True)  # same token rights: no reload
    await hass.async_block_till_done()
    assert coord.connected is True and entry.runtime_data is coord
    coord.async_update_listeners()
    assert hass.states.get(pending).attributes["live_updates"] is True
    await coord._on_connected(False)
    assert coord.connected is False

    # Back again, but the token check fails: the entry is kept as it is.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/token", status=503)
    await coord._on_connected(True)
    await hass.async_block_till_done()
    assert entry.runtime_data is coord and coord.can_change_access is False
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_odd_events(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock)
    coord = entry.runtime_data
    notify_calls.clear()
    fired = async_capture_events(hass, "guest_wifi_approval_requested")
    await coord._on_event({"id": 10, "type": "something_new", "data": {}})  # from a newer portal: ignored
    await coord._on_event({"id": 11})  # no type, no data
    await coord._on_event({"id": 12, "type": "approval_requested", "data": {"contact_name": "No ID"}})
    await coord._on_event({"id": 13, "type": "approval_resolved", "data": {}})
    await hass.async_block_till_done()
    assert len(fired) == 1  # still passed on to automations
    assert notify_calls == []  # but nothing to notify about or clear without a request ID
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_missing_notify_service_is_logged(hass: HomeAssistant, aioclient_mock, caplog):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", json={"request_id": RID, "note": "Check the contact"})
    with caplog.at_level(logging.DEBUG, logger="custom_components.guest_wifi"):
        entry, _ = await _setup(hass, aioclient_mock, notify="notify.gone")
        assert "notify notify.gone failed" in caplog.text  # the approval request
        caplog.clear()
        # The action still works; the note and the clearing fail to send, and that's logged too.
        hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{RID}"})
        await hass.async_block_till_done()
    assert _calls(aioclient_mock, "POST", f"/approvals/{RID}/approve")
    assert "notify notify.gone failed" in caplog.text and "clear notification failed" in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "action",
    [
        "SOMETHING_ELSE:APPROVE:abc",  # another integration's action
        "GUEST_WIFI:APPROVE",  # no request ID
        "GUEST_WIFI:MAYBE:abc",  # unknown verb
        "",
    ],
)
async def test_other_notification_actions_are_ignored(hass: HomeAssistant, aioclient_mock, action):
    entry, notify_calls = await _setup(hass, aioclient_mock)
    before = len(aioclient_mock.mock_calls)
    hass.bus.async_fire("mobile_app_notification_action", {"action": action})
    await hass.async_block_till_done()
    assert not [c for c in aioclient_mock.mock_calls[before:] if c[0] == "POST"]
    assert len(notify_calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_deny_action(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/deny", json={"request_id": RID, "status": "denied"})
    entry, notify_calls = await _setup(hass, aioclient_mock)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:DENY:{RID}"})
    await hass.async_block_till_done()
    assert _calls(aioclient_mock, "POST", f"/approvals/{RID}/deny")
    assert not _calls(aioclient_mock, "POST", f"/approvals/{RID}/approve")
    assert notify_calls[-1].data == {"message": "clear_notification", "data": {"tag": RID}}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_deny_still_clears_the_notification(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/deny", status=500)
    entry, notify_calls = await _setup(hass, aioclient_mock)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:DENY:{RID}"})
    await hass.async_block_till_done()
    # The request expires on its own; no follow-up message for a denial.
    assert [c.data["message"] for c in notify_calls[1:]] == ["clear_notification"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_action_on_a_resolved_request_just_clears(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", status=409, text="already approved")
    entry, notify_calls = await _setup(hass, aioclient_mock)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{RID}"})
    await hass.async_block_till_done()
    assert [c.data["message"] for c in notify_calls[1:]] == ["clear_notification"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("key", ["note", "error"])
async def test_approval_note_or_error_is_sent_on(hass: HomeAssistant, aioclient_mock, key):
    text = "Several contacts matched: verify which one got the birthday"
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", json={"request_id": RID, key: text})
    entry, notify_calls = await _setup(hass, aioclient_mock)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{RID}"})
    await hass.async_block_till_done()
    assert notify_calls[1].data == {"title": "Guest Wi-Fi", "message": text}
    assert notify_calls[2].data["message"] == "clear_notification"
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ entities
async def test_people_stay_while_the_portal_is_unreachable(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/snapshot", status=502)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(MAYA)  # not removed: the portal didn't say she's gone
    assert hass.states.get(MAYA).state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("deleted", ["entity", "device"])
async def test_person_deleted_by_hand_can_still_leave(hass: HomeAssistant, aioclient_mock, deleted):
    entry, _ = await _setup(hass, aioclient_mock)
    devices = dr.async_get(hass)
    identifier = ((DOMAIN, f"{entry.entry_id}_person_u1"), entry.entry_id)
    if deleted == "entity":
        er.async_get(hass).async_remove(MAYA)
    else:  # deleting the device deletes its entity too
        devices.async_remove_device(devices.async_get_device_by_identifier(*identifier).id)
    await hass.async_block_till_done()
    data = copy.deepcopy(SNAPSHOT)
    data["people"] = data["people"][1:]
    entry.runtime_data.async_set_updated_data(data)
    await hass.async_block_till_done()
    assert devices.async_get_device_by_identifier(*identifier) is None
    assert er.async_get(hass).async_get(MAYA) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_track_new_without_a_removal_callback(hass: HomeAssistant):
    listeners = []

    class Entity:
        entity_id = None  # never added to Home Assistant

    coordinator = SimpleNamespace(
        hass=hass,
        last_update_success=True,
        data={"keys": ["a", "b"]},
        async_add_listener=lambda cb: listeners.append(cb) or (lambda: None),
    )
    added = []
    track_new(coordinator, added.extend, lambda d: d.get("keys", []), lambda k: Entity())
    assert len(added) == 2
    coordinator.data = {"keys": ["b"]}
    listeners[0]()
    coordinator.data = None  # an empty refresh removes everyone
    listeners[0]()
    coordinator.data = {"keys": ["a"]}
    listeners[0]()
    assert len(added) == 3  # "a" came back


async def test_tracker_has_no_coordinates(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    tracker = hass.data[DATA_INSTANCES]["device_tracker"].get_entity(MAYA)
    assert (tracker.latitude, tracker.longitude) == (None, None)
    assert hass.states.get(MAYA).attributes["source_type"] == "router"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_empty_snapshot(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot={})
    pending = _entity(hass, "sensor", "pending_approvals")
    assert pending.state == "unknown"
    assert "requests" not in pending.attributes and "live_updates" not in pending.attributes
    assert notify_calls == []
    assert not [e for e in er.async_get(hass).entities.values() if e.domain == "device_tracker"]
    assert await hass.config_entries.async_unload(entry.entry_id)
