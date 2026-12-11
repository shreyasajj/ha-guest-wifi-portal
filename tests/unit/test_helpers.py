"""Pure functions and constants of the integration, called directly. No Home Assistant core."""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.guest_wifi.const import (
    ACCESS_LEVELS,
    ACTION_PREFIX,
    ACTIONS,
    AUTO_APPROVE_OFF,
    DOMAIN,
    EVENT_MAP,
)
from custom_components.guest_wifi.coordinator import GuestWifiCoordinator
from custom_components.guest_wifi.device_tracker import DEVICE_KEYS, _device_view
from custom_components.guest_wifi.entity import person_entity_id, person_uid_of, person_unique_id
from custom_components.guest_wifi.sensor import SENSORS

INTEGRATION = Path(__file__).parents[2] / "custom_components" / DOMAIN


# ------------------------------------------------------------------ entity.py
def test_person_unique_id_round_trips():
    unique_id = person_unique_id("entry1", "contact-uid-42")
    assert unique_id == "entry1_person_contact-uid-42"
    assert person_uid_of("entry1", unique_id) == "contact-uid-42"


@pytest.mark.parametrize(
    "unique_id",
    [
        "entry2_person_contact-uid-42",  # another config entry's person
        "entry1_guests_home",  # a count sensor of this entry
        "entry1_device_aabbcc000002",  # a 1.1 per-device sensor
    ],
)
def test_person_uid_of_other_unique_ids(unique_id):
    assert person_uid_of("entry1", unique_id) is None


@pytest.mark.parametrize(
    ("name", "entity_id"),
    [
        ("Maya Chen", "device_tracker.guest_portal_person_maya_chen"),
        ("Zoë O'Brien-Lee", "device_tracker.guest_portal_person_zoe_o_brien_lee"),
        ("", "device_tracker.guest_portal_person_unnamed"),
        ("!!!", "device_tracker.guest_portal_person_unknown"),  # Home Assistant's slugify of nothing usable
    ],
)
def test_person_entity_id(name, entity_id):
    assert person_entity_id(name) == entity_id


# ------------------------------------------------------------------- const.py
def test_every_portal_event_has_a_guest_wifi_event():
    assert all(name.startswith(f"{DOMAIN}_") for name in EVENT_MAP.values())
    assert len(set(EVENT_MAP.values())) == len(EVENT_MAP)  # no two portal events share an HA event


def test_actions_are_listed_longest_first():
    """An action that another one starts with must come after it, or the shorter one would match first."""
    for i, action in enumerate(ACTIONS):
        assert not any(other.startswith(action) for other in ACTIONS[i + 1 :]), action
    assert ":" not in ACTION_PREFIX and not any(":" in action for action in ACTIONS)  # actions split on ":"


def test_auto_approve_off_and_access_levels():
    assert AUTO_APPROVE_OFF == {"active": False, "until": None, "kinds": []}
    assert ACCESS_LEVELS == ("standard", "elevated")


# ----------------------------------------------------------------- sensor.py
DATA = {
    "status": {"guests_home": 2, "guests_home_names": ["Ana", "Ben"]},
    "people": [
        {"name": "Ben", "home": True},
        {"name": "Ana", "home": True, "access_level": "elevated"},
        {"name": "Cy", "home": False, "access_level": "elevated"},
    ],
    "unidentified": [{"mac": "de:ad:be:ef:00:01", "ip": None, "sources": ["zone", "session"], "session_id": "s"}],
    "approvals": [
        {
            "request_id": "r1",
            "contact_name": "Sam",
            "entered_birthday": "1990-02-03",
            "created_at": "2026-11-10T10:00:00Z",
            "contact_uids": ["u9"],
            "mac": "aa:bb:cc:00:00:09",
        },
        {
            "request_id": "r2",
            "kind": "new_contact",
            "contact_name": "Alex Kim",
            "entered_name": "Alex Kim",
            "entered_phone": "+14155550199",
            "entered_birthday": "1988-07-14",
            "created_at": "2026-11-10T10:05:00Z",
            "contact_uids": [],
        },
    ],
    "auto_approve": {"active": True, "until": "2026-11-10T22:00:00Z"},
}

SENSOR = {description.key: description for description in SENSORS}


def test_guests_home_sensor():
    guests = SENSOR["guests_home"]
    assert guests.value(DATA) == 2
    assert guests.attrs(DATA) == {
        "names": ["Ana", "Ben"],
        "elevated_names": ["Ana"],  # Cy is elevated but away
        "guests": [{"name": "Ana", "access_level": "elevated"}, {"name": "Ben", "access_level": "standard"}],
    }


def test_access_level_sensors():
    # Ben has no access_level (an older portal): he counts as standard.
    # Only people who are home count: Cy is elevated but away.
    assert SENSOR["elevated_people"].value(DATA) == 1
    assert SENSOR["elevated_people"].attrs(DATA) == {
        "names": ["Ana"],
        "registered": 2,
        "registered_names": ["Ana", "Cy"],
    }
    assert SENSOR["standard_people"].value(DATA) == 1
    assert SENSOR["standard_people"].attrs(DATA) == {"names": ["Ben"], "registered": 1, "registered_names": ["Ben"]}


@pytest.mark.parametrize("data", [{"people": []}, {}])
def test_access_level_sensors_without_people(data):
    for key in ("elevated_people", "standard_people"):
        assert SENSOR[key].value(data) == 0
        assert SENSOR[key].attrs(data) == {"names": [], "registered": 0, "registered_names": []}


def test_unidentified_sensor():
    unidentified = SENSOR["unidentified"]
    assert unidentified.value(DATA) == 1
    assert unidentified.attrs(DATA) == {
        "devices": [{"mac": "de:ad:be:ef:00:01", "ip": None, "sources": ["zone", "session"]}]
    }


def test_pending_approvals_sensor():
    pending = SENSOR["pending_approvals"]
    assert pending.value(DATA) == 2
    attrs = pending.attrs(DATA)
    assert attrs["requests"] == [
        {
            "request_id": "r1",
            "contact_name": "Sam",
            "entered_birthday": "1990-02-03",
            "created_at": "2026-11-10T10:00:00Z",
            "contact_uids": ["u9"],
            "kind": "birthday",  # an older portal sends no kind
            "entered_name": None,
            "entered_phone": None,
        },
        {
            "request_id": "r2",
            "contact_name": "Alex Kim",
            "entered_birthday": "1988-07-14",
            "created_at": "2026-11-10T10:05:00Z",
            "contact_uids": [],
            "kind": "new_contact",
            "entered_name": "Alex Kim",
            "entered_phone": "+14155550199",
        },
    ]
    # Keys the portal leaves out fall back to "off".
    assert attrs["auto_approve"] == {"active": True, "until": "2026-11-10T22:00:00Z", "kinds": []}


@pytest.mark.parametrize("auto_approve", [None, {}])
def test_pending_approvals_without_auto_approve(auto_approve):
    data = {"approvals": [], "auto_approve": auto_approve}
    assert SENSOR["pending_approvals"].value(data) == 0
    assert SENSOR["pending_approvals"].attrs(data) == {"requests": [], "auto_approve": AUTO_APPROVE_OFF}


PASSKEY = {
    "id": "pk-1",
    "person_uid": "u1",
    "person_name": "Maya Chen",
    "credential_name": "Phone",
    "kind": "first",
    "status": "pending",
    "confirm_code": "123456",
    "created_at": "2026-11-10T10:00:00Z",
    "expires_at": "2026-11-10T10:10:00Z",
    "admin_url": "https://admin.test/p/pk-1",
}


def test_pending_passkeys_sensor_lists_only_the_agreed_attributes():
    sensor = SENSOR["pending_passkeys"]
    data = {"passkeys": {"pending": [PASSKEY]}}
    assert sensor.value(data) == 1
    assert sensor.attrs(data) == {
        "requests": [
            {
                "id": "pk-1",
                "person_name": "Maya Chen",
                "credential_name": "Phone",
                "kind": "first",
                "created_at": "2026-11-10T10:00:00Z",
                "expires_at": "2026-11-10T10:10:00Z",
                "admin_url": "https://admin.test/p/pk-1",
            }
        ]
    }  # no confirm code, no person uid


@pytest.mark.parametrize("data", [{}, {"passkeys": None}, {"passkeys": {}}, {"passkeys": {"pending": None}}])
def test_pending_passkeys_sensor_without_passkeys(data):
    assert SENSOR["pending_passkeys"].value(data) == 0
    assert SENSOR["pending_passkeys"].attrs(data) == {"requests": []}


def test_passkey_events_are_mapped_and_none_can_decide():
    passkey_events = {k: v for k, v in EVENT_MAP.items() if "passkey" in k}
    assert set(passkey_events) == {
        "passkey_requested",
        "passkey_approved",
        "passkey_denied",
        "passkey_expired",
        "passkey_cancelled",
        "passkey_revoked",
        "passkeys_reset",
    }
    assert all(v == f"guest_wifi_{k}" for k, v in passkey_events.items())
    assert not any("passkey" in action.lower() for action in ACTIONS)


def test_list_sensors_count_zero_when_the_portal_leaves_the_list_out():
    assert SENSOR["unidentified"].value({}) == 0 and SENSOR["unidentified"].attrs({}) == {"devices": []}
    assert SENSOR["pending_approvals"].value({}) == 0


# ---------------------------------------------------------- device_tracker.py
def test_device_view_renames_current_ip_and_keeps_only_the_listed_keys():
    device = {
        "device_id": 1,
        "mac": "aa:bb:cc:00:00:01",
        "type": "phone",
        "label": "Phone",
        "current_ip": "10.0.20.5",
        "online": True,
        "last_seen": "2026-11-10T10:00:00Z",
        "person_uid": "u1",
        "revoked": False,
    }
    assert _device_view(device) == {
        "label": "Phone",
        "type": "phone",
        "mac": "aa:bb:cc:00:00:01",
        "ip": "10.0.20.5",
        "online": True,
        "last_seen": "2026-11-10T10:00:00Z",
        "device_id": 1,
    }
    assert _device_view({}) == {("ip" if key == "current_ip" else key): None for key in DEVICE_KEYS}


# ------------------------------------------------------------- coordinator.py
@pytest.mark.parametrize(
    ("option", "targets"),
    [
        (None, []),
        ("", []),
        ("notify.mobile_app_phone", [("notify", "mobile_app_phone")]),
        ("mobile_app_phone", [("notify", "mobile_app_phone")]),  # the notify. prefix is optional
        (
            " notify.mobile_app_a , ,script.page_me,mobile_app_b ",
            [("notify", "mobile_app_a"), ("script", "page_me"), ("notify", "mobile_app_b")],
        ),
    ],
)
def test_notify_targets(option, targets):
    coordinator = SimpleNamespace(entry=SimpleNamespace(options={} if option is None else {"notify_service": option}))
    assert GuestWifiCoordinator._notify_targets(coordinator) == targets


# ------------------------------------------------------------------ packaging
def test_brand_icons_are_shipped_at_the_sizes_home_assistant_expects():
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        data = (INTEGRATION / "brand" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height, _depth, colour_type = struct.unpack(">IIBB", data[16:26])
        assert (width, height) == (size, size), name
        assert colour_type == 6, name  # RGBA: the rounded corners are transparent
