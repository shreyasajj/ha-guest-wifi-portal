"""Shared entity base + helper that adds and removes entities as people come and go."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import GuestWifiCoordinator


def person_unique_id(entry_id: str, person_uid: str) -> str:
    """Unique ID of a person's tracker, and the identifier of their device. Follows the contact, not the name."""
    return f"{entry_id}_person_{person_uid}"


def person_uid_of(entry_id: str, unique_id: str) -> str | None:
    prefix = person_unique_id(entry_id, "")
    return unique_id[len(prefix) :] if unique_id.startswith(prefix) else None


def person_entity_id(name: str) -> str:
    """device_tracker.guest_portal_person_<name>. Home Assistant adds _2, _3 for people with the same name."""
    return f"device_tracker.guest_portal_person_{slugify(name) or 'unnamed'}"


class GuestWifiEntity(CoordinatorEntity[GuestWifiCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: GuestWifiCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = hub_device_info(coordinator)


def hub_device_info(coordinator: GuestWifiCoordinator) -> DeviceInfo:
    """The portal itself: the count sensors live here and every person's device hangs off it."""
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.entry.entry_id)},
        name="Guest Wi-Fi",
        manufacturer="Guest Wi-Fi Portal",
        configuration_url=coordinator.client._url + "/admin",
    )


def track_new(
    coordinator: GuestWifiCoordinator,
    add_entities: Callable,
    keys: Callable[[dict], Iterable[str]],
    factory: Callable[[str], object],
    on_removed: Callable[[str], None] | None = None,
) -> Callable[[], None]:
    """Add one entity per key when it shows up in coordinator data, and remove it when it's gone.

    A person leaves the data when the portal revokes or removes them. Their entity is then
    deleted from the entity registry instead of lingering as "unavailable". If it comes back later
    (the person signs in again) it's added again. Nothing is removed while the portal is unreachable.
    """
    known: dict[str, object] = {}

    def _check() -> None:
        if not coordinator.last_update_success:
            return
        current = set(keys(coordinator.data or {}))
        new = [k for k in current if k not in known]
        if new:
            entities = {k: factory(k) for k in new}
            known.update(entities)
            add_entities(list(entities.values()))
        gone = [k for k in known if k not in current]
        if gone:
            registry = er.async_get(coordinator.hass)
            for k in gone:
                entity = known.pop(k)
                entity_id = getattr(entity, "entity_id", None)
                if entity_id and registry.async_get(entity_id):
                    registry.async_remove(entity_id)
                if on_removed:
                    on_removed(k)

    _check()
    return coordinator.async_add_listener(_check)
