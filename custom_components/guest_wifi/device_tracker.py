"""One device_tracker per person, on a Home Assistant device of their own.

The state follows their tracked phone. Their access level and all their devices are attributes.
"""

from __future__ import annotations

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.components.zone import ENTITY_ID_HOME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import GuestWifiConfigEntry
from .const import DOMAIN
from .entity import GuestWifiEntity, hub_device_info, person_entity_id, person_unique_id, track_new

DEVICE_KEYS = ("label", "type", "mac", "current_ip", "online", "last_seen", "device_id")


async def async_setup_entry(hass: HomeAssistant, entry: GuestWifiConfigEntry, add: AddEntitiesCallback) -> None:
    coord = entry.runtime_data

    devices = dr.async_get(hass)
    # Registered here so each person's device can point at it, whichever platform is set up first.
    hub = devices.async_get_or_create(config_entry_id=entry.entry_id, **hub_device_info(coord))

    def forget(uid: str) -> None:
        # The person's own device has nothing left on it once the tracker is gone.
        identifier = (DOMAIN, person_unique_id(entry.entry_id, uid))
        if device := devices.async_get_device_by_identifier(identifier, entry.entry_id):
            devices.async_remove_device(device.id)

    entry.async_on_unload(
        track_new(
            coord,
            add,
            lambda d: [p["person_uid"] for p in d.get("people", [])],
            lambda uid: PersonTracker(coord, uid, hub.id),
            on_removed=forget,
        )
    )


def _device_view(device: dict) -> dict:
    return {("ip" if key == "current_ip" else key): device.get(key) for key in DEVICE_KEYS}


class PersonTracker(GuestWifiEntity, TrackerEntity):
    """Home or away from the person's tracked phone; unknown while they have no phone registered."""

    _attr_icon = "mdi:account"
    _attr_name = None  # the entity is the person's device, so it carries the device's name

    def __init__(self, coordinator, person_uid: str, hub_device_id: str) -> None:
        super().__init__(coordinator)
        self._uid = person_uid
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = person_unique_id(entry_id, person_uid)
        name = (self._person or {}).get("name") or person_uid
        # Only a suggestion: an entity that is already registered keeps the ID it has.
        self.entity_id = person_entity_id(name)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=name,  # shown as the entity's name too; the entity ID keeps its guest_portal_person_ prefix
            manufacturer="Guest Wi-Fi Portal",
            model="Guest",
            via_device_id=hub_device_id,
        )
        self._device_name = name

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow a renamed contact: the device (and so the entity) takes the new name, the entity ID stays."""
        name = (self._person or {}).get("name")
        if name and name != self._device_name and self.device_entry:
            self._device_name = name
            dr.async_get(self.hass).async_update_device(self.device_entry.id, name=name)
        super()._handle_coordinator_update()

    @property
    def _person(self) -> dict | None:
        return next((p for p in (self.coordinator.data or {}).get("people", []) if p["person_uid"] == self._uid), None)

    @property
    def _devices(self) -> list[dict]:
        return [d for d in (self._person or {}).get("devices", []) if not d.get("revoked")]

    @property
    def _tracked(self) -> dict | None:
        mac = (self._person or {}).get("tracked_device_mac")
        return next((d for d in self._devices if d["mac"] == mac), None) if mac else None

    @property
    def available(self) -> bool:
        return super().available and self._person is not None

    @property
    def source_type(self) -> SourceType:
        return SourceType.ROUTER

    @property
    def in_zones(self) -> list[str] | None:
        """In the home zone, in no zone (not_home), or None: nothing to go by, so the state is unknown."""
        p = self._person
        if not p or not p.get("tracked_device_mac"):
            # Nothing to track. "unknown" (not "unavailable") so the attributes stay readable.
            return None
        return [ENTITY_ID_HOME] if p["home"] and not p["blocked"] else []

    @property
    def latitude(self) -> float | None:
        return None

    @property
    def longitude(self) -> float | None:
        return None

    @property
    def extra_state_attributes(self) -> dict:
        p = self._person or {}
        tracked = self._tracked
        level = p.get("access_level", "standard")
        return {
            "person_uid": self._uid,
            "full_name": p.get("name"),
            "access_level": level,
            "elevated": level == "elevated",
            "phone": (p.get("phones") or [None])[0],
            "phones": p.get("phones"),
            "email": p.get("email"),
            "tracked_device": _device_view(tracked) if tracked else None,
            "other_devices": [_device_view(d) for d in self._devices if d is not tracked],
            "tracked_device_mac": p.get("tracked_device_mac"),
            "ip": tracked["current_ip"] if tracked else None,
            "device_count": len(self._devices),
            "blocked": p.get("blocked"),
            "home_changed_at": p.get("home_changed_at"),
        }
