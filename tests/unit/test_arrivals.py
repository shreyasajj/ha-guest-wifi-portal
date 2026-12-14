"""Arrival state machine tests use real portal-shaped people and event payloads."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.guest_wifi.arrivals import MAX_ARRIVALS_PER_ENTRY, RETENTION, ArrivalLedger, timestamp

START = datetime(2026, 12, 14, 12, tzinfo=UTC)


def person(uid="u1", home=False, at=START):
    return {
        "person_uid": uid,
        "name": "Guest",
        "home": home,
        "home_changed_at": at.isoformat(),
        "blocked": False,
        "access_level": "elevated",
        "tracked_device_mac": uid,
        "tracked_device_id": 1,
        "devices": [
            {
                "device_id": 1,
                "person_uid": uid,
                "mac": uid,
                "type": "phone",
                "online": home,
                "revoked": False,
                "blocked": False,
            }
        ],
    }


def seed(*people, minimum_away=300):
    ledger = ArrivalLedger(minimum_away)
    ledger.connection(True, START)
    assert ledger.reconcile({"people": list(people or [person()])}, START) == []
    return ledger


def arrive(ledger, p=None, seconds=301, proof=True):
    now = START + timedelta(seconds=seconds)
    p = deepcopy(p or person())
    p.update(home=True, home_changed_at=now.isoformat())
    p["devices"][0]["online"] = True
    event = {
        "at": now.isoformat(),
        "data": {"person_uid": p["person_uid"], "home": True, "device_mac": p["tracked_device_mac"]},
    }
    if proof:
        ledger.proof(event, now)
    return ledger.reconcile({"people": [p]}, now), p, now, event


def test_genuine_arrival_duplicate_events_snapshots_and_expiry():
    ledger = seed()
    arrivals, p, now, event = arrive(ledger)
    assert len(arrivals) == 1
    record = arrivals[0]
    assert ledger.valid(record, now, 180, "door")
    for _ in range(3):
        ledger.proof(event, now)
        assert not ledger.reconcile({"people": [p]}, now)
    ledger.cleanup(now + timedelta(seconds=RETENTION + 1))
    assert not ledger.records
    assert not ledger.reconcile({"people": [p]}, now + timedelta(seconds=RETENTION + 1))


def test_away_continuity_survives_repeated_snapshots():
    ledger = seed()
    for seconds in [30, 90, 150, 250]:
        ledger.reconcile({"people": [person()]}, START + timedelta(seconds=seconds))
    assert len(arrive(ledger)[0]) == 1


@pytest.mark.parametrize("seconds", [0, 20, 299, 900])
def test_temporary_disconnect_does_not_create_arrival(seconds):
    assert not arrive(seed(), seconds=seconds)[0]


def test_departure_return_new_identifier():
    ledger = seed()
    first, _p, now, _ = arrive(ledger)
    away = person(at=now + timedelta(seconds=10))
    ledger.reconcile({"people": [away]}, now + timedelta(seconds=10))
    assert not ledger.records
    second, _, _, _ = arrive(ledger, away, seconds=612)
    assert second[0].arrival_id != first[0].arrival_id


@pytest.mark.parametrize(
    "change",
    [
        {"access_level": "standard"},
        {"access_level": "unknown"},
        {"blocked": True},
        {"tracked_device_mac": "new"},
        {"tracked_device_id": 2},
        {"tracked_device_mac": None},
    ],
)
def test_identity_changes_never_arrive_and_invalidate(change):
    ledger = seed()
    p = person()
    p.update(change)
    assert not arrive(ledger, p)[0]
    ledger = seed()
    arrivals, p, now, _ = arrive(ledger)
    p.update(change)
    ledger.reconcile({"people": [p]}, now)
    assert not ledger.records
    assert not ledger.valid(arrivals[0], now, 180, "door")


def test_unblocking_promotions_and_attribute_updates():
    blocked = person()
    blocked["blocked"] = True
    ledger = seed(blocked)
    assert not arrive(ledger)[0]
    ledger = seed()
    arrivals, p, now, _ = arrive(ledger)
    p.update(name="Renamed", email="private@example.test")
    assert not ledger.reconcile({"people": [p]}, now)
    assert ledger.records[arrivals[0].arrival_id] is arrivals[0]


def test_startup_reload_snapshot_recovery_and_replayed_proofs():
    for proof in [False, True]:
        ledger = seed(person(home=True))
        assert not arrive(ledger, proof=proof)[0]
    ledger = seed()
    assert not arrive(ledger, proof=False)[0]
    ledger = seed()
    ledger.connection(False, START)
    assert not arrive(ledger)[0]
    ledger.connection(True, START + timedelta(seconds=302))
    assert not arrive(ledger)[0]
    ledger.clear()
    assert not ledger.people and not ledger.records and not ledger.proofs and not ledger.away_since


def test_multi_guest_independence_and_consumers():
    ledger = seed(person("u1"), person("u2"))
    now = START + timedelta(seconds=301)
    people = [person(uid, True, now) for uid in ["u1", "u2"]]
    for p in people:
        ledger.proof(
            {
                "at": now.isoformat(),
                "data": {"person_uid": p["person_uid"], "home": True, "device_mac": p["person_uid"]},
            },
            now,
        )
    arrivals = ledger.reconcile({"people": people}, now)
    assert len(arrivals) == 2
    arrivals[0].consumed.add("door")
    assert not ledger.valid(arrivals[0], now, 180, "door")
    assert ledger.valid(arrivals[0], now, 180, "lights")
    assert ledger.valid(arrivals[1], now, 180, "door")
    ledger.reconcile({"people": [people[1]]}, now)
    assert len(ledger.records) == 1


def test_stale_presence_future_timestamp_invalid_phone_and_bounded_records():
    ledger = seed()
    arrivals, _, now, _ = arrive(ledger)
    assert not ledger.valid(arrivals[0], now + timedelta(seconds=331), 180, "door")
    assert not ledger.valid(arrivals[0], now - timedelta(seconds=1), 180, "door")
    for field, value in [("revoked", True), ("blocked", True), ("type", "other"), ("online", False)]:
        p = person()
        p["devices"][0][field] = value
        if field == "online":
            ledger = seed()
            _, p, now, _event = arrive(ledger)
            p["devices"][0][field] = value
            ledger.reconcile({"people": [p]}, now)
            assert not ledger.records
        else:
            assert not arrive(seed(), p)[0]
    ledger = seed()
    # Capacity exhaustion fails closed; it never evicts an unexpired consumed record.
    from custom_components.guest_wifi.arrivals import Arrival

    at = START + timedelta(seconds=301)
    ledger.records = {str(i): Arrival(str(i), at, ()) for i in range(MAX_ARRIVALS_PER_ENTRY)}
    assert not arrive(ledger)[0]


@pytest.mark.parametrize("value", [None, 1, "", "bad", "2026-12-14T12:00:00"])
def test_timestamp_rejects_invalid_or_naive(value):
    assert timestamp(value) is None


@pytest.mark.parametrize("error", [ValueError, TypeError])
def test_timestamp_parser_failure_is_closed(monkeypatch, error):
    from custom_components.guest_wifi import arrivals

    def fail(_value):
        raise error

    monkeypatch.setattr(arrivals.dt_util, "parse_datetime", fail)
    assert timestamp("invalid") is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("blocked", None),
        ("blocked", "false"),
        ("blocked", 0),
        ("blocked", True),
        ("person_uid", "different"),
        ("device_id", True),
        ("device_id", None),
        ("mac", None),
    ],
)
def test_rejects_malformed_phone_authorization(field, value):
    from custom_components.guest_wifi.arrivals import phone

    p = person()
    p["devices"][0][field] = value
    assert phone(p) is None
    del p["devices"][0]["blocked"]
    assert phone(p) is None


def test_other_device_change_does_not_reset_away_duration():
    ledger = seed()
    ledger.invalidate_device({"person_uid": "u1", "device_id": 92, "mac": "aa:bb:cc:00:00:92"})
    assert len(arrive(ledger)[0]) == 1


def test_capacity_recovers_without_evicting_unexpired_arrivals():
    from custom_components.guest_wifi.arrivals import Arrival

    ledger = seed()
    for i in range(MAX_ARRIVALS_PER_ENTRY):
        record = Arrival(f"other_{i}", START - timedelta(seconds=400), ())
        record.consumed.add("front_door")
        ledger.records[record.arrival_id] = record
    ledger.cleanup(START)
    assert len(ledger.records) == MAX_ARRIVALS_PER_ENTRY
    assert all("front_door" in record.consumed for record in ledger.records.values())
    assert len(arrive(ledger)[0]) == 1
    assert len(ledger.records) == 1


def test_old_sse_proof_is_pruned_after_expiry():
    ledger = seed()
    ledger.proof({"at": START.isoformat(), "data": {"person_uid": "u1", "home": True, "device_mac": "u1"}}, START)
    assert "u1" in ledger.proofs
    ledger.cleanup(START + timedelta(seconds=91))
    assert not ledger.proofs


def test_cleanup_keeps_newer_arrival_and_consumption():
    from custom_components.guest_wifi.arrivals import Arrival

    ledger = seed()
    old = Arrival("older", START - timedelta(seconds=RETENTION), ())
    new = Arrival("newer", START, ())
    new.consumed.add("front_door")
    ledger.records.update({r.arrival_id: r for r in (old, new)})
    ledger._record_ids.update({r.person_uid: r.arrival_id for r in (old, new)})
    ledger.cleanup(START)
    assert ledger.records == {new.arrival_id: new}
    assert ledger._record_ids == {new.person_uid: new.arrival_id}
    assert new.consumed == {"front_door"}


@pytest.mark.parametrize(
    ("payload", "invalidated"),
    [
        ({"person_uid": "u1", "device_id": 1, "mac": "aa:bb:cc:00:00:01"}, {"u1"}),
        ({"device_id": 1, "mac": "AA:BB:CC:00:00:01"}, {"u1"}),
        ({"person_uid": "missing", "device_id": 1, "mac": "aa:bb:cc:00:00:01"}, {"u1"}),
        ({"person_uid": "u2", "device_id": 1, "mac": "aa:bb:cc:00:00:01"}, {"u1"}),
        ({"person_uid": "u2", "device_id": 1, "mac": "aa:bb:cc:00:00:02"}, {"u1", "u2"}),
        ({"person_uid": "u1", "device_id": 7, "mac": "aa:bb:cc:00:00:07"}, set()),
        ({"person_uid": [], "device_id": 7, "mac": "aa:bb:cc:00:00:01"}, {"u1"}),
        ({"person_uid": {}, "device_id": 1, "mac": []}, {"u1"}),
        ({"person_uid": "u2", "device_id": True, "mac": "invalid"}, {"u2"}),
        ({"person_uid": "missing", "device_id": [], "mac": "invalid"}, {"u1", "u2"}),
        ({}, {"u1", "u2"}),
    ],
)
def test_device_invalidation_resolves_owners_independently(payload, invalidated):
    people = [person("u1"), person("u2")]
    for number, guest in enumerate(people, 1):
        mac = f"aa:bb:cc:00:00:0{number}"
        guest.update(tracked_device_id=number, tracked_device_mac=mac)
        guest["devices"][0].update(device_id=number, mac=mac)

    ledger = seed(*people)
    ledger.invalidate_device(payload)
    assert ledger.away_since.keys() == {"u1", "u2"} - invalidated

    ledger = seed(*people)
    now = START + timedelta(seconds=301)
    people = deepcopy(people)
    for guest in people:
        guest.update(home=True, home_changed_at=now.isoformat())
        guest["devices"][0]["online"] = True
        ledger.proof(
            {
                "at": now.isoformat(),
                "data": {"person_uid": guest["person_uid"], "home": True, "device_mac": guest["tracked_device_mac"]},
            },
            now,
        )
    assert len(ledger.reconcile({"people": people}, now)) == 2
    ledger.invalidate_device(payload)
    assert {record.person_uid for record in ledger.records.values()} == {"u1", "u2"} - invalidated


def test_phone_index_follows_snapshot_replacement_and_removal():
    ledger = seed()
    ledger.reconcile({"people": [person("u2")]}, START)
    ledger.invalidate_device({"person_uid": "u1", "device_id": 1, "mac": "aa:bb:cc:ff:ff:ff"})
    assert not ledger.away_since
    ledger.reconcile({"people": []}, START)
    assert not ledger._phone_owners
