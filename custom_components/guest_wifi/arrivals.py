"""Volatile arrival ledger. All operations run without awaits on HA's event loop."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from homeassistant.util import dt as dt_util

RETENTION = 600
MAX_RECORDS = 4096
FRESHNESS = 330
PROOF_MAX_AGE = 90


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
    return next(
        (
            d
            for d in person.get("devices", [])
            if d.get("mac") == person.get("tracked_device_mac")
            and d.get("device_id") == person.get("tracked_device_id")
            and d.get("device_id") is not None
            and d.get("type") == "phone"
            and d.get("revoked") is False
            and not d.get("blocked", False)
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


@dataclass
class Arrival:
    person_uid: str
    at: datetime
    identity: tuple
    consumed: set[str] = field(default_factory=set)

    @property
    def arrival_id(self) -> str:
        return sha256(f"{self.person_uid}:{self.at.isoformat()}".encode()).hexdigest()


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
        self.snapshot_at: datetime | None = None
        self.connected_since: datetime | None = None
        self._expiry_cancel = None

    def clear(self) -> None:
        if self._expiry_cancel:
            self._expiry_cancel()
            self._expiry_cancel = None
        self.people.clear()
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

    def cleanup(self, now: datetime) -> None:
        self.records = {k: r for k, r in self.records.items() if 0 <= (now - r.at).total_seconds() <= RETENTION}
        self._record_ids = {r.person_uid: key for key, r in self.records.items()}
        self.proofs = {k: at for k, at in self.proofs.items() if 0 <= (now - at).total_seconds() <= PROOF_MAX_AGE}

    def reconcile(self, data: dict, now: datetime) -> list[Arrival]:
        self.cleanup(now)
        current = {p["person_uid"]: p for p in data.get("people", [])}
        arrivals = []
        for uid in self.people.keys() - current.keys():
            self.invalidate(uid)
        for uid, person in current.items():
            old = self.people.get(uid)
            same = old is not None and signature(old) == signature(person)
            at = timestamp(person.get("home_changed_at"))
            proof = self.proofs.get(uid)
            if not same or not authorized(person) or (person.get("home") is not True and old.get("home") is not False):
                self.invalidate(uid)
            if authorized(person) and person.get("home") is False:
                if same and old.get("home") is False and uid in self.away_since:
                    pass
                else:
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
                    and len(self.records) < MAX_RECORDS
                ):
                    arrival = Arrival(uid, at, signature(person))
                    self.records[arrival.arrival_id] = arrival
                    self._record_ids[uid] = arrival.arrival_id
                    arrivals.append(arrival)
                self.proofs.pop(uid, None)
        self.records = {
            key: record
            for key, record in self.records.items()
            if timestamp(current.get(record.person_uid, {}).get("home_changed_at")) == record.at
            and current.get(record.person_uid, {}).get("home") is True
            and authorized(current[record.person_uid])
            and signature(current[record.person_uid]) == record.identity
            and phone(current[record.person_uid]).get("online") is True
        }
        self._record_ids = {r.person_uid: key for key, r in self.records.items()}
        self.people = current
        self.snapshot_at = now
        return arrivals

    def valid(self, arrival: Arrival, now: datetime, maximum_age: float, consumer: str) -> bool:
        p = self.people.get(arrival.person_uid, {})
        return bool(
            self.records.get(arrival.arrival_id) is arrival
            and self.connected_since is not None
            and self.snapshot_at is not None
            and 0 <= (now - self.snapshot_at).total_seconds() <= FRESHNESS
            and 0 <= (now - arrival.at).total_seconds() <= min(maximum_age, RETENTION)
            and consumer not in arrival.consumed
            and authorized(p)
            and p.get("home") is True
            and phone(p).get("online") is True
            and signature(p) == arrival.identity
            and timestamp(p.get("home_changed_at")) == arrival.at
        )
