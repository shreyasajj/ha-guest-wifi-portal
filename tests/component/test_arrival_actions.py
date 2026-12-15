"""Arrival actions in a real HA core, with only portal HTTP mocked."""

import asyncio
from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.guest_wifi.arrival_actions import STORE
from custom_components.guest_wifi.const import DOMAIN

from .test_home_assistant import SNAPSHOT, _setup

CAMERA = "binary_sensor.front_door_person"
CONSUMER = "front_door"


async def call(hass, service, **data):
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


async def setup_arrival(
    hass,
    aioclient_mock,
    freezer,
    rename=False,
    before_arrival=None,
    level="elevated",
    *,
    elapsed=301,
    portal_minimum=None,
    expected=True,
):
    now = dt_util.utcnow()
    data = deepcopy(SNAPSHOT)
    if portal_minimum is not None:
        data["arrival_minimum_away_seconds"] = portal_minimum
    p = data["people"][0]
    p["access_level"] = level
    p.update(home=False, home_changed_at=(now - timedelta(seconds=10)).isoformat())
    p["devices"][0]["online"] = False
    entry, _ = await _setup(hass, aioclient_mock, snapshot=data)
    coord = entry.runtime_data
    coord._stream_task.cancel()
    await asyncio.gather(coord._stream_task, return_exceptions=True)
    coord._stream_task = None
    coord.client.snapshot = AsyncMock(return_value=deepcopy(data))
    await coord._on_connected(True)
    await coord.async_refresh()
    if rename:
        er.async_get(hass).async_update_entity(
            "device_tracker.guest_portal_person_maya_chen", new_entity_id="device_tracker.my_renamed_guest"
        )
        await hass.async_block_till_done()
    freezer.move_to(now + timedelta(seconds=elapsed))
    now = dt_util.utcnow()
    if before_arrival:
        await before_arrival()
    p.update(home=True, home_changed_at=now.isoformat())
    p["devices"][0]["online"] = True
    coord.client.snapshot.return_value = deepcopy(data)
    event = {
        "id": 100,
        "type": "person_home",
        "at": now.isoformat(),
        "data": {"person_uid": "u1", "home": True, "device_mac": p["tracked_device_mac"]},
    }
    fired = async_capture_events(hass, "guest_wifi_person_arrived")
    await coord._on_event(event)
    await coord.async_refresh()
    await hass.async_block_till_done()
    assert len(fired) == int(expected)
    if not expected:
        return entry, data, event, None, fired
    arrival = fired[0].data
    assert set(arrival) == {
        "arrival_id",
        "person_uid",
        "full_name",
        "entity_id",
        "access_level",
        "home_changed_at",
        "config_entry_id",
    }
    return entry, data, event, arrival, fired


async def detection(hass):
    hass.states.async_set(CAMERA, "off")
    hass.states.async_set(CAMERA, "on")
    detection_id = f"{CAMERA}:{hass.states.get(CAMERA).last_changed.isoformat()}"
    assert (await call(hass, "record_detection", entity_id=CAMERA, detection_id=detection_id))["recorded"]
    return detection_id


def claim_data(arrival, detection_id, consumer=CONSUMER):
    return {k: arrival[k] for k in ["arrival_id", "person_uid", "config_entry_id"]} | {
        "detection_id": detection_id,
        "consumer_id": consumer,
        "expected_access_level": arrival["access_level"],
        "maximum_age": 180,
    }


async def test_registered_rename_duplicate_sse_and_atomic_claims(hass, aioclient_mock, freezer):
    entry, _, event, arrival, fired = await setup_arrival(hass, aioclient_mock, freezer, rename=True)
    coord = entry.runtime_data
    assert arrival["entity_id"] == "device_tracker.my_renamed_guest"
    for _ in range(3):
        await coord._on_event(event)
        await coord.async_refresh()
    await hass.async_block_till_done()
    assert len(fired) == 1
    pending = await call(hass, "get_pending_arrivals", consumer_id=CONSUMER)
    assert pending["arrivals"] == [arrival]
    did = await detection(hass)
    results = await asyncio.gather(*[call(hass, "claim_arrival", **claim_data(arrival, did)) for _ in range(8)])
    assert sum(r["claimed"] for r in results) == 1
    assert not (await call(hass, "get_pending_arrivals", consumer_id=CONSUMER))["arrivals"]
    assert (await call(hass, "record_detection", entity_id=CAMERA, detection_id=did))["recorded"]
    assert not (await call(hass, "claim_arrival", **claim_data(arrival, did)))["claimed"]
    assert (await call(hass, "claim_arrival", **claim_data(arrival, did, "lighting")))["claimed"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not coord.arrivals.records and coord.arrivals.expiry_cancel is None
    assert STORE not in hass.data
    assert not (await call(hass, "record_detection", entity_id=CAMERA, detection_id=did))["recorded"]
    assert STORE not in hass.data


@pytest.mark.parametrize("change", ["blocked", "access", "phone", "offline", "away", "timestamp", "missing"])
async def test_claim_revalidates_and_invalidated_arrivals_do_not_revive(hass, aioclient_mock, freezer, change):
    entry, data, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    did = await detection(hass)
    modified = deepcopy(data)
    p = modified["people"][0]
    if change == "blocked":
        p["blocked"] = True
    elif change == "access":
        p["access_level"] = "standard"
    elif change == "phone":
        p["tracked_device_id"] = 20
    elif change == "offline":
        p["devices"][0]["online"] = False
    elif change == "away":
        p["home"] = False
    elif change == "timestamp":
        p["home_changed_at"] = (dt_util.utcnow() + timedelta(seconds=1)).isoformat()
    else:
        modified["people"] = []
    entry.runtime_data.client.snapshot.return_value = modified
    await entry.runtime_data.async_refresh()
    assert not (await call(hass, "claim_arrival", **claim_data(arrival, did)))["claimed"]
    entry.runtime_data.client.snapshot.return_value = data
    await entry.runtime_data.async_refresh()
    assert not (await call(hass, "claim_arrival", **claim_data(arrival, did)))["claimed"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_claim_filters_freshness_and_detection_identity(hass, aioclient_mock, freezer):
    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    did = await detection(hass)
    params = claim_data(arrival, did)
    for changes in [
        {"person_uid": "someone_else"},
        {"config_entry_id": "another_entry"},
        {"expected_access_level": "standard"},
        {"detection_id": "invented"},
    ]:
        assert not (await call(hass, "claim_arrival", **(params | changes)))["claimed"]
    assert not (await call(hass, "get_pending_arrivals", access_level="standard"))["arrivals"]
    assert not (await call(hass, "get_pending_arrivals", config_entry_id="another_entry"))["arrivals"]
    hass.states.async_set(CAMERA, "off")
    assert not (await call(hass, "claim_arrival", **params))["claimed"]
    assert not (await call(hass, "record_detection", entity_id=CAMERA, detection_id=did))["recorded"]
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=331))
    await detection(hass)
    assert not (await call(hass, "get_pending_arrivals"))["arrivals"]
    freezer.move_to(dt_util.utcnow() + timedelta(seconds=600))
    entry.runtime_data.arrivals.cleanup(dt_util.utcnow())
    assert not entry.runtime_data.arrivals.records
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disconnect_reload_and_snapshot_only_never_emit(hass, aioclient_mock, freezer):
    entry, data, _, _, fired = await setup_arrival(hass, aioclient_mock, freezer)
    coord = entry.runtime_data
    await coord._on_connected(False)
    assert not coord.arrivals.records
    await coord._on_connected(True)
    await coord.async_refresh()
    assert not coord.arrivals.records
    await hass.async_block_till_done()
    assert len(fired) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    other, _ = await _setup(hass, aioclient_mock, snapshot=data)
    await hass.async_block_till_done()
    assert not other.runtime_data.arrivals.records
    assert len(fired) == 1
    assert await hass.config_entries.async_unload(other.entry_id)


async def test_expiration_callbacks_and_failure_paths(hass, aioclient_mock, freezer):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from custom_components.guest_wifi.arrival_actions import view
    from custom_components.guest_wifi.arrivals import MAX_DETECTIONS

    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    coord = entry.runtime_data
    did = await detection(hass)
    assert not (await call(hass, "record_detection", entity_id=CAMERA, detection_id="wrong"))["recorded"]
    store = hass.data[STORE]
    at = dt_util.utcnow()
    store.records = {str(i): (CAMERA, at, set()) for i in range(MAX_DETECTIONS)}
    assert not (await call(hass, "record_detection", entity_id=CAMERA, detection_id=did))["recorded"]
    store.records.clear()
    await detection(hass)
    coord.last_update_success = False
    assert not (await call(hass, "get_pending_arrivals"))["arrivals"]
    coord.last_update_success = True
    hass.states.async_set(arrival["entity_id"], "unavailable")
    assert view(coord, coord.arrivals.records[arrival["arrival_id"]]) is None
    # Suppress the ordinary polling timer so this exercises scheduled expiration directly.
    if coord._unsub_refresh:
        coord._unsub_refresh()
        coord._unsub_refresh = None
    freezer.move_to(at + timedelta(seconds=601))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert not coord.arrivals.records and coord.arrivals.expiry_cancel is None
    assert not store.records and store.cancel is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_portal_entry_isolation_and_shared_detection_consumption(hass, aioclient_mock, freezer):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry, data, event, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    other_url = "http://other-portal.test:8080"
    aioclient_mock.get(f"{other_url}/api/token", json={"can_change_access": False})
    aioclient_mock.get(f"{other_url}/api/snapshot", json=data)
    aioclient_mock.get(f"{other_url}/api/events", text=": ping\n\n")
    other = MockConfigEntry(domain=DOMAIN, data={"url": other_url, "token": "t"}, unique_id=other_url, minor_version=2)
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    coord = other.runtime_data
    coord._stream_task.cancel()
    await asyncio.gather(coord._stream_task, return_exceptions=True)
    coord._stream_task = None
    now = dt_util.utcnow()
    before = now - timedelta(seconds=301)
    baseline = deepcopy(data)
    baseline["people"][0].update(home=False, home_changed_at=(before - timedelta(seconds=1)).isoformat())
    baseline["people"][0]["devices"][0]["online"] = False
    coord.arrivals.connection(True, before)
    coord.arrivals.reconcile(baseline, before)
    coord.arrivals.proof(event, now)
    coord.client.snapshot = AsyncMock(return_value=data)
    await coord.async_refresh()
    await hass.async_block_till_done()
    other_pending = (await call(hass, "get_pending_arrivals", config_entry_id=other.entry_id, consumer_id=CONSUMER))[
        "arrivals"
    ]
    assert len(other_pending) == 1
    second = other_pending[0]
    assert second["arrival_id"] == arrival["arrival_id"]
    assert second["config_entry_id"] != arrival["config_entry_id"]
    assert second["entity_id"] != arrival["entity_id"]
    did = await detection(hass)
    results = await asyncio.gather(
        call(hass, "claim_arrival", **claim_data(arrival, did)),
        call(hass, "claim_arrival", **claim_data(second, did)),
    )
    assert sum(r["claimed"] for r in results) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert STORE in hass.data and coord.arrivals.records
    assert await hass.config_entries.async_unload(other.entry_id)
    assert STORE not in hass.data


@pytest.mark.parametrize(
    ("event_type", "device_id", "mac", "pending"),
    [
        ("device_offline", 2, "aa:bb:cc:00:00:02", True),
        ("device_updated", 2, "aa:bb:cc:00:00:02", True),
        ("device_revoked", 2, "aa:bb:cc:00:00:02", True),
        ("device_offline", 1, "aa:bb:cc:00:00:01", False),
        ("device_updated", 1, "aa:bb:cc:00:00:99", False),
        ("device_revoked", 99, "aa:bb:cc:00:00:01", False),
        ("device_revoked", None, "aa:bb:cc:00:00:02", False),
    ],
)
async def test_device_events_only_invalidate_tracked_or_ambiguous(
    hass, aioclient_mock, freezer, event_type, device_id, mac, pending
):
    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    coord = entry.runtime_data
    await coord._on_event({"type": event_type, "data": {"person_uid": "u1", "device_id": device_id, "mac": mac}})
    assert (await call(hass, "get_pending_arrivals"))["arrivals"] == ([arrival] if pending else [])
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_consumer_limit_keeps_existing_claims(hass, aioclient_mock, freezer):
    from custom_components.guest_wifi.arrivals import MAX_CONSUMERS_PER_RECORD

    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    did = await detection(hass)
    for index in range(MAX_CONSUMERS_PER_RECORD):
        assert (await call(hass, "claim_arrival", **claim_data(arrival, did, f"door_{index}")))["claimed"]
    assert (await call(hass, "claim_arrival", **claim_data(arrival, did))) == {
        "claimed": False,
        "reason": "consumer_capacity",
    }
    assert not (await call(hass, "claim_arrival", **claim_data(arrival, did, "door_0")))["claimed"]
    record = entry.runtime_data.arrivals.records[arrival["arrival_id"]]
    assert len(record.consumed) == len(hass.data[STORE].records[did][2]) == MAX_CONSUMERS_PER_RECORD
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("consumer", ["", "has spaces", "a" * 65])
async def test_consumer_id_validation(hass, aioclient_mock, freezer, consumer):
    import voluptuous as vol

    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    with pytest.raises(vol.Invalid):
        await call(hass, "get_pending_arrivals", consumer_id=consumer)
    with pytest.raises(vol.Invalid):
        await call(hass, "claim_arrival", **claim_data(arrival, "d" * 120, consumer))
    assert (await call(hass, "claim_arrival", **claim_data(arrival, "d" * 120, "c" * 64)))[
        "reason"
    ] == "detection_missing"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_detection_capacity_recovery_and_tombstone_preservation(hass, aioclient_mock, freezer):
    from custom_components.guest_wifi.arrivals import MAX_DETECTIONS, RETENTION

    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    old = await detection(hass)
    assert (await call(hass, "claim_arrival", **claim_data(arrival, old)))["claimed"]
    store = hass.data[STORE]
    at = dt_util.utcnow()
    store.records.update({f"other_{i}": (CAMERA, at, set()) for i in range(MAX_DETECTIONS - 1)})
    freezer.move_to(at + timedelta(seconds=1))
    hass.states.async_set(CAMERA, "off")
    hass.states.async_set(CAMERA, "on")
    did = f"{CAMERA}:{hass.states.get(CAMERA).last_changed.isoformat()}"
    assert await call(hass, "record_detection", entity_id=CAMERA, detection_id=did) == {
        "recorded": False,
        "reason": "detection_capacity",
    }
    assert store.records[old][2] == {CONSUMER}
    freezer.move_to(at + timedelta(seconds=RETENTION))
    await detection(hass)
    assert len(store.records) == 1 and old not in store.records
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_repeated_setup_and_unload_clears_entry_and_detection_store(hass, aioclient_mock):
    for _ in range(3):
        entry, _ = await _setup(hass, aioclient_mock)
        coord = entry.runtime_data
        await detection(hass)
        store = hass.data[STORE]
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert not coord.arrivals.people and coord.arrivals.expiry_cancel is None
        assert not store.records and store.cancel is None and STORE not in hass.data


async def test_detection_cleanup_keeps_newer_consumed_detection(hass, aioclient_mock, freezer):
    from custom_components.guest_wifi.arrivals import RETENTION

    entry, _, _, arrival, _ = await setup_arrival(hass, aioclient_mock, freezer)
    first = await detection(hass)
    first_at = dt_util.utcnow()
    freezer.move_to(first_at + timedelta(seconds=5))
    second = await detection(hass)
    assert (await call(hass, "claim_arrival", **claim_data(arrival, second)))["claimed"]
    freezer.move_to(first_at + timedelta(seconds=RETENTION))
    store = hass.data[STORE]
    store.cleanup(dt_util.utcnow())
    assert first not in store.records
    assert store.records[second][2] == {CONSUMER}
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("data", [None, [], {"person_uid": "unknown", "device_id": 1, "mac": None}])
async def test_malformed_sse_device_event_invalidates_without_throwing(hass, aioclient_mock, freezer, data):
    entry, _, _, _, _ = await setup_arrival(hass, aioclient_mock, freezer)
    await entry.runtime_data._on_event({"type": "device_offline", "data": data})
    assert not (await call(hass, "get_pending_arrivals"))["arrivals"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("portal_minimum", "elapsed", "expected"),
    [
        (0, 1, True),
        (10, 9, False),
        (10, 10, True),
        (None, 10, False),
        (True, 10, False),
        (-1, 10, False),
        (86401, 10, False),
    ],
)
async def test_portal_controls_verified_arrival_timing(
    hass, aioclient_mock, freezer, portal_minimum, elapsed, expected
):
    entry, *_ = await setup_arrival(
        hass, aioclient_mock, freezer, elapsed=elapsed, portal_minimum=portal_minimum, expected=expected
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_changed_portal_timing_clears_pending_arrivals(hass, aioclient_mock, freezer):
    entry, data, _, _, events = await setup_arrival(hass, aioclient_mock, freezer, elapsed=10, portal_minimum=10)
    assert (await call(hass, "get_pending_arrivals"))["arrivals"]
    coord = entry.runtime_data
    coord.client.snapshot.return_value = {**data, "arrival_minimum_away_seconds": None}
    await coord.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    assert not (await call(hass, "get_pending_arrivals"))["arrivals"]
    assert coord.arrivals.minimum_away == 300
    assert await hass.config_entries.async_unload(entry.entry_id)
