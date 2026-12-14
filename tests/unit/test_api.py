"""PortalClient and the event stream loop, against a small aiohttp server on 127.0.0.1. No Home Assistant core."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.guest_wifi import api
from custom_components.guest_wifi.api import (
    PortalAuthError,
    PortalClient,
    PortalConflict,
    PortalError,
    PortalForbidden,
    PortalNotFound,
    run_event_stream,
)

# The stand-in portal listens on 127.0.0.1; the Home Assistant test plugin blocks sockets unless asked.
pytestmark = pytest.mark.usefixtures("socket_enabled")


class Portal:
    """A stand-in portal: each route answers with what the test put in `routes`, and every request is kept."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], object] = {}
        self.requests: list[dict] = []
        self.app = web.Application()
        self.app.router.add_route("*", "/{tail:.*}", self._handle)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.json() if request.can_read_body else None
        self.requests.append({"method": request.method, "path": request.path, "headers": request.headers, "json": body})
        answer = self.routes.get((request.method, request.path))
        if answer is None:
            return web.Response(status=404)
        return await answer(request) if callable(answer) else answer


@pytest.fixture
async def portal() -> AsyncIterator[tuple[Portal, PortalClient]]:
    stub = Portal()
    server = TestServer(stub.app, host="127.0.0.1")
    await server.start_server()
    async with aiohttp.ClientSession() as session:
        yield stub, PortalClient(session, f"http://127.0.0.1:{server.port}/", "secret-token")
    await server.close()


def ok(payload) -> web.Response:
    return web.json_response(payload)


# ------------------------------------------------------------------ requests
async def test_requests_carry_the_token_and_parse_json(portal):
    stub, client = portal
    stub.routes[("GET", "/api/status")] = ok({"guests_home": 2})
    stub.routes[("GET", "/api/snapshot")] = ok({"people": []})
    assert await client.status() == {"guests_home": 2}
    assert await client.snapshot() == {"people": []}
    first = stub.requests[0]
    assert first["path"] == "/api/status"  # the trailing slash of the URL is dropped
    assert first["headers"]["Authorization"] == "Bearer secret-token"
    assert first["headers"]["Accept"] == "application/json"


async def test_write_calls_send_the_expected_method_path_and_body(portal):
    stub, client = portal
    for method, path in (
        ("POST", "/api/approvals/r1/approve"),
        ("POST", "/api/approvals/r2/approve"),
        ("POST", "/api/approvals/r1/deny"),
        ("POST", "/api/devices/aa:bb:cc:00:00:01/revoke"),
        ("POST", "/api/people/u1/revoke"),
        ("PUT", "/api/people/u1/access"),
    ):
        stub.routes[(method, path)] = ok({"done": path})
    await client.approve("r1")
    await client.approve("r2", save_birthday=False, contact_uid="c7")
    await client.deny("r1")
    await client.revoke_device("aa:bb:cc:00:00:01")
    await client.revoke_person("u1")
    assert await client.set_access_level("u1", "elevated") == {"done": "/api/people/u1/access"}
    assert [(r["method"], r["path"], r["json"]) for r in stub.requests] == [
        ("POST", "/api/approvals/r1/approve", {"save_birthday": True}),
        ("POST", "/api/approvals/r2/approve", {"save_birthday": False, "contact_uid": "c7"}),
        ("POST", "/api/approvals/r1/deny", None),
        ("POST", "/api/devices/aa:bb:cc:00:00:01/revoke", None),
        ("POST", "/api/people/u1/revoke", None),
        ("PUT", "/api/people/u1/access", {"access_level": "elevated"}),
    ]


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (401, PortalAuthError, "invalid token"),
        (403, PortalForbidden, "this token may not change access levels"),
        (404, PortalNotFound, "POST /api/approvals/r1/deny: not found"),
        (409, PortalConflict, "already approved"),
        (422, PortalError, "POST /api/approvals/r1/deny: HTTP 422 bad body"),
        (502, PortalError, "POST /api/approvals/r1/deny: HTTP 502 OPNsense request failed"),
    ],
)
async def test_http_errors_map_to_portal_errors(portal, status, error, message):
    stub, client = portal
    texts = {403: "this token may not change access levels", 409: "already approved", 422: "bad body"}
    stub.routes[("POST", "/api/approvals/r1/deny")] = web.Response(
        status=status, text=texts.get(status, "OPNsense request failed")
    )
    with pytest.raises(error) as caught:
        await client.deny("r1")
    assert type(caught.value) is error and str(caught.value) == message


async def test_unreachable_portal_is_a_portal_error():
    # Bind a port, then free it: nothing listens there any more.
    server = TestServer(web.Application(), host="127.0.0.1")
    await server.start_server()
    port = server.port
    await server.close()
    async with aiohttp.ClientSession() as session:
        with pytest.raises(PortalError) as caught:
            await PortalClient(session, f"http://127.0.0.1:{port}", "t").status()
    assert type(caught.value) is PortalError and isinstance(caught.value.__cause__, aiohttp.ClientError)


async def test_timeout_is_a_portal_error():
    class SlowSession:
        def request(self, *args, **kwargs):
            raise TimeoutError

    with pytest.raises(PortalError) as caught:
        await PortalClient(SlowSession(), "http://portal.test", "t").status()
    assert isinstance(caught.value.__cause__, TimeoutError)


def test_verify_ssl_off_disables_certificate_checks():
    assert PortalClient(None, "https://p", "t", verify_ssl=False)._ssl is False
    assert PortalClient(None, "https://p", "t")._ssl is None  # aiohttp's default checks


# --------------------------------------------------------- can_change_access
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (ok({"can_change_access": True}), True),
        (ok({"can_change_access": False}), False),
        (ok({}), False),
        (None, False),  # 404: a portal from before /api/token
    ],
)
async def test_can_change_access(portal, answer, expected):
    stub, client = portal
    if answer is not None:
        stub.routes[("GET", "/api/token")] = answer
    assert await client.can_change_access() is expected


async def test_can_change_access_does_not_hide_other_errors(portal):
    stub, client = portal
    stub.routes[("GET", "/api/token")] = web.Response(status=401)
    with pytest.raises(PortalAuthError):
        await client.can_change_access()


# ------------------------------------------------------------------- events
def sse(*chunks: str):
    """A handler that streams the chunks as text/event-stream and then closes the connection."""

    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for chunk in chunks:
            await resp.write(chunk.encode())
        await resp.write_eof()
        return resp

    return handler


async def _collect(client: PortalClient, last_event_id: str | None = None) -> list[dict]:
    return [event async for event in client.events(last_event_id)]


async def test_events_parses_the_stream(portal):
    stub, client = portal
    stub.routes[("GET", "/api/events")] = sse(
        "retry: 5000\n\n",
        ": ping\n\n",  # a comment: no event
        'id: 1\nevent: new_device\ndata: {"id": 1, "type": "new_device",\ndata: "data": {"mac": "aa"}}\n\n',
        "data: not json\n\n",  # malformed: skipped, the stream goes on
        "event: nothing\n\n",  # no data lines: no event
        'data:{"id": 2}\r\n\r\n',  # CRLF line ends, no space after the colon
        'data: {"id": 3, "type": "split"',  # an event can arrive in pieces
        "}\n\n",
        'data: {"id": 4}\n',  # the connection closes before the blank line: never complete
    )
    assert await _collect(client) == [
        {"id": 1, "type": "new_device", "data": {"mac": "aa"}},
        {"id": 2},
        {"id": 3, "type": "split"},
    ]
    headers = stub.requests[0]["headers"]
    assert headers["Accept"] == "text/event-stream" and headers["Authorization"] == "Bearer secret-token"
    assert "Last-Event-ID" not in headers


async def test_events_sends_the_last_event_id(portal):
    stub, client = portal
    stub.routes[("GET", "/api/events")] = sse('data: {"id": 8}\n\n')
    assert await _collect(client, "7") == [{"id": 8}]
    assert stub.requests[0]["headers"]["Last-Event-ID"] == "7"


@pytest.mark.parametrize(("status", "error"), [(401, PortalAuthError), (404, PortalError), (500, PortalError)])
async def test_events_http_errors(portal, status, error):
    stub, client = portal
    stub.routes[("GET", "/api/events")] = web.Response(status=status)
    with pytest.raises(error) as caught:
        await _collect(client)
    assert type(caught.value) is error


# --------------------------------------------------------- run_event_stream
class Stop(BaseException):
    """Ends run_event_stream from inside the patched sleep."""


class FakeClient:
    """events() plays one scripted connection per call: a list of events, or an exception to raise."""

    def __init__(self, *connections) -> None:
        self.connections = list(connections)
        self.last_ids: list[str | None] = []

    async def events(self, last_event_id, on_open=None):
        self.last_ids.append(last_event_id)
        step = self.connections.pop(0)
        if isinstance(step, BaseException):
            raise step
        if on_open:
            await on_open()
        for event in step:
            yield event


class Sleeps(list):
    """The backoff delays run_event_stream asked for. Past the allowed number it stops the loop."""

    def __init__(self) -> None:
        super().__init__()
        self.left = 0

    def allow(self, n: int) -> None:
        self.left = n

    async def sleep(self, delay: float) -> None:
        self.append(delay)
        self.left -= 1
        if self.left < 0:
            raise Stop


@pytest.fixture
def sleeps(monkeypatch) -> Sleeps:
    """Patch the sleep of api.py only; the test server and the event loop keep the real one."""
    fake = Sleeps()
    monkeypatch.setattr(api, "asyncio", SimpleNamespace(sleep=fake.sleep, CancelledError=asyncio.CancelledError))
    return fake


class Recorder:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.connected: list[bool] = []

    async def on_event(self, event: dict) -> None:
        self.events.append(event)

    async def on_connected(self, connected: bool) -> None:
        self.connected.append(connected)


async def test_stream_reconnects_with_backoff_and_replays_from_the_last_id(sleeps):
    client = FakeClient(
        PortalError("down"),
        aiohttp.ClientPayloadError("cut"),
        [{"id": 5, "type": "a"}, {"type": "no id"}, {"id": 6, "type": "b"}],
        [],  # connected but nothing came before it dropped
        PortalAuthError("invalid token"),
    )
    rec = Recorder()
    sleeps.allow(4)
    await run_event_stream(client, rec.on_event, rec.on_connected)  # returns: the token was rejected
    assert sleeps == [2, 4, 2, 2]  # back to 2 s once HTTP connects, including a quiet stream
    assert client.last_ids == [None, None, None, "6", "6"]
    assert [e["type"] for e in rec.events] == ["a", "no id", "b"]
    assert rec.connected == [False, False, True, False, True, False, False]


async def test_stream_backoff_is_capped_at_a_minute(sleeps):
    client = FakeClient(*[PortalError("down")] * 8)
    sleeps.allow(7)
    with pytest.raises(Stop):
        await run_event_stream(client, Recorder().on_event, Recorder().on_connected)
    assert sleeps == [2, 4, 8, 16, 32, 60, 60, 60]


async def test_stream_stops_when_cancelled(sleeps):
    client = FakeClient(asyncio.CancelledError())
    rec = Recorder()
    with pytest.raises(asyncio.CancelledError):
        await run_event_stream(client, rec.on_event, rec.on_connected)
    assert sleeps == [] and rec.connected == []


async def test_stream_over_http_until_the_token_is_rejected(portal, sleeps):
    stub, client = portal

    async def unauthorized(request):
        return web.Response(status=401)

    answers = [sse('id: 1\ndata: {"id": 1, "type": "x"}\n\n'), unauthorized]

    async def events(request):
        return await answers.pop(0)(request)

    stub.routes[("GET", "/api/events")] = events
    rec = Recorder()
    sleeps.allow(1)
    await run_event_stream(client, rec.on_event, rec.on_connected)
    assert rec.events == [{"id": 1, "type": "x"}]
    assert [r["headers"].get("Last-Event-ID") for r in stub.requests] == [None, "1"]
    assert rec.connected == [True, False, False]
