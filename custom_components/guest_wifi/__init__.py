"""Guest Wi-Fi portal integration (OPNsense captive portal + Nextcloud contacts)."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PortalClient, PortalConflict, PortalError, PortalForbidden, PortalNotFound
from .arrival_actions import register_arrival_actions, unload_detections
from .const import (
    ACCESS_LEVELS,
    CONF_TOKEN,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
    KIND_NEW_CONTACT,
    SERVICE_SET_ACCESS_LEVEL,
)
from .coordinator import GuestWifiCoordinator, passkey_store
from .entity import person_entity_id, person_uid_of

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR]

type GuestWifiConfigEntry = ConfigEntry[GuestWifiCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: GuestWifiConfigEntry) -> bool:
    client = PortalClient(
        async_get_clientsession(hass, verify_ssl=entry.data.get(CONF_VERIFY_SSL, True)),
        entry.data[CONF_URL],
        entry.data[CONF_TOKEN],
        entry.data.get(CONF_VERIFY_SSL, True),
    )
    coordinator = GuestWifiCoordinator(hass, entry, client)
    try:
        coordinator.can_change_access = await client.can_change_access()
    except PortalError:
        pass  # the first refresh below reports an unreachable portal or a rejected token
    await coordinator.async_load_passkeys()  # before the first snapshot is processed
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.start()
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    register_arrival_actions(hass)
    if coordinator.can_change_access:
        _register_access_service(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GuestWifiConfigEntry) -> bool:
    await entry.runtime_data.stop()
    unload_detections(hass, entry.entry_id)
    # Offered again on the next setup only if the token may still change access levels.
    if hass.services.has_service(DOMAIN, SERVICE_SET_ACCESS_LEVEL):
        hass.services.async_remove(DOMAIN, SERVICE_SET_ACCESS_LEVEL)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: GuestWifiConfigEntry) -> None:
    await passkey_store(hass, entry).async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.1 -> 1.2: per-device binary sensors are gone (devices are attributes of their owner's tracker),
    and person trackers are renamed to device_tracker.guest_portal_person_<name>."""
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        registry = er.async_get(hass)
        for item in er.async_entries_for_config_entry(registry, entry.entry_id):
            if item.domain == Platform.BINARY_SENSOR:
                registry.async_remove(item.entity_id)
            elif item.domain == Platform.DEVICE_TRACKER and person_uid_of(entry.entry_id, item.unique_id):
                wanted = person_entity_id(item.original_name or "")
                if item.original_name and not item.entity_id.startswith(wanted):
                    registry.async_update_entity(item.entity_id, new_entity_id=_free_entity_id(hass, registry, wanted))
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


def _free_entity_id(hass: HomeAssistant, registry: er.EntityRegistry, wanted: str) -> str:
    candidate, n = wanted, 1
    while registry.async_is_registered(candidate) or hass.states.get(candidate):
        n += 1
        candidate = f"{wanted}_{n}"
    return candidate


async def _options_updated(hass: HomeAssistant, entry: GuestWifiConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _coordinator(hass: HomeAssistant) -> GuestWifiCoordinator:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED and isinstance(
            getattr(entry, "runtime_data", None), GuestWifiCoordinator
        ):
            return entry.runtime_data
    raise HomeAssistantError("Guest Wi-Fi is not set up")


def _person_uids(hass: HomeAssistant, call: ServiceCall) -> list[str]:
    """The people a call is about: person trackers, their devices, or person_uid values."""
    uids: list[str] = list(call.data.get("person_uid", []))
    entities, devices = er.async_get(hass), dr.async_get(hass)
    entry_ids = [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)]

    def from_unique_id(unique_id: str) -> str | None:
        return next((uid for entry_id in entry_ids if (uid := person_uid_of(entry_id, unique_id))), None)

    for entity_id in call.data.get("entity_id", []):
        item = entities.async_get(entity_id)
        uid = from_unique_id(item.unique_id) if item and item.platform == DOMAIN else None
        if not uid:
            raise HomeAssistantError(f"{entity_id} is not a Guest Wi-Fi person")
        uids.append(uid)
    for device_id in call.data.get("device_id", []):
        device = devices.async_get(device_id)
        uid = next(
            (u for d, ident in (device.identifiers if device else ()) if d == DOMAIN and (u := from_unique_id(ident))),
            None,
        )
        if not uid:
            raise HomeAssistantError(f"Device {device_id} is not a Guest Wi-Fi person")
        uids.append(uid)
    if not uids:
        raise HomeAssistantError("Pick a person: a guest_portal_person tracker, their device, or person_uid")
    return list(dict.fromkeys(uids))


def _register_access_service(hass: HomeAssistant) -> None:
    """guest_wifi.set_access_level, only while the configured token is one of API_ACCESS_ADMIN_TOKENS."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_ACCESS_LEVEL):
        return

    async def set_access_level(call: ServiceCall):
        coord = _coordinator(hass)
        level = call.data["access_level"]
        results = []
        try:
            for uid in _person_uids(hass, call):
                results.append(await coord.client.set_access_level(uid, level))
        except PortalForbidden as exc:
            raise HomeAssistantError("The portal token may not change access levels") from exc
        except PortalNotFound as exc:
            raise HomeAssistantError("The portal does not know this person") from exc
        except PortalError as exc:
            raise HomeAssistantError(str(exc)) from exc
        finally:
            await coord.async_request_refresh()
        return {"people": results}

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_ACCESS_LEVEL,
        set_access_level,
        vol.Schema(
            {
                vol.Optional("entity_id"): cv.entity_ids,
                vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
                vol.Optional("person_uid"): vol.All(cv.ensure_list, [cv.string]),
                vol.Required("access_level"): vol.In(ACCESS_LEVELS),
            },
            extra=vol.ALLOW_EXTRA,  # a target can also carry area_id, floor_id, label_id; they are not used
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "approve_request"):
        return

    async def call(fn, *args, **kw):
        coord = _coordinator(hass)
        try:
            result = await fn(coord.client, *args, **kw)
        except PortalConflict as exc:
            raise HomeAssistantError(f"Already resolved: {exc}") from exc
        except PortalError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await coord.async_request_refresh()
        return result

    async def approve(c: ServiceCall):
        rid = c.data["request_id"]
        # For a person not in the contacts the portal always adds them; "don't save" would be rejected.
        save = c.data["save_birthday"] or _coordinator(hass).request_kind(rid) == KIND_NEW_CONTACT
        return await call(lambda cl: cl.approve(rid, save, c.data.get("contact_uid")))

    async def deny(c: ServiceCall):
        return await call(lambda cl: cl.deny(c.data["request_id"]))

    async def revoke_device(c: ServiceCall):
        ref = c.data.get("device_id") or c.data.get("mac")
        if not ref:
            raise HomeAssistantError("Pass device_id or mac")
        return await call(lambda cl: cl.revoke_device(str(ref)))

    async def revoke_person(c: ServiceCall):
        return await call(lambda cl: cl.revoke_person(c.data["person_uid"]))

    opt = SupportsResponse.OPTIONAL
    hass.services.async_register(
        DOMAIN,
        "approve_request",
        approve,
        vol.Schema(
            {
                vol.Required("request_id"): cv.string,
                vol.Optional("save_birthday", default=True): cv.boolean,
                vol.Optional("contact_uid"): cv.string,
            }
        ),
        supports_response=opt,
    )
    hass.services.async_register(
        DOMAIN, "deny_request", deny, vol.Schema({vol.Required("request_id"): cv.string}), supports_response=opt
    )
    hass.services.async_register(
        DOMAIN,
        "revoke_device",
        revoke_device,
        vol.Schema(
            {
                vol.Optional("device_id"): vol.Any(cv.positive_int, cv.string),
                vol.Optional("mac"): cv.string,
            }
        ),
        supports_response=opt,
    )
    hass.services.async_register(
        DOMAIN,
        "revoke_person",
        revoke_person,
        vol.Schema({vol.Required("person_uid"): cv.string}),
        supports_response=opt,
    )
