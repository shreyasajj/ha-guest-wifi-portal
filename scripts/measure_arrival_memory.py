"""Measure incremental ledger allocations using the integration's Python test environment.

Run against the working tree, or pass a checkout of an earlier revision as the argument.
The synthetic payloads are intentionally limited to ledger fields. No HA core, snapshots,
services or entity registry are instantiated.
"""

import gc
import sys
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import homeassistant  # noqa: F401  # Initialize HA before it wraps voluptuous.

from custom_components.guest_wifi import arrivals as limits
from custom_components.guest_wifi.arrival_actions import Detections
from custom_components.guest_wifi.arrivals import RETENTION, Arrival, ArrivalLedger

NOW = datetime(2026, 12, 14, tzinfo=UTC)
AFTER = NOW + timedelta(seconds=RETENTION + 1)
CAMERA = "binary_sensor.front_door_person"


def populate(ledger, detections, arrivals, count, consumers):
    for number in range(arrivals):
        uid = f"contact-uid-{number:08d}"
        record = Arrival(uid, NOW, ("elevated", False, f"aa:bb:cc:{number:06x}", number + 1))
        record.consumed.update(consumers)
        key = record.arrival_id
        ledger.records[key] = record
        ledger._record_ids[uid] = key
    for number in range(count):
        key = f"{CAMERA}:{NOW.isoformat()}:{number}"
        detections.records[key] = (CAMERA, NOW, set(consumers))


def measure(label, arrivals, detections, consumers=0, cycles=0, recreate=False):
    ids = tuple(f"consumer_{i}" for i in range(consumers))
    gc.collect()
    tracemalloc.start()
    ledger, store = ArrivalLedger(), Detections(None)
    samples = []
    if cycles:
        for cycle in range(cycles):
            populate(ledger, store, arrivals, detections, ids)
            ledger.cleanup(AFTER)
            store.cleanup(AFTER)
            if recreate:
                ledger.clear()
                store.clear()
                ledger, store = ArrivalLedger(), Detections(None)
            if (cycle + 1) % 10 == 0:
                gc.collect()
                samples.append(tracemalloc.get_traced_memory()[0])
    else:
        populate(ledger, store, arrivals, detections, ids)
    gc.collect()
    retained, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(f"{label:32} {retained / 1024:8.1f} {peak / 1024:8.1f}", end="")
    print("   " + ", ".join(f"{size / 1024:.1f}" for size in samples) if samples else "")


if __name__ == "__main__":
    print("Workload                          Retained     Peak   Retained each 10 cycles (KiB)")
    measure("Empty", 0, 0)
    measure("10 arrivals / 30 detections", 10, 30)
    measure("50 arrivals / 100 detections", 50, 100)
    measure("256 arrivals / 512 detections", 256, 512)
    measure("256 / 512, 8 consumers each", 256, 512, 8)
    if legacy_limit := getattr(limits, "MAX_RECORDS", None):
        measure("Legacy cap, 8 consumers each", legacy_limit, legacy_limit, 8)
    measure("50 fill/expire cycles", 256, 512, 8, 50)
    measure("50 create/clear cycles", 256, 512, 8, 50, recreate=True)
