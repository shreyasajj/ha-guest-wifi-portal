"""Response actions and a shared, bounded detection consumption store."""

from __future__ import annotations

from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .arrivals import MAX_CONSUMER_ID_LENGTH, MAX_CONSUMERS_PER_RECORD, MAX_DETECTIONS, RETENTION
from .const import ACCESS_LEVELS, DOMAIN

STORE = f"{DOMAIN}_arrival_detections"


def tracker(coord, uid):
    """Resolve through the registry, including user renames and disabled entities."""
    registry = er.async_get(coord.hass)
    entity_id = registry.async_get_entity_id("device_tracker", DOMAIN, f"{coord.entry.entry_id}_person_{uid}")
    item = registry.async_get(entity_id) if entity_id else None
    state = coord.hass.states.get(entity_id) if item and not item.disabled else None
    return state if state and state.state == "home" and state.attributes.get("person_uid") == uid else None


def view(coord, arrival):
    state = tracker(coord, arrival.person_uid)
    if not state:
        return None
    return {
        "arrival_id": arrival.arrival_id,
        "person_uid": arrival.person_uid,
        "entity_id": state.entity_id,
        "full_name": coord.arrivals.people[arrival.person_uid].get("name"),
        "access_level": arrival.identity[0],
        "home_changed_at": arrival.at.isoformat(),
        "config_entry_id": coord.entry.entry_id,
    }


def publish_arrival(coord, arrival):
    if (
        coord.last_update_success
        and coord.arrivals.valid(arrival, dt_util.utcnow(), RETENTION, "")
        and (data := view(coord, arrival))
    ):
        coord.hass.bus.async_fire("guest_wifi_person_arrived", data)


class Detections:
    def __init__(self, hass):
        self.hass = hass
        self.records = {}
        self.cancel = None
        self.deadline = None

    @callback
    def cleanup(self, now):
        if self.deadline is not None and now < self.deadline:
            return
        expired = [key for key, record in self.records.items() if (now - record[1]).total_seconds() >= RETENTION]
        if expired and len(expired) == len(self.records):
            self.records.clear()
        else:
            for key in expired:
                del self.records[key]
        self.schedule()

    def schedule(self):
        at = min((record[1] for record in self.records.values()), default=None)
        deadline = at + timedelta(seconds=RETENTION) if at is not None else None
        if deadline == self.deadline:
            return
        if self.cancel:
            self.cancel()
            self.cancel = None
        self.deadline = deadline
        if deadline is not None:
            self.cancel = async_track_point_in_utc_time(self.hass, self.cleanup, deadline)

    def clear(self):
        if self.cancel:
            self.cancel()
        self.cancel = self.deadline = None
        self.records.clear()


def unload_detections(hass, entry_id):
    if not any(
        e.entry_id != entry_id and e.state is ConfigEntryState.LOADED for e in hass.config_entries.async_entries(DOMAIN)
    ) and (store := hass.data.pop(STORE, None)):
        store.clear()


def register_arrival_actions(hass):
    """Handlers contain no awaits: validation and both consumptions are one atomic loop turn."""

    def store():
        if STORE not in hass.data:
            hass.data[STORE] = Detections(hass)
        return hass.data[STORE]

    def coords(entry_id=None):
        return [
            e.runtime_data
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.state is ConfigEntryState.LOADED and (entry_id is None or e.entry_id == entry_id)
        ]

    async def record_detection(call):
        if not coords():
            return {"recorded": False}
        entity_id = call.data["entity_id"]
        state = hass.states.get(entity_id)
        now = dt_util.utcnow()
        if (
            not state
            or state.state != "on"
            or state.attributes.get("restored")
            or not 0 <= (now - state.last_changed).total_seconds() < RETENTION
        ):
            return {"recorded": False}
        detection_id = f"{entity_id}:{state.last_changed.isoformat()}"
        if call.data["detection_id"] != detection_id:
            return {"recorded": False}
        detections = store()
        detections.cleanup(now)
        if detection_id not in detections.records:
            if len(detections.records) >= MAX_DETECTIONS:
                return {"recorded": False, "reason": "detection_capacity"}
            detections.records[detection_id] = (entity_id, state.last_changed, set())
            if detections.deadline is None or state.last_changed + timedelta(seconds=RETENTION) < detections.deadline:
                detections.schedule()
        return {"recorded": True, "detection_id": detection_id}

    async def pending(call):
        now = dt_util.utcnow()
        result = []
        for coord in coords(call.data.get("config_entry_id")):
            ledger = coord.arrivals
            if not coord.last_update_success:
                continue
            for arrival in ledger.records.values():
                level = arrival.identity[0]
                age = call.data.get(f"{level}_maximum_age", call.data["maximum_age"])
                if call.data.get("access_level", level) != level:
                    continue
                if ledger.valid(arrival, now, age, call.data["consumer_id"]) and (data := view(coord, arrival)):
                    result.append(data)
        return {"arrivals": result}

    async def claim(call):
        now = dt_util.utcnow()
        candidates = coords(call.data["config_entry_id"])
        if len(candidates) != 1:
            return {"claimed": False, "reason": "entry_unavailable"}
        coord = candidates[0]
        ledger = coord.arrivals
        arrival = ledger.records.get(call.data["arrival_id"])
        consumer = call.data["consumer_id"]
        maximum_age = call.data["maximum_age"]
        if (
            not coord.last_update_success
            or not arrival
            or arrival.person_uid != call.data["person_uid"]
            or arrival.identity[0] != call.data["expected_access_level"]
            or not ledger.valid(arrival, now, maximum_age, consumer)
            or not (data := view(coord, arrival))
        ):
            return {"claimed": False, "reason": "arrival_invalid"}
        detections = store()
        detection = detections.records.get(call.data["detection_id"])
        if not detection:
            return {"claimed": False, "reason": "detection_missing"}
        entity_id, at, consumed = detection
        state = hass.states.get(entity_id)
        if (
            consumer in consumed
            or not state
            or state.state != "on"
            or state.last_changed != at
            or state.attributes.get("restored")
            or not 0 <= (now - at).total_seconds() <= maximum_age
            or abs((at - arrival.at).total_seconds()) > maximum_age
            or (now - at).total_seconds() >= RETENTION
        ):
            return {"claimed": False, "reason": "detection_invalid"}
        if len(consumed) >= MAX_CONSUMERS_PER_RECORD or len(arrival.consumed) >= MAX_CONSUMERS_PER_RECORD:
            return {"claimed": False, "reason": "consumer_capacity"}
        # No suspension between checking and consuming; shared across entries for this consumer.
        arrival.consumed.add(consumer)
        consumed.add(consumer)
        return {"claimed": True, **data, "detection_id": call.data["detection_id"]}

    text = vol.All(cv.string, vol.Length(min=1, max=255))
    consumer_id = vol.All(
        cv.string, vol.Length(min=1, max=MAX_CONSUMER_ID_LENGTH), vol.Match(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*\Z")
    )
    age = vol.All(vol.Coerce(float), vol.Range(min=0, max=RETENTION))
    common = {
        vol.Optional("config_entry_id"): text,
        vol.Optional("consumer_id", default="default"): consumer_id,
        vol.Optional("maximum_age", default=180): age,
    }
    hass.services.async_register(
        DOMAIN,
        "get_pending_arrivals",
        pending,
        vol.Schema(
            {
                **common,
                vol.Optional("access_level"): vol.In(ACCESS_LEVELS),
                vol.Optional("elevated_maximum_age"): age,
                vol.Optional("standard_maximum_age"): age,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "claim_arrival",
        claim,
        vol.Schema(
            {
                vol.Required("config_entry_id"): text,
                vol.Required("arrival_id"): text,
                vol.Required("person_uid"): text,
                vol.Required("expected_access_level"): vol.In(ACCESS_LEVELS),
                vol.Required("consumer_id"): consumer_id,
                vol.Required("detection_id"): text,
                vol.Required("maximum_age"): age,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "record_detection",
        record_detection,
        vol.Schema({vol.Required("entity_id"): cv.entity_id, vol.Required("detection_id"): text}),
        supports_response=SupportsResponse.OPTIONAL,
    )
