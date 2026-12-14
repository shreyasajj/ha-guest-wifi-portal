"""Integration tests: the integration's PortalClient against the real portal image.

The image is the released portal pinned in tests/integration/Dockerfile. CI builds it and names it in
CI_IMAGE (shared python.yml, image-context). Locally:
    docker build -t guest-wifi-portal:it tests/integration && CI_IMAGE=guest-wifi-portal:it pytest tests/integration
Without CI_IMAGE, or without docker, these tests are skipped."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import time
import uuid

import aiohttp
import pytest

from custom_components.guest_wifi.api import PortalAuthError, PortalClient, PortalForbidden, PortalNotFound
from custom_components.guest_wifi.device_tracker import DEVICE_KEYS

IMAGE = os.environ.get("CI_IMAGE", "")
TOKEN = "it-token-for-home-assistant"
ADMIN_TOKEN = "it-access-admin-token"
# Only the hash is in the portal's environment; the client sends the token itself.
HASHED_TOKEN = "it-hashed-token-0123456789abcdefghijklmnop"

pytestmark = [
    pytest.mark.skipif(not IMAGE or not shutil.which("docker"), reason="needs docker and a built image in CI_IMAGE"),
    # The Home Assistant test plugin blocks sockets unless a test asks for them.
    pytest.mark.usefixtures("socket_enabled"),
]

# Everything the integration reads from GET /api/snapshot (sensor.py, device_tracker.py, coordinator.py).
# A portal release that drops one of these breaks the integration, so it fails here first.
SNAPSHOT_KEYS = {"status", "people", "unidentified", "approvals", "auto_approve"}
STATUS_KEYS = {"guests_home", "guests_home_names"}
PERSON_KEYS = {
    "person_uid",
    "name",
    "phones",
    "email",
    "blocked",
    "access_level",
    "home",
    "home_changed_at",
    "tracked_device_mac",
    "tracked_device_id",
    "devices",
}
DEVICE_KEYS_READ = {*DEVICE_KEYS, "revoked", "blocked", "person_uid"}
UNIDENTIFIED_KEYS = {"mac", "ip", "sources"}
APPROVAL_KEYS = {
    "request_id",
    "kind",
    "contact_name",
    "contact_uids",
    "entered_birthday",
    "entered_name",
    "entered_phone",
    "created_at",
}
AUTO_APPROVE_KEYS = {"active", "until", "kinds"}

# One person with a phone, one unidentified device and one pending request, written with the portal's
# own models, since a fresh portal has none and nothing but a guest sign-in (OPNsense, CardDAV) adds them.
SEED = """
import json
from datetime import UTC, datetime, timedelta
from sqlmodel import Session
from app.db import init_engine
from app.models import ApprovalRequest, Device, Person, UnidentifiedDevice

now = datetime.now(UTC)
with Session(init_engine("sqlite:////data/portal.db")) as s:
    s.add(Person(contact_uid="u1", display_name="Maya Chen", phones_json=json.dumps(["+14155550142"]),
                 email="maya@example.com", access_level="elevated", home=True, home_changed_at=now))
    s.flush()
    s.add(Device(mac="aa:bb:cc:00:00:01", person_uid="u1", type="phone", current_ip="10.0.20.5", online=True,
                 last_seen=now))
    s.add(UnidentifiedDevice(mac="de:ad:be:ef:00:01", ip="10.0.20.77", sources="zone"))
    s.add(ApprovalRequest(id="seeded", contact_uids_json=json.dumps(["u9"]), contact_name="Sam Rivera",
                          entered_birthday="1990-02-03", client_ip="10.0.20.9", mac="aa:bb:cc:00:00:09",
                          expires_at=now + timedelta(hours=1)))
    s.commit()
"""


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=120).stdout.strip()


@pytest.fixture(scope="module")
def portal_url():
    name = f"ha-guest-wifi-it-{uuid.uuid4().hex[:8]}"
    hashed = "sha256:" + hashlib.sha256(HASHED_TOKEN.encode()).hexdigest()
    docker(
        "run", "-d", "--name", name, "-p", "127.0.0.1::8080",
        "-e", "SECRET_KEY=ci", "-e", "WORKERS_ENABLED=false", "-e", "SESSION_COOKIE_SECURE=false",
        # Nothing listens here; with the workers off the API never needs OPNsense.
        "-e", "OPNSENSE_URL=http://127.0.0.1:9",
        # The test client reaches the container through docker's port forwarding, from an address that
        # depends on the host: admit every address in this throwaway container.
        "-e", "ADMIN_ALLOWED_NETWORKS=0.0.0.0/0,::/0",
        "-e", f"API_TOKENS={TOKEN},{hashed}", "-e", f"API_ACCESS_ADMIN_TOKENS={ADMIN_TOKEN}",
        IMAGE,
    )  # fmt: skip
    try:
        url = "http://" + docker("port", name, "8080/tcp").splitlines()[0]
        # Asked from inside the container: sockets of this process are blocked until a test enables them.
        probe = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"
        deadline = time.monotonic() + 60
        while subprocess.run(
            ["docker", "exec", name, "python", "-c", probe], check=False, capture_output=True
        ).returncode:
            if time.monotonic() > deadline:
                pytest.fail("the portal never answered /healthz:\n" + docker("logs", name))
            time.sleep(1)
        docker("exec", "-u", "10001:10001", "-w", "/srv", name, "python", "-c", SEED)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


@pytest.fixture
async def session():
    async with aiohttp.ClientSession() as s:
        yield s


@pytest.fixture
def client(session, portal_url) -> PortalClient:
    return PortalClient(session, portal_url, TOKEN)


@pytest.fixture
def admin(session, portal_url) -> PortalClient:
    return PortalClient(session, portal_url, ADMIN_TOKEN)


async def test_status(client):
    status = await client.status()
    assert STATUS_KEYS <= status.keys()
    assert status["guests_home"] == 1 and status["guests_home_names"] == ["Maya Chen"]


async def test_snapshot_has_every_key_the_integration_reads(client):
    snap = await client.snapshot()
    assert SNAPSHOT_KEYS <= snap.keys()
    assert STATUS_KEYS <= snap["status"].keys()
    assert AUTO_APPROVE_KEYS <= snap["auto_approve"].keys()
    assert snap["auto_approve"]["active"] is False
    [person] = snap["people"]
    assert PERSON_KEYS <= person.keys()
    assert person["access_level"] == "elevated" and person["home"] is True
    assert person["tracked_device_mac"] == "aa:bb:cc:00:00:01"
    [device] = person["devices"]
    assert DEVICE_KEYS_READ <= device.keys()
    assert device["current_ip"] == "10.0.20.5" and device["online"] is True
    [unidentified] = snap["unidentified"]
    assert UNIDENTIFIED_KEYS <= unidentified.keys() and unidentified["sources"] == ["zone"]
    [request] = snap["approvals"]
    assert APPROVAL_KEYS <= request.keys()
    assert (request["request_id"], request["kind"]) == ("seeded", "birthday")


async def test_can_change_access(client, admin):
    assert await client.can_change_access() is False
    assert await admin.can_change_access() is True


async def test_wrong_token_is_rejected(session, portal_url):
    with pytest.raises(PortalAuthError):
        await PortalClient(session, portal_url, "wrong-token").status()


async def test_hashed_token_is_accepted(session, portal_url):
    assert STATUS_KEYS <= (await PortalClient(session, portal_url, HASHED_TOKEN).status()).keys()
    # The hash itself is not a token.
    hashed = "sha256:" + hashlib.sha256(HASHED_TOKEN.encode()).hexdigest()
    with pytest.raises(PortalAuthError):
        await PortalClient(session, portal_url, hashed).status()


async def test_unknown_approval_request(client):
    with pytest.raises(PortalNotFound):
        await client.approve("no-such-request")
    with pytest.raises(PortalNotFound):
        await client.approve("no-such-request", save_birthday=False, contact_uid="u1")
    with pytest.raises(PortalNotFound):
        await client.deny("no-such-request")


async def test_set_access_level_of_an_unknown_person(client, admin):
    with pytest.raises(PortalNotFound):
        await admin.set_access_level("no-such-person", "elevated")
    with pytest.raises(PortalForbidden):
        await client.set_access_level("no-such-person", "elevated")


async def test_event_stream_survives_a_ping_and_replays(client, session, portal_url):
    """The portal pings an idle stream every 15 s; an event after that still arrives."""
    events = client.events(None)
    started = time.monotonic()
    first = asyncio.ensure_future(anext(events))
    await asyncio.sleep(16)  # past the first ping
    assert not first.done()
    # Changing auto-approve publishes an event. Scoped to new contacts so the seeded request stays pending.
    async with session.put(
        f"{portal_url}/api/auto-approve",
        json={"seconds": 60, "kinds": ["new_contact"]},
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as resp:
        assert resp.status == 200
    event = await asyncio.wait_for(first, 10)
    await events.aclose()
    assert time.monotonic() - started > 15
    assert event["type"] == "auto_approve_changed" and event["data"]["active"] is True
    assert event["data"]["kinds"] == ["new_contact"]

    # Reconnecting with Last-Event-ID replays what came after it.
    async with session.delete(f"{portal_url}/api/auto-approve", headers={"Authorization": f"Bearer {TOKEN}"}):
        pass
    replay = client.events(str(event["id"]))
    later = await asyncio.wait_for(anext(replay), 10)
    await replay.aclose()
    assert later["id"] > event["id"] and later["type"] == "auto_approve_changed"
    assert later["data"]["active"] is False
    assert (await client.snapshot())["approvals"][0]["request_id"] == "seeded"
