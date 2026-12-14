"""Volatile arrival ledger. All operations run without awaits on HA's event loop."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from homeassistant.util import dt as dt_util

RETENTION = 600
MAX_ARRIVALS_PER_ENTRY = 256
MAX_DETECTIONS = 512
MAX_CONSUMERS_PER_RECORD = 8
MAX_CONSUMER_ID_LENGTH = 64
FRESHNESS = 330
PROOF_MAX_AGE = 90
DEVICE_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.IGNORECASE)


def timestamp(value) -> datetime | None:
    """Reject missing, malformed and timezone-less portal timestamps."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError, TypeError:
        return None
    return dt_util.as_utc(parsed) if parsed and parsed.tzinfo else None


def phone(person: dict) -> dict | None:
    device_id = person.get("tracked_device_id")
    mac = person.get("tracked_device_mac")
    if type(device_id) is not int or device_id <= 0 or not isinstance(mac, str) or not mac:
        return None
    return next(
        (
            d
            for d in person.get("devices", [])
            if d.get("mac") == mac
            and type(d.get("device_id")) is int
            and d["device_id"] == device_id
            and d.get("type") == "phone"
            and d.get("revoked") is False
            and d.get("blocked") is False
            and d.get("person_uid") == person.get("person_uid")
        ),
        None,
    )


def signature(person: dict) -> tuple:
    return (
        person.get("access_level"),
        person.get("blocked"),
        person.get("tracked_device_mac"),
        person.get("tracked_device_id"),
    )


def authorized(person: dict) -> bool:
    return (
        person.get("blocked") is False
        and person.get("access_level") in ("standard", "elevated")
        and phone(person) is not None
    )


@dataclass(slots=True)
class Arrival:
    person_uid: str
    at: datetime
    identity: tuple
    consumed: set[str] = field(default_factory=set)

    arrival_id: str = field(init=False)

    def __post_init__(self) -> None:
        self.arrival_id = sha256(f"{self.person_uid}:{self.at.isoformat()}".encode()).hexdigest()


class ArrivalLedger:
    """Only a live SSE proof AND an observed snapshot transition can create an arrival.

    Snapshots are the high water mark, so dropping expired/consumed arrivals cannot
    recreate them. Disconnects invalidate the baseline and every pending opportunity.
    """

    def __init__(self, minimum_away: int = 300) -> None:
        self.minimum_away = minimum_away
        self.people: dict[str, dict] = {}
        self.away_since: dict[str, datetime] = {}
        self.proofs: dict[str, datetime] = {}
        self.records: dict[str, Arrival] = {}
        self._record_ids: dict[str, str] = {}
        self._phone_owners: dict[int | str, tuple[str, ...]] = {}
        self.snapshot_at: datetime | None = None
        self.connected_since: datetime | None = None
        self.expiry_cancel = None
        self.expiry_at: datetime | None = None

    def clear(self) -> None:
        if self.expiry_cancel:
            self.expiry_cancel()
            self.expiry_cancel = None
        self.expiry_at = None
        self.people.clear()
        self._phone_owners.clear()
        self.away_since.clear()
        self.proofs.clear()
        self.records.clear()
        self._record_ids.clear()
        self.snapshot_at = None

    def connection(self, connected: bool, now: datetime) -> None:
        self.clear()
        self.connected_since = now if connected else None

    def invalidate(self, uid: str) -> None:
        self.proofs.pop(uid, None)
        self.away_since.pop(uid, None)
        if key := self._record_ids.pop(uid, None):
            self.records.pop(key, None)

    def proof(self, event: dict, now: datetime) -> None:
        at = timestamp(event.get("at"))
        data = event.get("data", {})
        uid = data.get("person_uid")
        if (
            uid in self.people
            and at is not None
            and self.connected_since is not None
            and self.connected_since <= at <= now
            and (now - at).total_seconds() <= PROOF_MAX_AGE
            and data.get("home") is True
            and data.get("device_mac") == self.people[uid].get("tracked_device_mac")
        ):
            self.proofs[uid] = max(at, self.proofs.get(uid, at))

    def invalidate_device(self, data: dict) -> None:
        """Use device identifiers independently of the event's reported owner."""
        uid = data.get("person_uid")
        device_id = data.get("device_id")
        mac = data.get("mac")
        id_valid = type(device_id) is int and device_id > 0
        mac_valid = isinstance(mac, str) and DEVICE_MAC.fullmatch(mac) is not None
        id_owners = self._phone_owners.get(device_id, ()) if id_valid else ()
        mac_owners = self._phone_owners.get(mac.casefold(), ()) if isinstance(mac, str) else ()
        if id_owners or mac_owners:
            for owner in {*id_owners, *mac_owners}:
                self.invalidate(owner)

        if id_valid and mac_valid:
            # Both identifiers were checked against every tracked phone in this snapshot.
            return
        if isinstance(uid, str) and uid in self.people:
            self.invalidate(uid)
        elif not id_owners and not mac_owners:
            # Nothing identifies the affected guest. Drop existing opportunities and
            # away baselines without discarding the authoritative snapshot or index.
            self.records.clear()
            self._record_ids.clear()
            self.proofs.clear()
            self.away_since.clear()

    def cleanup(self, now: datetime) -> None:
        expired = [key for key, r in self.records.items() if not 0 <= (now - r.at).total_seconds() < RETENTION]
        if expired and len(expired) == len(self.records):
            self.records.clear()
            self._record_ids.clear()
        else:
            for key in expired:
                record = self.records.pop(key)
                self._record_ids.pop(record.person_uid, None)
        for uid in [uid for uid, at in self.proofs.items() if not 0 <= (now - at).total_seconds() <= PROOF_MAX_AGE]:
            self.proofs.pop(uid)

    def reconcile(self, data: dict, now: datetime) -> list[Arrival]:
        self.cleanup(now)
        current = {p["person_uid"]: p for p in data.get("people", [])}
        arrivals = []
        phone_owners: dict[int | str, tuple[str, ...]] = {}
        for uid in self.people.keys() - current.keys():
            self.invalidate(uid)
        for uid, person in current.items():
            device_id = person.get("tracked_device_id")
            mac = person.get("tracked_device_mac")
            if type(device_id) is int and device_id > 0:
                phone_owners[device_id] = (*phone_owners.get(device_id, ()), uid)
            if isinstance(mac, str) and mac:
                key = mac.casefold()
                phone_owners[key] = (*phone_owners.get(key, ()), uid)
            old = self.people.get(uid)
            same = old is not None and signature(old) == signature(person)
            at = timestamp(person.get("home_changed_at"))
            proof = self.proofs.get(uid)
            if not same or not authorized(person) or (person.get("home") is not True and old.get("home") is not False):
                self.invalidate(uid)
            if authorized(person) and person.get("home") is False:
                if not (
                    same
                    and old.get("home") is False
                    and old.get("home_changed_at") == person.get("home_changed_at")
                    and uid in self.away_since
                ):
                    self.away_since[uid] = now
            elif person.get("home") is True:
                since = self.away_since.pop(uid, None)
                old_at = timestamp((old or {}).get("home_changed_at"))
                if (
                    same
                    and authorized(person)
                    and self.snapshot_at is not None
                    and 0 <= (now - self.snapshot_at).total_seconds() <= FRESHNESS
                    and phone(person).get("online") is True
                    and old.get("home") is False
                    and since is not None
                    and at is not None
                    and old_at is not None
                    and at > old_at
                    and (at - since).total_seconds() >= self.minimum_away
                    and 0 <= (now - at).total_seconds() <= PROOF_MAX_AGE
                    and proof is not None
                    and 0 <= (proof - at).total_seconds() <= 2
                    and self.connected_since is not None
                    and at >= self.connected_since
                    and len(self.records) < MAX_ARRIVALS_PER_ENTRY
                ):
                    arrival = Arrival(uid, at, signature(person))
                    self.records[arrival.arrival_id] = arrival
                    self._record_ids[uid] = arrival.arrival_id
                    arrivals.append(arrival)
                self.proofs.pop(uid, None)
        for record in tuple(self.records.values()):
            person = current.get(record.person_uid, {})
            if (
                signature(person) != record.identity
                or person.get("home") is not True
                or timestamp(person.get("home_changed_at")) != record.at
                or not (tracked := phone(person))
                or tracked.get("online") is not True
            ):
                self.invalidate(record.person_uid)
        self.people = current
        self._phone_owners = phone_owners
        self.snapshot_at = now
        return arrivals

    def valid(self, arrival: Arrival, now: datetime, maximum_age: float, consumer: str) -> bool:
        p = self.people.get(arrival.person_uid, {})
        return bool(
            self.records.get(arrival.arrival_id) is arrival
            and self.connected_since is not None
            and self.snapshot_at is not None
            and 0 <= (now - self.snapshot_at).total_seconds() <= FRESHNESS
            and 0 <= (now - arrival.at).total_seconds() <= maximum_age
            and (now - arrival.at).total_seconds() < RETENTION
            and consumer not in arrival.consumed
            and authorized(p)
            and p.get("home") is True
            and phone(p).get("online") is True
            and signature(p) == arrival.identity
            and timestamp(p.get("home_changed_at")) == arrival.at
        )
