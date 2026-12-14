"""Count sensors: guests home, elevated and standard people, unidentified devices, pending approvals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import GuestWifiConfigEntry
from .const import AUTO_APPROVE_OFF, KIND_BIRTHDAY
from .entity import GuestWifiEntity


@dataclass(frozen=True, kw_only=True)
class CountDescription(SensorEntityDescription):
    value: Callable[[dict], int]
    attrs: Callable[[dict], dict]


def _home(data: dict) -> list[dict]:
    return sorted((p for p in data.get("people", []) if p.get("home")), key=lambda p: p["name"])


def _at_level(data: dict, elevated: bool) -> list[dict]:
    """People at one access level. A person without one (an older portal) is standard."""
    return [p for p in data.get("people", []) if (p.get("access_level") == "elevated") is elevated]


def _home_at_level(data: dict, elevated: bool) -> list[dict]:
    """People at one access level who are home (their tracked phone is on the guest network)."""
    return [p for p in _at_level(data, elevated) if p.get("home")]


def _level_attrs(data: dict, elevated: bool) -> dict:
    everyone = _at_level(data, elevated)
    return {
        "names": sorted(p["name"] for p in everyone if p.get("home")),
        "registered": len(everyone),
        "registered_names": sorted(p["name"] for p in everyone),
    }


PASSKEY_ATTRS = ("id", "person_name", "credential_name", "kind", "created_at", "expires_at", "admin_url")


def _pending_passkeys(data: dict) -> list[dict]:
    """Pending passkey requests. A portal without passkeys has no such key."""
    return list((data.get("passkeys") or {}).get("pending") or [])


SENSORS = (
    CountDescription(
        key="guests_home",
        name="Guests home",
        icon="mdi:account-group",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="guests",
        value=lambda d: d["status"]["guests_home"],
        attrs=lambda d: {
            "names": d["status"]["guests_home_names"],
            "elevated_names": sorted(p["name"] for p in _home(d) if p.get("access_level") == "elevated"),
            "guests": [{"name": p["name"], "access_level": p.get("access_level", "standard")} for p in _home(d)],
        },
    ),
    CountDescription(
        key="elevated_people",
        name="Elevated people",
        icon="mdi:account-star",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="people",
        value=lambda d: len(_home_at_level(d, elevated=True)),
        attrs=lambda d: _level_attrs(d, elevated=True),
    ),
    CountDescription(
        key="standard_people",
        name="Standard people",
        icon="mdi:account",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="people",
        value=lambda d: len(_home_at_level(d, elevated=False)),
        attrs=lambda d: _level_attrs(d, elevated=False),
    ),
    CountDescription(
        key="unidentified",
        name="Unidentified devices",
        icon="mdi:help-network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="devices",
        value=lambda d: len(d.get("unidentified", [])),
        attrs=lambda d: {
            "devices": [{"mac": u["mac"], "ip": u["ip"], "sources": u["sources"]} for u in d.get("unidentified", [])]
        },
    ),
    CountDescription(
        key="pending_approvals",
        name="Pending approvals",
        icon="mdi:account-clock",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="requests",
        value=lambda d: len(d.get("approvals", [])),
        attrs=lambda d: {
            "requests": [
                {
                    "request_id": a["request_id"],
                    "contact_name": a["contact_name"],
                    "entered_birthday": a["entered_birthday"],
                    "created_at": a["created_at"],
                    "contact_uids": a["contact_uids"],
                    "kind": a.get("kind") or KIND_BIRTHDAY,
                    "entered_name": a.get("entered_name"),
                    "entered_phone": a.get("entered_phone"),
                }
                for a in d.get("approvals", [])
            ],
            "auto_approve": {**AUTO_APPROVE_OFF, **(d.get("auto_approve") or {})},
        },
    ),
    CountDescription(
        key="pending_passkeys",
        name="Pending passkeys",
        icon="mdi:key-chain",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="requests",
        value=lambda d: len(_pending_passkeys(d)),
        attrs=lambda d: {"requests": [{key: p.get(key) for key in PASSKEY_ATTRS} for p in _pending_passkeys(d)]},
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: GuestWifiConfigEntry, add: AddEntitiesCallback) -> None:
    add(CountSensor(entry.runtime_data, desc) for desc in SENSORS)


class CountSensor(GuestWifiEntity, SensorEntity):
    entity_description: CountDescription

    def __init__(self, coordinator, description: CountDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{description.key}"

    @property
    def native_value(self) -> int | None:
        return self.entity_description.value(self.coordinator.data) if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict:
        d = self.coordinator.data
        if not d:
            return {}
        return {
            **self.entity_description.attrs(d),
            "live_updates": self.coordinator.connected,
            "can_change_access": self.coordinator.can_change_access,
        }
