"""Passkey requests: a notification that opens the portal's admin page, and nothing that can decide them."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from custom_components.guest_wifi.api import PortalClient

from .test_home_assistant import RID, SNAPSHOT, URL, _entity, _setup

PID = "pk-7"
ADMIN_URL = "https://wifi-admin.home.example/admin/passkeys/pk-7"
REQUEST = {
    "id": PID,
    "person_uid": "u1",
    "person_name": "Maya Chen",
    "credential_name": "Maya's iPhone",
    "kind": "additional",
    "created_at": "2026-11-10T10:00:00Z",
    "expires_at": "2026-11-10T10:10:00Z",
    "device_hint": "iPhone",
    "admin_url": ADMIN_URL,
}
LIST_ITEM = {k: v for k, v in REQUEST.items() if k != "device_hint"} | {"status": "pending"}
RESOLVING = ("passkey_approved", "passkey_denied", "passkey_expired", "passkey_cancelled", "passkey_revoked")
TAG = f"guest_wifi_passkey_{PID}"


def _snap(*pending):
    return {**SNAPSHOT, "approvals": [], "passkeys": {"pending": list(pending)}}


def _clears(notify_calls, tag=TAG):
    return [c for c in notify_calls if c.data["message"] == "clear_notification" and c.data["data"]["tag"] == tag]


async def _pushed(hass, entry, notify_calls, etype="passkey_requested", data=REQUEST):
    notify_calls.clear()
    await entry.runtime_data._on_event({"id": 1, "type": etype, "data": data})
    await hass.async_block_till_done()


async def test_request_sends_one_notification_that_opens_the_admin_page(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    assert len(notify_calls) == 1
    sent = notify_calls[0].data
    assert sent["title"] == "Guest Wi-Fi: passkey approval"
    msg = sent["message"]
    assert "Maya Chen registered a new passkey and is asking for secure guest access." in msg
    assert "Maya's iPhone (additional passkey)" in msg and "482913" not in msg and "code:" not in msg
    assert "compare the code shown there with the one on Maya Chen's screen" in msg
    assert "in person, or a call to the number in your contacts" in msg
    assert sent["data"]["actions"] == [{"action": "URI", "title": "Open admin page", "uri": ADMIN_URL}]
    assert sent["data"]["url"] == ADMIN_URL and sent["data"]["clickAction"] == ADMIN_URL
    assert sent["data"]["tag"] == TAG and sent["data"]["group"] == "guest_wifi"
    assert not any(a["action"].startswith("GUEST_WIFI") for a in sent["data"]["actions"])
    # Same request again (a replay after a reconnect): still one notification.
    await _pushed(hass, entry, [], data=REQUEST)
    assert len(notify_calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "admin_url",
    [
        "",
        None,
        "   ",
        "javascript:alert(1)",
        "intent://x#Intent;end",
        "http://",
        "https:///path",
        "http://[bad",
        "//host/x",
    ],
)
async def test_without_a_usable_admin_url_there_is_no_action(hass: HomeAssistant, aioclient_mock, admin_url):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls, data={**REQUEST, "admin_url": admin_url, "kind": "first"})
    assert len(notify_calls) == 1
    sent = notify_calls[0].data
    assert "actions" not in sent["data"] and "url" not in sent["data"] and "clickAction" not in sent["data"]
    assert "Open the admin page of the portal, compare the code" in sent["message"]
    assert "(first passkey)" in sent["message"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_confirm_code_from_the_portal_is_never_passed_on(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    fired = async_capture_events(hass, "guest_wifi_passkey_requested")
    await _pushed(hass, entry, notify_calls, data={**REQUEST, "confirm_code": "482913"})
    assert "482913" not in str(notify_calls[0].data)
    assert "confirm_code" not in fired[0].data and fired[0].data["id"] == PID
    sensor = _entity(hass, "sensor", "pending_passkeys")
    assert "482913" not in str(sensor.attributes)
    assert "confirm_code" not in entry.runtime_data.data["passkeys"]["pending"][0]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_sparse_request_still_notifies(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls, data={"id": 9})
    msg = notify_calls[0].data["message"]
    assert msg.startswith("Someone registered a new passkey") and "unnamed (passkey)" in msg
    await _pushed(hass, entry, notify_calls, data={"person_name": "No ID"})  # no id: nothing to notify about
    assert notify_calls == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_passkey_notifications_can_be_turned_off(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    hass.config_entries.async_update_entry(entry, options={**entry.options, "passkey_notifications": False})
    await hass.async_block_till_done()  # the entry reloads with the new options
    fired = async_capture_events(hass, "guest_wifi_passkey_requested")
    await _pushed(hass, entry, notify_calls)
    assert notify_calls == [] and len(fired) == 1
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    # Wi-Fi approvals are not affected, and clearing still works.
    await _pushed(hass, entry, notify_calls, "passkey_denied", {"id": PID})
    assert len(_clears(notify_calls)) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_notify_target_means_no_notification(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, notify="", snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    assert notify_calls == []
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("etype", RESOLVING)
async def test_resolving_events_clear_the_notification(hass: HomeAssistant, aioclient_mock, etype):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    fired = async_capture_events(hass, f"guest_wifi_{etype}")
    await _pushed(hass, entry, notify_calls)
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    resolved = {"id": PID, "person_uid": "u1", "person_name": "Maya Chen", "status": etype.split("_")[1]}
    await _pushed(hass, entry, notify_calls, etype, resolved)
    assert len(_clears(notify_calls)) == 1
    assert len(fired) == 1 and fired[0].data["id"] == PID
    assert _entity(hass, "sensor", "pending_passkeys").state == "0"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_resolution_without_an_id_or_for_another_request_changes_nothing(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    await _pushed(hass, entry, notify_calls, "passkey_denied", {})
    await _pushed(hass, entry, notify_calls, "passkey_denied", {"id": "other"})
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert [c.data["data"]["tag"] for c in notify_calls] == ["guest_wifi_passkey_other"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reset_clears_that_persons_requests_only(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    other = {**REQUEST, "id": "pk-8", "person_uid": "u2", "person_name": "Jordan Lee"}
    second = {**REQUEST, "id": "pk-9"}
    for req in (REQUEST, other, second):
        await _pushed(hass, entry, notify_calls, data=req)
    assert _entity(hass, "sensor", "pending_passkeys").state == "3"
    fired = async_capture_events(hass, "guest_wifi_passkeys_reset")
    await _pushed(
        hass, entry, notify_calls, "passkeys_reset", {"person_uid": "u1", "person_name": "Maya Chen", "revoked": 2}
    )
    assert {c.data["data"]["tag"] for c in notify_calls} == {TAG, "guest_wifi_passkey_pk-9"}
    assert len(fired) == 1
    sensor = _entity(hass, "sensor", "pending_passkeys")
    assert sensor.state == "1" and [r["id"] for r in sensor.attributes["requests"]] == ["pk-8"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_snapshot_with_pending_passkeys_notifies_once_and_fills_the_sensor(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    assert len([c for c in notify_calls if c.data["data"]["tag"] == TAG]) == 1
    sensor = _entity(hass, "sensor", "pending_passkeys")
    assert sensor.state == "1"
    assert sensor.attributes["requests"] == [
        {
            "id": PID,
            "person_name": "Maya Chen",
            "credential_name": "Maya's iPhone",
            "kind": "additional",
            "created_at": "2026-11-10T10:00:00Z",
            "expires_at": "2026-11-10T10:10:00Z",
            "admin_url": ADMIN_URL,
        }
    ]
    count = len(notify_calls)
    await entry.runtime_data.async_refresh()
    await _pushed(hass, entry, [], data=REQUEST)  # the event for the same request: not doubled
    assert len(notify_calls) == count
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_new_snapshot_replaces_the_pending_list(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/snapshot", json=_snap())
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _entity(hass, "sensor", "pending_passkeys").state == "0"
    assert len(_clears(notify_calls)) == 1  # resolved while we were not listening: the notification goes too
    assert entry.runtime_data._passkey_notified == {}
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("extra", [{}, {"passkeys": None}, {"passkeys": {}}, {"passkeys": {"pending": None}}])
async def test_snapshot_without_passkeys_is_fine(hass: HomeAssistant, aioclient_mock, extra):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot={**SNAPSHOT, **extra})
    sensor = _entity(hass, "sensor", "pending_passkeys")
    assert sensor.state == "0" and sensor.attributes["requests"] == []
    assert len([c for c in notify_calls if "passkey" in c.data.get("title", "")]) == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_admin_url_is_trimmed_and_scheme_is_case_insensitive(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls, data={**REQUEST, "admin_url": "  HTTPS://Admin.test/p/1 "})
    assert notify_calls[0].data["data"]["actions"][0]["uri"] == "HTTPS://Admin.test/p/1"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "action",
    [
        f"GUEST_WIFI:PASSKEY_APPROVE:{PID}",
        f"guest_wifi:passkey:approve:{PID}",
        f"PASSKEY_APPROVE:{PID}",
        f"GUEST_WIFI_PASSKEY:APPROVE:{PID}",
        "GUEST_WIFI:APPROVE",
        "URI",
    ],
)
async def test_actions_outside_the_wifi_format_do_nothing(hass: HomeAssistant, aioclient_mock, action):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    before = len(aioclient_mock.mock_calls)
    hass.bus.async_fire("mobile_app_notification_action", {"action": action})
    await hass.async_block_till_done()
    assert [c for c in aioclient_mock.mock_calls[before:] if c[0] != "GET"] == []
    assert len(notify_calls) == 1
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("verb", ["APPROVE", "APPROVE_NO_SAVE", "DENY"])
async def test_forged_wifi_action_with_a_passkey_id_only_reaches_the_wifi_endpoint(
    hass: HomeAssistant, aioclient_mock, verb, reload
):
    entry, _ = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    if reload:
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    path = "deny" if verb == "DENY" else "approve"
    aioclient_mock.post(f"{URL}/api/approvals/{PID}/{path}", status=404)
    before = len(aioclient_mock.mock_calls)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:{verb}:{PID}"})
    await hass.async_block_till_done()
    posts = [(c[0], str(c[1])) for c in aioclient_mock.mock_calls[before:] if c[0] != "GET"]
    assert posts == [("POST", f"{URL}/api/approvals/{PID}/{path}")]  # the Wi-Fi approval endpoint, which says 404
    assert "passkey" not in posts[0][1]
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"  # nothing changed for the passkey
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_wifi_action_works_while_a_passkey_with_the_same_id_is_pending(hass: HomeAssistant, aioclient_mock):
    same = {**LIST_ITEM, "id": RID}
    aioclient_mock.post(f"{URL}/api/approvals/{RID}/approve", json={"request_id": RID, "status": "approved"})
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot={**SNAPSHOT, "passkeys": {"pending": [same]}})
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"GUEST_WIFI:APPROVE:{RID}"})
    await hass.async_block_till_done()
    assert [c[2] for c in aioclient_mock.mock_calls if str(c[1]).endswith(f"/approvals/{RID}/approve")] == [
        {"save_birthday": True}
    ]
    assert len(_clears(notify_calls, RID)) == 1  # the Wi-Fi notification is cleared
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_integration_offers_no_way_to_decide_a_passkey(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, admin=True)
    assert set(hass.services.async_services_for_domain("guest_wifi")) == {
        "approve_request",
        "claim_arrival",
        "deny_request",
        "get_pending_arrivals",
        "record_detection",
        "revoke_device",
        "revoke_person",
        "set_access_level",
    }
    # Every client method that is not a plain read, run against a recording session: none may touch a passkey path.
    sent: list[tuple[str, str]] = []

    class Recorder(PortalClient):
        async def _request(self, method, path, json_body=None):
            sent.append((method, path))
            return {}

    client = Recorder(None, URL, "t")
    for name, call in (
        ("approve", lambda: client.approve("x")),
        ("deny", lambda: client.deny("x")),
        ("revoke_device", lambda: client.revoke_device("x")),
        ("revoke_person", lambda: client.revoke_person("x")),
        ("set_access_level", lambda: client.set_access_level("x", "standard")),
    ):
        await call()
    assert sent and all(m != "GET" for m, _ in sent) and not [p for _, p in sent if "passkey" in p]
    public = {n for n in dir(PortalClient) if not n.startswith("_") and callable(getattr(PortalClient, n))}
    assert public == {
        "status",
        "snapshot",
        "can_change_access",
        "set_access_level",
        "approve",
        "deny",
        "revoke_device",
        "revoke_person",
        "events",
    }
    assert not [n for n in public if "passkey" in n]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_events_without_an_id_or_person_change_nothing_but_are_still_fired(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap())
    await _pushed(hass, entry, notify_calls)
    fired = async_capture_events(hass, "guest_wifi_passkey_denied")
    reset = async_capture_events(hass, "guest_wifi_passkeys_reset")
    await _pushed(hass, entry, notify_calls, "passkey_denied", {"person_uid": "u1"})
    await _pushed(hass, entry, notify_calls, "passkeys_reset", {"revoked": 1})
    await _pushed(hass, entry, notify_calls, "passkey_requested", {"person_name": "No ID"})
    assert notify_calls == [] and len(fired) == 1 and len(reset) == 1
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reset_clears_pending_ids_even_when_not_remembered(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    entry.runtime_data._passkey_notified.clear()  # e.g. after a reload
    await _pushed(hass, entry, notify_calls, "passkeys_reset", {"person_uid": "u1", "revoked": 1})
    assert len(_clears(notify_calls)) == 1
    assert _entity(hass, "sensor", "pending_passkeys").state == "0"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_events_are_fired_on_the_bus(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock, snapshot=_snap())
    started = async_capture_events(hass, "guest_wifi_app_session_started")
    revoked = async_capture_events(hass, "guest_wifi_app_session_revoked")
    session = {"id": "s1", "app_id": "app", "person_uid": "u1", "person_name": "Maya Chen", "reason": "login"}
    await _pushed(hass, entry, [], "app_session_started", session)
    await _pushed(hass, entry, [], "app_session_revoked", {**session, "reason": "passkey_revoked"})
    assert started[0].data == session and revoked[0].data["reason"] == "passkey_revoked"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_has_the_passkey_switch(hass: HomeAssistant, aioclient_mock):
    entry, _ = await _setup(hass, aioclient_mock)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "passkey_notifications" in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify_service": "notify.mobile_app_phone", "passkey_notifications": False}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["passkey_notifications"] is False
    # The form shows the saved value next time.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    key = next(k for k in result["data_schema"].schema if k == "passkey_notifications")
    assert key.default() is False
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------ the store of notified requests
def _store_key(entry):
    return f"guest_wifi_passkeys_{entry.entry_id}"


async def test_request_resolved_while_down_is_cleared_at_the_first_snapshot(
    hass: HomeAssistant, aioclient_mock, hass_storage
):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    assert hass_storage[_store_key(entry)]["data"] == {"notified": {PID: "u1"}}
    assert await hass.config_entries.async_unload(entry.entry_id)
    # Resolved while Home Assistant was down: the next snapshot no longer lists it.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/snapshot", json=_snap())
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": False})
    notify_calls.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(_clears(notify_calls)) == 1
    assert hass_storage[_store_key(entry)]["data"] == {"notified": {}}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_restart_with_the_request_still_pending_does_not_notify_again(hass: HomeAssistant, aioclient_mock):
    entry, notify_calls = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    assert len(notify_calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    notify_calls.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert notify_calls == []
    assert _entity(hass, "sensor", "pending_passkeys").state == "1"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removing_the_entry_deletes_the_store(hass: HomeAssistant, aioclient_mock, hass_storage):
    entry, _ = await _setup(hass, aioclient_mock, snapshot=_snap(LIST_ITEM))
    key = _store_key(entry)
    assert key in hass_storage
    assert await hass.config_entries.async_remove(entry.entry_id) is not None
    await hass.async_block_till_done()
    assert key not in hass_storage


@pytest.mark.parametrize("stored", [None, "junk", {"notified": ["a"]}, {"other": 1}, {"notified": None}])
async def test_absent_or_damaged_store_is_empty(hass: HomeAssistant, aioclient_mock, hass_storage, stored):
    entry = MockConfigEntry(
        domain="guest_wifi",
        data={"url": URL, "token": "t", "verify_ssl": True},
        options={"notify_service": "notify.mobile_app_phone"},
        unique_id=URL,
        minor_version=2,
    )
    if stored is not None:
        hass_storage[_store_key(entry)] = {"version": 1, "key": _store_key(entry), "data": stored}
    entry.add_to_hass(hass)
    async_mock_service(hass, "notify", "mobile_app_phone")
    aioclient_mock.get(f"{URL}/api/snapshot", json=_snap())
    aioclient_mock.get(f"{URL}/api/events", text=": ping\n\n")
    aioclient_mock.get(f"{URL}/api/token", json={"can_change_access": False})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data._passkey_notified == {}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_store_error_is_treated_as_empty(hass: HomeAssistant, aioclient_mock, monkeypatch):
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.storage import Store

    async def broken(self):
        raise HomeAssistantError("corrupt")

    monkeypatch.setattr(Store, "async_load", broken)
    entry, _ = await _setup(hass, aioclient_mock, snapshot=_snap())
    assert entry.runtime_data._passkey_notified == {}
    assert await hass.config_entries.async_unload(entry.entry_id)
