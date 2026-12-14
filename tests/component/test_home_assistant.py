"""Tests against a real Home Assistant core with the portal HTTP API mocked."""

from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from custom_components.guest_wifi.const import DOMAIN

URL = "http://portal.test:8080"
RID = "abc123"

SNAPSHOT = {
    "status": {
        "guests_home": 1,
        "guests_home_names": ["Maya Chen"],
        "people": 2,
        "devices": 2,
        "devices_online": 1,
        "unidentified": 1,
        "pending_approvals": 1,
    },
    "people": [
        {
            "person_uid": "u1",
            "name": "Maya Chen",
            "phones": ["+14155550142"],
            "email": "maya@example.com",
            "blocked": False,
            "access_level": "elevated",
            "home": True,
            "home_changed_at": None,
            "tracked_device_mac": "aa:bb:cc:00:00:01",
            "tracked_device_id": 1,
            "devices": [
                {
                    "device_id": 1,
                    "mac": "aa:bb:cc:00:00:01",
                    "type": "phone",
                    "nickname": None,
                    "label": "Phone",
                    "person_uid": "u1",
                    "person_name": "Maya Chen",
                    "online": True,
                    "revoked": False,
                    "blocked": False,
                    "current_ip": "10.0.20.5",
                    "first_seen": None,
                    "last_seen": None,
                },
                {
                    "device_id": 2,
                    "mac": "aa:bb:cc:00:00:02",
                    "type": "other",
                    "nickname": "Work laptop",
                    "label": "Work laptop",
                    "person_uid": "u1",
                    "person_name": "Maya Chen",
                    "online": False,
                    "revoked": False,
                    "blocked": False,
                    "current_ip": None,
                    "first_seen": None,
                    "last_seen": None,
                },
            ],
        },
        {
            "person_uid": "u2",
            "name": "Jordan Lee",
            "phones": [],
            "email": None,
            "blocked": False,
            "access_level": "standard",
            "home": False,
            "home_changed_at": None,
            "tracked_device_mac": None,
            "tracked_device_id": None,
            "devices": [],
        },
    ],
    "devices": [
        {
            "device_id": 1,
            "mac": "aa:bb:cc:00:00:01",
            "type": "phone",
            "nickname": None,
            "label": "Phone",
            "person_uid": "u1",
            "person_name": "Maya Chen",
            "online": True,
            "revoked": False,
            "blocked": False,
            "current_ip": "10.0.20.5",
            "first_seen": None,
            "last_seen": None,
        },
        {
            "device_id": 2,
            "mac": "aa:bb:cc:00:00:02",
            "type": "other",
            "nickname": "Work laptop",
            "label": "Work laptop",
            "person_uid": "u1",
            "person_name": "Maya Chen",
            "online": False,
            "revoked": False,
            "blocked": False,
            "current_ip": None,
            "first_seen": None,
            "last_seen": None,
        },
    ],
    "unidentified": [
        {
            "mac": "de:ad:be:ef:00:01",
            "ip": "10.0.20.77",
            "sources": ["zone"],
            "session_id": None,
            "first_seen": "2026-11-10T10:00:00Z",
            "last_seen": "2026-11-10T10:00:00Z",
        }
    ],
    "approvals": [
        {
            "request_id": RID,
            "status": "pending",
            "contact_name": "Sam Rivera",
            "contact_uids": ["u9"],
            "entered_birthday": "1990-02-03",
            "mac": "aa:bb:cc:00:00:09",
            "client_ip": "10.0.20.9",
            "user_agent": "iPhone",
            "created_at": "2026-11-10T10:00:00Z",
            "expires_at": "2026-11-10T10:10:00Z",
            "decided_by": None,
            "chosen_contact_uid": None,
            "note": None,
            "error": None,
        }
    ],
}


async def test_config_flow(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/status", status=401)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL + "/", "token": "bad", "verify_ssl": True}
    )
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/status", json=SNAPSHOT["status"])
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": False})
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": URL + "/", "token": "good", "verify_ssl": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["url"] == URL
    assert result["result"].minor_version == 2


async def _setup(
    hass, aioclient_mock, notify="notify.mobile_app_phone", admin=False, token_status=200, snapshot=SNAPSHOT
):
    aioclient_mock.get(f"{URL}/api/snapshot", json=snapshot)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": admin}, status=token_status)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": URL, "token": "t", "verify_ssl": True},
        options={"notify_service": notify},
        unique_id=URL,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    notify_calls = async_mock_service(hass, "notify", "mobile_app_phone")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, notify_calls


def _entity(hass, platform, unique_suffix):
    reg = er.async_get(hass)
    for e in reg.entities.values():
        if e.platform == DOMAIN and e.domain == platform and e.unique_id.endswith(unique_suffix):
            return hass.states.get(e.entity_id)
    raise AssertionError(f"no {platform} entity ending {unique_suffix}")


async def test_entities(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    maya = hass.states.get("device_tracker.guest_portal_person_maya_chen")
    assert maya is _entity(hass, "device_tracker", "person_u1")
    assert maya.state == "home"
    assert maya.attributes["email"] == "maya@example.com" and maya.attributes["phone"] == "+14155550142"
    assert maya.attributes["access_level"] == "elevated" and maya.attributes["elevated"] is True
    assert maya.attributes["tracked_device"] == {
        "label": "Phone",
        "type": "phone",
        "mac": "aa:bb:cc:00:00:01",
        "ip": "10.0.20.5",
        "online": True,
        "last_seen": None,
        "device_id": 1,
    }
    assert [d["label"] for d in maya.attributes["other_devices"]] == ["Work laptop"]
    assert maya.attributes["other_devices"][0]["online"] is False and maya.attributes["device_count"] == 2
    # No phone to track: unknown, and the attributes are still there.
    jordan = hass.states.get("device_tracker.guest_portal_person_jordan_lee")
    assert jordan.state == "unknown"
    assert jordan.attributes["elevated"] is False and jordan.attributes["tracked_device"] is None
    assert not [e for e in er.async_get(hass).entities.values() if e.domain == "binary_sensor"]
    # Each person is a device of their own, under the portal's device.
    devices = dr.async_get(hass)
    person_device = devices.async_get_device_by_identifier((DOMAIN, f"{entry.entry_id}_person_u1"), entry.entry_id)
    hub = devices.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
    assert person_device.name == "Maya Chen" and person_device.via_device_id == hub.id
    assert maya.attributes["friendly_name"] == "Maya Chen" and maya.attributes["icon"] == "mdi:account"
    guests = _entity(hass, "sensor", "guests_home")
    assert guests.state == "1" and guests.attributes["elevated_names"] == ["Maya Chen"]
    assert guests.attributes["guests"] == [{"name": "Maya Chen", "access_level": "elevated"}]
    assert guests.attributes["can_change_access"] is False
    assert _entity(hass, "sensor", "unidentified").state == "1"
    pending = _entity(hass, "sensor", "pending_approvals")
    assert pending.state == "1" and pending.attributes["requests"][0]["request_id"] == RID
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removed_person_and_device_entities_are_deleted(hass: HomeAssistant, aioclient_mock):
    import copy

    entry, _ = await _setup(hass, aioclient_mock)
    coord = entry.runtime_data
    reg = er.async_get(hass)
    maya_id = _entity(hass, "device_tracker", "person_u1").entity_id
    devices = dr.async_get(hass)
    maya_device = ((DOMAIN, f"{entry.entry_id}_person_u1"), entry.entry_id)
    assert devices.async_get_device_by_identifier(*maya_device)

    # Maya's devices were removed in OPNsense: the portal revoked them and removed her.
    data = copy.deepcopy(SNAPSHOT)
    data["people"] = [p for p in data["people"] if p["person_uid"] != "u1"]
    data["devices"] = []
    coord.async_set_updated_data(data)
    await hass.async_block_till_done()
    assert reg.async_get(maya_id) is None and hass.states.get(maya_id) is None
    assert devices.async_get_device_by_identifier(*maya_device) is None
    assert _entity(hass, "device_tracker", "person_u2").state == "unknown"  # others untouched

    # She signs in again: the tracker comes back.
    coord.async_set_updated_data(copy.deepcopy(SNAPSHOT))
    await hass.async_block_till_done()
    assert _entity(hass, "device_tracker", "person_u1").state == "home"
    assert devices.async_get_device_by_identifier(*maya_device)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_pending_approval_notifies_and_action_resolves(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", json={"request_id": RID, "status": "approved_no_save"})
    entry, notify_calls = await _setup(hass, aioclient_mock)

    sent = notify_calls[0].data
    when = dt_util.as_local(dt_util.parse_datetime("2026-11-10T10:00:00Z")).strftime("%H:%M")
    assert sent["title"] == "Guest Wi-Fi approval"
    assert sent["message"] == f"Sam Rivera wants to join the guest Wi-Fi.\nEntered birthday: 1990-02-03 · {when}"
    assert sent["data"]["tag"] == RID
    assert [a["title"] for a in sent["data"]["actions"]] == ["Approve", "Approve (don't save)", "Deny"]
    assert [a["action"] for a in sent["data"]["actions"]] == [
        f"GUEST_WIFI:APPROVE:{RID}",
        f"GUEST_WIFI:APPROVE_NO_SAVE:{RID}",
        f"GUEST_WIFI:DENY:{RID}",
    ]

    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE_NO_SAVE:{RID}"})
    await hass.async_block_till_done()
    approve_calls = [c for c in aioclient_mock.mock_calls if str(c[1]).endswith(f"/approvals/{RID}/approve")]
    assert approve_calls and approve_calls[0][2] == {"save_birthday": False}
    clear = [c for c in notify_calls if c.data["message"] == "clear_notification"]
    assert clear and clear[0].data["data"]["tag"] == RID
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_pushed_events_fire_ha_events_and_clear(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock)
    fired = async_capture_events(hass, "guest_wifi_approval_resolved")
    new_dev = async_capture_events(hass, "guest_wifi_new_device")
    coord = entry.runtime_data
    await coord._on_event({"id": 5, "type": "new_device", "data": {"mac": "aa:bb:cc:00:00:03"}})
    await coord._on_event({"id": 6, "type": "approval_resolved", "data": {"request_id": RID, "status": "denied"}})
    await hass.async_block_till_done()
    assert new_dev[0].data["mac"] == "aa:bb:cc:00:00:03"
    assert fired[0].data["status"] == "denied"
    assert any(c.data["message"] == "clear_notification" and c.data["data"]["tag"] == RID for c in notify_calls)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_services(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/deny", json={"request_id": RID, "status": "denied"})
    aioclient_mock.post(f"{URL}/api/devices/aa:bb:cc:00:00:02/revoke", json={"device_id": 2})
    aioclient_mock.post(
        f"{URL}/api/people/u1/revoke", json={"person_uid": "u1", "revoked_devices": [], "blocked": True}
    )
    entry, _ = await _setup(hass, aioclient_mock)
    res = await hass.services.async_call(
        DOMAIN, "deny_request", {"request_id": RID}, blocking=True, return_response=True
    )
    assert res["status"] == "denied"
    await hass.services.async_call(DOMAIN, "revoke_device", {"mac": "aa:bb:cc:00:00:02"}, blocking=True)
    await hass.services.async_call(DOMAIN, "revoke_person", {"person_uid": "u1"}, blocking=True)
    paths = [str(c[1]) for c in aioclient_mock.mock_calls]
    assert any(p.endswith("/api/devices/aa:bb:cc:00:00:02/revoke") for p in paths)
    assert any(p.endswith("/api/people/u1/revoke") for p in paths)
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------------ access levels
def _puts(aioclient_mock):
    return [(str(c[1]), c[2]) for c in aioclient_mock.mock_calls if c[0] == "PUT"]


async def test_read_only_token_has_no_access_action(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, admin=False)
    assert not hass.services.has_service(DOMAIN, "set_access_level")
    assert hass.services.has_service(DOMAIN, "revoke_person")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_portal_without_token_endpoint_is_read_only(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, token_status=404)
    assert entry.runtime_data.can_change_access is False
    assert not hass.services.has_service(DOMAIN, "set_access_level")
    assert _entity(hass, "device_tracker", "person_u1").attributes["elevated"] is True  # still readable
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_admin_token_can_set_access_level(hass: HomeAssistant, aioclient_mock):
    for uid in ("u1", "u2"):
        aioclient_mock.put(f"{URL}/api/people/{uid}/access", json={"person_uid": uid, "changed": True})
    entry, _ = await _setup(hass, aioclient_mock, admin=True)
    assert _entity(hass, "sensor", "guests_home").attributes["can_change_access"] is True
    jordan = "device_tracker.guest_portal_person_jordan_lee"
    res = await hass.services.async_call(
        DOMAIN,
        "set_access_level",
        {"entity_id": jordan, "access_level": "elevated"},
        blocking=True,
        return_response=True,
    )
    assert res == {"people": [{"person_uid": "u2", "changed": True}]}
    # By device and by person_uid, the same person named twice is changed once.
    maya_device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_person_u1"), entry.entry_id
    )
    await hass.services.async_call(
        DOMAIN,
        "set_access_level",
        {"device_id": maya_device.id, "person_uid": "u1", "access_level": "standard"},
        blocking=True,
    )
    assert _puts(aioclient_mock) == [
        (f"{URL}/api/people/u2/access", {"access_level": "elevated"}),
        (f"{URL}/api/people/u1/access", {"access_level": "standard"}),
    ]
    # The action goes away with the entry.
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "set_access_level")


async def test_set_access_level_rejects_bad_input(hass: HomeAssistant, aioclient_mock):
    import pytest
    import voluptuous as vol

    aioclient_mock.put(f"{URL}/api/people/u1/access", status=403, text="this token may not change access levels")
    aioclient_mock.put(f"{URL}/api/people/gone/access", status=404)
    entry, _ = await _setup(hass, aioclient_mock, admin=True)

    async def call(**data):
        await hass.services.async_call(DOMAIN, "set_access_level", data, blocking=True)

    with pytest.raises(vol.Invalid):
        await call(person_uid="u1", access_level="admin")
    with pytest.raises(HomeAssistantError, match="Pick a person"):
        await call(access_level="elevated")
    with pytest.raises(HomeAssistantError, match="not a Guest Wi-Fi person"):
        await call(entity_id=_entity(hass, "sensor", "guests_home").entity_id, access_level="elevated")
    assert not _puts(aioclient_mock)
    with pytest.raises(HomeAssistantError, match="may not change access levels"):  # demoted in .env since setup
        await call(person_uid="u1", access_level="elevated")
    with pytest.raises(HomeAssistantError, match="does not know this person"):
        await call(person_uid="gone", access_level="elevated")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_access_change_event_is_fired(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    fired = async_capture_events(hass, "guest_wifi_person_access_changed")
    await entry.runtime_data._on_event(
        {"id": 7, "type": "person_access_changed", "data": {"person_uid": "u1", "access_level": "standard"}}
    )
    await hass.async_block_till_done()
    assert fired[0].data == {"person_uid": "u1", "access_level": "standard"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconnect_reloads_when_the_token_gained_admin_rights(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, admin=False)
    assert not hass.services.has_service(DOMAIN, "set_access_level")
    # The portal restarts with this token moved to API_ACCESS_ADMIN_TOKENS.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": True})
    await entry.runtime_data._on_connected(True)
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "set_access_level")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_swaps_the_token(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, admin=False)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/status", status=401)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure"
    form = {"url": URL, "token": "wrong", "verify_ssl": True}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)
    assert result["errors"] == {"base": "invalid_auth"} and entry.data["token"] == "t"

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/status", json=SNAPSHOT["status"])
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": True})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**form, "token": "admin-token"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data["token"] == "admin-token"
    assert hass.services.has_service(DOMAIN, "set_access_level")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_migration_drops_device_sensors_and_renames_people(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.get(f"{URL}/api/snapshot", json=SNAPSHOT)
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": False})
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "token": "t", "verify_ssl": True}, unique_id=URL)
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    # What version 1.1 left in the registry.
    reg.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{entry.entry_id}_device_aabbcc000002",
        config_entry=entry,
        original_name="Work laptop",
    )
    reg.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{entry.entry_id}_person_u1",
        config_entry=entry,
        suggested_object_id="guest_wi_fi_maya_chen",
        original_name="Maya Chen",
    )
    assert reg.async_get("device_tracker.guest_wi_fi_maya_chen")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 2
    assert not [e for e in reg.entities.values() if e.domain == "binary_sensor"]
    assert reg.async_get("device_tracker.guest_wi_fi_maya_chen") is None
    assert hass.states.get("device_tracker.guest_portal_person_maya_chen").state == "home"
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------ new-contact approvals
NEW_RID = "new456"
NEW_CONTACT_REQUEST = {
    **SNAPSHOT["approvals"][0],
    "request_id": NEW_RID,
    "kind": "new_contact",
    "contact_name": "Alex Kim",
    "contact_uids": [],
    "entered_name": "Alex Kim",
    "entered_phone": "+14155550199",
    "entered_birthday": "1988-07-14",
}
AUTO_APPROVE_ON = {"active": True, "until": "2026-11-10T22:00:00Z", "kinds": ["birthday", "new_contact"]}


def _snapshot(*approvals, **extra):
    return {**SNAPSHOT, "approvals": list(approvals), **extra}


def _approve_bodies(aioclient_mock, rid):
    return [c[2] for c in aioclient_mock.mock_calls if str(c[1]).endswith(f"/approvals/{rid}/approve")]


def _cleared(notify_calls, rid):
    return [c for c in notify_calls if c.data["message"] == "clear_notification" and c.data["data"]["tag"] == rid]


async def test_new_contact_notification_has_two_actions(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snapshot(NEW_CONTACT_REQUEST))
    sent = notify_calls[0].data
    when = dt_util.as_local(dt_util.parse_datetime("2026-11-10T10:00:00Z")).strftime("%H:%M")
    assert sent["title"] == "Guest Wi-Fi: new person"
    assert sent["message"] == (
        "Alex Kim (+14155550199) is not in your contacts and wants to join the guest Wi-Fi.\n"
        f"Entered birthday: 1988-07-14 · {when}"
    )
    assert sent["data"]["actions"] == [
        {"action": f"GUEST_WIFI:APPROVE:{NEW_RID}", "title": "Approve and add to contacts"},
        {"action": f"GUEST_WIFI:DENY:{NEW_RID}", "title": "Deny", "destructive": True},
    ]
    assert sent["data"]["tag"] == NEW_RID and sent["data"]["group"] == "guest_wifi"
    assert sent["data"]["priority"] == "high"
    assert sent["data"]["push"] == {"interruption-level": "time-sensitive"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_contact_notification_without_phone(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snapshot(SNAPSHOT["approvals"][0]))
    notify_calls.clear()
    await entry.runtime_data._on_event(
        {"id": 8, "type": "approval_requested", "data": {**NEW_CONTACT_REQUEST, "entered_phone": None}}
    )
    await hass.async_block_till_done()
    assert notify_calls[0].data["message"].startswith("Alex Kim is not in your contacts and wants to join")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_contact_approve_action(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{NEW_RID}/approve", json={"request_id": NEW_RID, "status": "approved"})
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snapshot(NEW_CONTACT_REQUEST))
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{NEW_RID}"})
    await hass.async_block_till_done()
    assert _approve_bodies(aioclient_mock, NEW_RID) == [{"save_birthday": True}]
    assert _cleared(notify_calls, NEW_RID)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_contact_approve_no_save_is_a_plain_approve(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{NEW_RID}/approve", json={"request_id": NEW_RID, "status": "approved"})
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snapshot(NEW_CONTACT_REQUEST))
    # An older notification, or a custom automation, still sends the "don't save" action.
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE_NO_SAVE:{NEW_RID}"})
    await hass.async_block_till_done()
    assert _approve_bodies(aioclient_mock, NEW_RID) == [{"save_birthday": True}]
    assert _cleared(notify_calls, NEW_RID)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_approve_keeps_notification_and_follows_up(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{NEW_RID}/approve", status=502, text="could not add the contact")
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snapshot(NEW_CONTACT_REQUEST))
    notify_calls.clear()
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{NEW_RID}"})
    await hass.async_block_till_done()
    assert _approve_bodies(aioclient_mock, NEW_RID) == [{"save_birthday": True}]
    assert not _cleared(notify_calls, NEW_RID)
    assert [c.data for c in notify_calls] == [
        {"title": "Guest Wi-Fi", "message": "Couldn't approve Alex Kim. The request is still waiting."}
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_approve_service_for_new_contact_always_saves(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{URL}/api/approvals/{NEW_RID}/approve", json={"request_id": NEW_RID, "status": "approved"})
    entry, _ = await _setup(hass, aioclient_mock, snapshot=_snapshot(NEW_CONTACT_REQUEST))
    await hass.services.async_call(
        DOMAIN, "approve_request", {"request_id": NEW_RID, "save_birthday": False}, blocking=True
    )
    assert _approve_bodies(aioclient_mock, NEW_RID) == [{"save_birthday": True}]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_pending_sensor_kind_and_auto_approve(hass: HomeAssistant, aioclient_mock):
    snapshot = _snapshot(SNAPSHOT["approvals"][0], NEW_CONTACT_REQUEST, auto_approve=AUTO_APPROVE_ON)
    entry, _ = await _setup(hass, aioclient_mock, snapshot=snapshot)
    pending = _entity(hass, "sensor", "pending_approvals")
    assert pending.state == "2"
    old, new = pending.attributes["requests"]
    assert (old["kind"], old["entered_name"], old["entered_phone"]) == ("birthday", None, None)
    assert (new["kind"], new["entered_name"], new["entered_phone"]) == ("new_contact", "Alex Kim", "+14155550199")
    assert new["contact_uids"] == []
    assert pending.attributes["auto_approve"] == AUTO_APPROVE_ON
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_older_portal_without_new_keys(hass: HomeAssistant, aioclient_mock):
    """SNAPSHOT has no kind, entered_name, entered_phone or auto_approve, as an older portal sends it."""
    assert "auto_approve" not in SNAPSHOT and "kind" not in SNAPSHOT["approvals"][0]
    entry, notify_calls = await _setup(hass, aioclient_mock)
    assert notify_calls[0].data["title"] == "Guest Wi-Fi approval"
    assert len(notify_calls[0].data["data"]["actions"]) == 3
    pending = _entity(hass, "sensor", "pending_approvals")
    request = pending.attributes["requests"][0]
    assert (request["kind"], request["entered_name"], request["entered_phone"]) == ("birthday", None, None)
    assert pending.attributes["auto_approve"] == {"active": False, "until": None, "kinds": []}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_auto_approve_changed_event_is_fired(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    fired = async_capture_events(hass, "guest_wifi_auto_approve_changed")
    await entry.runtime_data._on_event({"id": 9, "type": "auto_approve_changed", "data": AUTO_APPROVE_ON})
    await hass.async_block_till_done()
    assert fired[0].data == AUTO_APPROVE_ON
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_renamed_contact_renames_the_entity_but_keeps_its_id(hass: HomeAssistant, aioclient_mock):
    import copy

    entry, _ = await _setup(hass, aioclient_mock)
    entity_id = "device_tracker.guest_portal_person_maya_chen"
    data = copy.deepcopy(SNAPSHOT)
    data["people"][0]["name"] = "Maya Chen-Rivera"
    entry.runtime_data.async_set_updated_data(data)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["friendly_name"] == "Maya Chen-Rivera"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, f"{entry.entry_id}_person_u1"), entry.entry_id)
    assert device.name == "Maya Chen-Rivera"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_access_level_sensors(hass: HomeAssistant, aioclient_mock):
    import copy

    entry, _ = await _setup(hass, aioclient_mock)
    elevated = _entity(hass, "sensor", "elevated_people")
    standard = _entity(hass, "sensor", "standard_people")
    assert elevated.entity_id == "sensor.guest_wi_fi_elevated_people"
    assert standard.entity_id == "sensor.guest_wi_fi_standard_people"
    assert elevated.state == "1" and elevated.attributes["unit_of_measurement"] == "people"
    assert (elevated.attributes["names"], elevated.attributes["registered"]) == (["Maya Chen"], 1)
    assert elevated.attributes["icon"] == "mdi:account-star" and elevated.attributes["state_class"] == "measurement"
    # Jordan is standard but not home, so he is registered and not counted.
    assert standard.state == "0"
    assert (standard.attributes["names"], standard.attributes["registered_names"]) == ([], ["Jordan Lee"])
    assert standard.attributes["can_change_access"] is False and standard.attributes["live_updates"] is False

    # Jordan comes home: the standard counter goes up.
    data = copy.deepcopy(SNAPSHOT)
    data["people"][1]["home"] = True
    entry.runtime_data.async_set_updated_data(data)
    await hass.async_block_till_done()
    assert hass.states.get(standard.entity_id).state == "1"
    assert hass.states.get(standard.entity_id).attributes["names"] == ["Jordan Lee"]

    # He is made elevated while home: he moves to the other counter.
    data = copy.deepcopy(data)
    data["people"][1]["access_level"] = "elevated"
    entry.runtime_data.async_set_updated_data(data)
    await hass.async_block_till_done()
    elevated = hass.states.get(elevated.entity_id)
    assert elevated.state == "2" and elevated.attributes["names"] == ["Jordan Lee", "Maya Chen"]
    standard = hass.states.get(standard.entity_id)
    assert standard.state == "0" and standard.attributes["registered"] == 0

    # Maya leaves: the elevated counter goes down, and she stays registered.
    data = copy.deepcopy(data)
    data["people"][0]["home"] = False
    entry.runtime_data.async_set_updated_data(data)
    await hass.async_block_till_done()
    elevated = hass.states.get(elevated.entity_id)
    assert elevated.state == "1" and elevated.attributes["registered"] == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
