"""Coordinator: SSE push for real-time updates, 5-minute polling as a fallback."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import PortalClient, PortalConflict, PortalError, run_event_stream
from .arrival_actions import publish_arrival
from .arrivals import RETENTION, ArrivalLedger
from .const import (
    ACTION_PREFIX,
    ACTIONS,
    CONF_NOTIFY,
    CONF_PASSKEY_NOTIFY,
    DOMAIN,
    EVENT_MAP,
    KIND_BIRTHDAY,
    KIND_NEW_CONTACT,
    PASSKEY_KINDS,
    PASSKEY_RESOLVED_EVENTS,
    PASSKEY_TAG_PREFIX,
    POLL_INTERVAL_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


def passkey_store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    """One small store per config entry: the passkey requests we sent a notification for."""
    return Store(hass, 1, f"{DOMAIN}_passkeys_{entry.entry_id}")


def _web_url(raw: Any) -> str:
    """The URL if it is an http(s) address with a host, else "": only a web page may be opened from a notification."""
    url = str(raw or "").strip()
    try:
        parts = urlsplit(url)
        return url if parts.scheme.lower() in ("http", "https") and parts.hostname else ""
    except ValueError:
        return ""


class GuestWifiCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: PortalClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=POLL_INTERVAL_SECONDS),
            request_refresh_debouncer=Debouncer(hass, _LOGGER, cooldown=1.0, immediate=False),
        )
        self.client = client
        self.entry = entry
        self.connected = False
        # True when the token is an access-admin token: only then is guest_wifi.set_access_level offered.
        self.can_change_access = False
        self._stream_task: asyncio.Task | None = None
        self._notified: set[str] = set()
        # Requests we notified about, for actions that arrive before the next snapshot has them.
        self._requests: dict[str, dict] = {}
        self._unsub_action = None
        self._local_minimum_away = entry.options.get("minimum_away_seconds", 300)
        self.arrivals = ArrivalLedger(self._local_minimum_away)
        # Passkey requests we notified about -> the person they are for (to clear them on a reset).
        # Kept in a store so a request resolved while Home Assistant is down still gets its notification cleared.
        self._passkey_notified: dict[str, str] = {}
        self._passkey_store: Store = passkey_store(hass, entry)

    async def async_load_passkeys(self) -> None:
        """Remember which passkey requests were notified before the last stop. A missing or damaged store is empty."""
        try:
            stored = await self._passkey_store.async_load()
        except HomeAssistantError:
            stored = None
        notified = stored.get("notified") if isinstance(stored, dict) else None
        if isinstance(notified, dict):
            self._passkey_notified = {str(k): str(v) for k, v in notified.items()}

    async def _remember_passkey(self, pid: str, uid: str) -> None:
        self._passkey_notified[pid] = uid
        await self._passkey_store.async_save({"notified": self._passkey_notified})

    # ------------------------------------------------------------ polling
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.client.snapshot()
        except PortalError as exc:
            self.arrivals.connection(self.connected, dt_util.utcnow())
            raise UpdateFailed(str(exc)) from exc
        # Catch up on approvals we never notified about (e.g. HA was restarting).
        for req in data.get("approvals", []):
            if req["request_id"] not in self._notified:
                await self._notify_request(req)
        listed = {str(p["id"]) for p in self._pending_passkeys(data) if p.get("id") is not None}
        # A passkey request that is no longer pending was resolved while we were not listening.
        for pid in [i for i in self._passkey_notified if i not in listed]:
            await self._clear_passkey(pid)
        for req in self._pending_passkeys(data):
            await self._notify_passkey(req)
        self._process_arrivals(data)
        return data

    def _process_arrivals(self, data: dict) -> None:
        """Reuse each existing snapshot; never request a separate presence poll."""
        minimum_away = data.get("arrival_minimum_away_seconds")
        if minimum_away is None:
            minimum_away = self._local_minimum_away
        if type(minimum_away) is int and 0 <= minimum_away <= 86400 and minimum_away != self.arrivals.minimum_away:
            # A timing change requires a fresh away baseline and invalidates old claims.
            self.arrivals.clear()
            self.arrivals.minimum_away = minimum_away

        now = dt_util.utcnow()
        for arrival in self.arrivals.reconcile(data, now):
            # Coordinator and tracker states must be published before the event.
            self.hass.loop.call_soon(publish_arrival, self, arrival)
        self._schedule_arrival_expiry()

    def _schedule_arrival_expiry(self) -> None:
        ledger = self.arrivals
        at = min((r.at for r in ledger.records.values()), default=None)
        deadline = at + timedelta(seconds=RETENTION) if at is not None else None
        if deadline == ledger.expiry_at:
            return
        if ledger.expiry_cancel:
            ledger.expiry_cancel()
            ledger.expiry_cancel = None
        ledger.expiry_at = deadline
        if deadline is not None:

            @callback
            def expire(_deadline):
                ledger.expiry_at = None
                ledger.expiry_cancel = None
                ledger.cleanup(dt_util.utcnow())
                self._schedule_arrival_expiry()

            ledger.expiry_cancel = async_track_point_in_utc_time(self.hass, expire, deadline)

    # --------------------------------------------------------------- push
    def start(self) -> None:
        self._stream_task = self.entry.async_create_background_task(
            self.hass, run_event_stream(self.client, self._on_event, self._on_connected), f"{DOMAIN}_events"
        )
        self._unsub_action = self.hass.bus.async_listen("mobile_app_notification_action", self._on_action)

    async def stop(self) -> None:
        self.arrivals.connection(False, dt_util.utcnow())
        if self._unsub_action:
            self._unsub_action()
        if self._stream_task:
            self._stream_task.cancel()

    async def _on_connected(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            self.arrivals.connection(connected, dt_util.utcnow())
            _LOGGER.info("Guest Wi-Fi live updates %s", "connected" if connected else "disconnected")
            if connected:
                await self._recheck_token()
                await self.async_request_refresh()

    async def _recheck_token(self) -> None:
        """The portal came back, maybe restarted with other tokens: reload if what ours may do changed."""
        try:
            allowed = await self.client.can_change_access()
        except PortalError:
            return
        if allowed != self.can_change_access:
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    async def _on_event(self, event: dict) -> None:
        etype, data = event.get("type"), event.get("data", {})
        if str(etype).startswith("passkey"):
            # The portal keeps the confirmation code to itself; if one ever arrives, it goes no further.
            data = {k: v for k, v in data.items() if k != "confirm_code"}
        if etype == "person_home":
            self.arrivals.proof(event, dt_util.utcnow())
        elif etype in {"device_updated", "device_revoked", "device_offline"}:
            if not isinstance(data, dict):
                data = {}
            self.arrivals.invalidate_device(data)
        elif etype in {
            "person_away",
            "person_revoked",
            "person_unblocked",
            "person_removed",
            "person_access_changed",
        }:
            uid = data.get("person_uid")
            if uid:
                self.arrivals.invalidate(uid)
        if etype in EVENT_MAP:
            self.hass.bus.async_fire(EVENT_MAP[etype], data)
        if etype == "approval_requested":
            await self._notify_request(data)
        elif etype == "approval_resolved":
            await self._clear_notification(data.get("request_id"))
        elif etype == "passkey_requested" and data.get("id") is not None:
            self._add_pending_passkey(data)
            await self._notify_passkey(data)
        elif etype in PASSKEY_RESOLVED_EVENTS and data.get("id") is not None:
            self._drop_passkeys(lambda p: p.get("id") == data["id"])
            await self._clear_passkey(data["id"])
        elif etype == "passkeys_reset" and data.get("person_uid"):
            uid = data["person_uid"]
            ids = {
                str(p["id"])
                for p in self._pending_passkeys(self.data)
                if p.get("person_uid") == uid and p.get("id") is not None
            }
            ids |= {i for i, who in self._passkey_notified.items() if who == uid}
            self._drop_passkeys(lambda p: p.get("person_uid") == uid)
            for pid in sorted(ids):
                await self._clear_passkey(pid)
        await self.async_request_refresh()

    # ----------------------------------------------------------- passkeys
    # Passkeys are approved or denied only in the portal's admin page. Nothing here can do either: the
    # notification opens that page, and the portal API client has no call for it.
    @staticmethod
    def _pending_passkeys(data: dict | None) -> list[dict]:
        """The pending passkey requests of a snapshot. A portal without passkeys has none."""
        return list(((data or {}).get("passkeys") or {}).get("pending") or [])

    def _add_pending_passkey(self, req: dict) -> None:
        # A request the snapshot already lists is replaced, not doubled.
        pending = [p for p in self._pending_passkeys(self.data) if p.get("id") != req.get("id")]
        self.data = {**(self.data or {}), "passkeys": {"pending": [*pending, req]}}
        self.async_update_listeners()

    def _drop_passkeys(self, match) -> None:
        pending = self._pending_passkeys(self.data)
        kept = [p for p in pending if not match(p)]
        if len(kept) != len(pending):
            self.data = {**(self.data or {}), "passkeys": {"pending": kept}}
            self.async_update_listeners()

    async def _notify_passkey(self, req: dict) -> None:
        pid = str(req["id"]) if req.get("id") is not None else None
        if pid is None or pid in self._passkey_notified:
            return
        await self._remember_passkey(pid, str(req.get("person_uid") or ""))
        targets = self._notify_targets()
        if not targets or not self.entry.options.get(CONF_PASSKEY_NOTIFY, True):
            return
        who = req.get("person_name") or "Someone"
        created = dt_util.parse_datetime(req.get("created_at") or "") or dt_util.utcnow()
        when = dt_util.as_local(created).strftime("%H:%M")
        kind = PASSKEY_KINDS.get(req.get("kind") or "", "passkey")
        url = _web_url(req.get("admin_url"))
        lines = [
            f"{who} registered a new passkey and is asking for secure guest access.",
            f"Passkey: {req.get('credential_name') or 'unnamed'} ({kind}) · {when}",
            "Open the admin page"
            + (" (tap here)" if url else " of the portal")
            + f", compare the code shown there with the one on {who}'s screen, and confirm with them over a channel "
            "you start yourself (in person, or a call to the number in your contacts) before approving.",
        ]
        data: dict[str, Any] = {
            "tag": f"{PASSKEY_TAG_PREFIX}{pid}",
            "group": "guest_wifi",
            "push": {"interruption-level": "time-sensitive"},
            "priority": "high",
            "ttl": 0,
        }
        if url:
            data["actions"] = [{"action": "URI", "title": "Open admin page", "uri": url}]
            data["url"] = url  # iOS: tapping the notification
            data["clickAction"] = url  # Android: tapping the notification
        await self._call_notify(
            targets, {"title": "Guest Wi-Fi: passkey approval", "message": "\n".join(lines), "data": data}
        )

    async def _clear_passkey(self, pid: Any) -> None:
        if self._passkey_notified.pop(str(pid), None) is not None:
            await self._passkey_store.async_save({"notified": self._passkey_notified})
        await self._clear_tag(f"{PASSKEY_TAG_PREFIX}{pid}")

    # ------------------------------------------------------ notifications
    def _notify_targets(self) -> list[tuple[str, str]]:
        raw = self.entry.options.get(CONF_NOTIFY, "") or ""
        out = []
        for part in (p.strip() for p in raw.split(",")):
            if not part:
                continue
            domain, _, service = part.partition(".") if "." in part else ("notify", "", part)
            out.append((domain, service))
        return out

    def request(self, rid: str) -> dict | None:
        """The pending approval request with this ID, from the current snapshot or the notification sent."""
        snapshot = (self.data or {}).get("approvals", [])
        return next((r for r in snapshot if r.get("request_id") == rid), None) or self._requests.get(rid)

    def request_kind(self, rid: str) -> str:
        """birthday (a known contact without a birthday) or new_contact (a number not in the contacts)."""
        return (self.request(rid) or {}).get("kind") or KIND_BIRTHDAY

    async def _notify_request(self, req: dict) -> None:
        rid = req.get("request_id")
        if not rid:
            return
        self._notified.add(rid)
        self._requests[rid] = req
        kind = req.get("kind") or KIND_BIRTHDAY
        targets = self._notify_targets()
        if not targets:
            return
        created = dt_util.parse_datetime(req.get("created_at") or "") or dt_util.utcnow()
        when = dt_util.as_local(created).strftime("%H:%M")
        name = req.get("contact_name") or req.get("entered_name") or "Someone"
        birthday = f"Entered birthday: {req.get('entered_birthday')} · {when}"
        if kind == KIND_NEW_CONTACT:
            title = "Guest Wi-Fi: new person"
            phone = f" ({req['entered_phone']})" if req.get("entered_phone") else ""
            message = f"{name}{phone} is not in your contacts and wants to join the guest Wi-Fi.\n{birthday}"
            actions = [
                {"action": f"{ACTION_PREFIX}:APPROVE:{rid}", "title": "Approve and add to contacts"},
                {"action": f"{ACTION_PREFIX}:DENY:{rid}", "title": "Deny", "destructive": True},
            ]
        else:
            title = "Guest Wi-Fi approval"
            message = f"{name} wants to join the guest Wi-Fi.\n{birthday}"
            actions = [
                {"action": f"{ACTION_PREFIX}:APPROVE:{rid}", "title": "Approve"},
                {"action": f"{ACTION_PREFIX}:APPROVE_NO_SAVE:{rid}", "title": "Approve (don't save)"},
                {"action": f"{ACTION_PREFIX}:DENY:{rid}", "title": "Deny", "destructive": True},
            ]
        data = {
            "tag": rid,
            "group": "guest_wifi",
            "actions": actions,
            "push": {"interruption-level": "time-sensitive"},
            "priority": "high",
            "ttl": 0,
        }
        await self._call_notify(targets, {"title": title, "message": message, "data": data})

    async def _call_notify(self, targets: list[tuple[str, str]], payload: dict) -> None:
        for domain, service in targets:
            try:
                await self.hass.services.async_call(domain, service, payload, blocking=False)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("notify %s.%s failed: %s", domain, service, exc)

    async def _clear_notification(self, rid: str | None) -> None:
        if not rid:
            return
        self._notified.discard(rid)
        self._requests.pop(rid, None)
        await self._clear_tag(rid)

    async def _clear_tag(self, tag: str) -> None:
        for domain, service in self._notify_targets():
            try:
                await self.hass.services.async_call(
                    domain, service, {"message": "clear_notification", "data": {"tag": tag}}, blocking=False
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("clear notification failed: %s", exc)

    @callback
    def _on_action(self, event: Event) -> None:
        action = str(event.data.get("action", ""))
        if not action.startswith(f"{ACTION_PREFIX}:"):
            return
        try:
            _, verb, rid = action.split(":", 2)
        except ValueError:
            return
        if verb not in ACTIONS:
            return
        self.hass.async_create_task(self._resolve(verb, rid))

    async def _send(self, message: str) -> None:
        for domain, service in self._notify_targets():
            try:
                await self.hass.services.async_call(
                    domain, service, {"title": "Guest Wi-Fi", "message": message}, blocking=False
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("notify %s.%s failed: %s", domain, service, exc)

    async def _resolve(self, verb: str, rid: str) -> None:
        req = self.request(rid) or {}
        try:
            if verb == "DENY":
                await self.client.deny(rid)
            else:
                # A new contact is always added on approval; there is no "don't save" for it.
                save = verb == "APPROVE" or self.request_kind(rid) == KIND_NEW_CONTACT
                res = await self.client.approve(rid, save_birthday=save)
                if res.get("error") or res.get("note"):
                    await self._send(res.get("error") or res.get("note"))
        except PortalConflict:
            _LOGGER.info("approval %s was already resolved", rid)
        except PortalError as exc:
            _LOGGER.error("could not resolve approval %s: %s", rid, exc)
            if verb != "DENY":
                # Still pending on the portal: keep the original notification so it can be tried again.
                name = req.get("contact_name") or req.get("entered_name") or "the guest"
                await self._send(f"Couldn't approve {name}. The request is still waiting.")
                await self.async_request_refresh()
                return
        await self._clear_notification(rid)
        await self.async_request_refresh()
