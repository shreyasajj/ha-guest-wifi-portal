# Guest Wi‑Fi Portal for Home Assistant

Live presence, device and approval data from the self-hosted [guest Wi‑Fi portal](https://github.com/shreyasajj/guest-wifi-portal) (OPNsense captive portal + Nextcloud contacts). It also sends actionable phone notifications so you can let guests in from anywhere.

- **Push-based:** keeps a Server-Sent Events connection to the portal and replays missed events after a reconnect. A full snapshot every 5 minutes is the fallback.
- **Passkey alerts:** a notification when a person registers a new passkey, which takes you to the portal's admin page. You approve or deny passkeys there only; Home Assistant can't.
- **Approvals on your phone:** Approve / Approve without saving / Deny buttons for a contact without a birthday, Approve and add to contacts / Deny for a phone number that isn't in your contacts. The notification disappears from every phone as soon as the request is handled anywhere (admin UI, another phone, or expiry).

## Install

### HACS (recommended)

1. HACS > ⋮ > **Custom repositories** > add `https://github.com/shreyasajj/ha-guest-wifi-portal`, category **Integration**.
2. Install **Guest Wi‑Fi Portal**, then restart Home Assistant.

### Manual

Copy `custom_components/guest_wifi` to `/config/custom_components/guest_wifi` and restart.

## Set up

1. In the [portal](https://github.com/shreyasajj/guest-wifi-portal), run `docker compose run --rm portal python -m app.hashtoken`. Put the `sha256:...` line it prints in the portal's `.env` and keep the token for step 2. Make sure Home Assistant's IP is inside `ADMIN_ALLOWED_NETWORKS`.
   - In `API_TOKENS`: Home Assistant can **read** who is elevated.
   - In `API_ACCESS_ADMIN_TOKENS`: Home Assistant can also **change** it, with `guest_wifi.set_access_level`.
2. **Settings > Devices & services > Add integration > Guest Wi‑Fi Portal**.
   - **Portal URL**: the LAN address, e.g. `http://192.168.1.20:8080` or `https://wifi-admin.home.example`. Don't use the guest hostname: `/api` is blocked there.
   - **API token**: the token from step 1 (the token itself, not the hash).
3. Open the integration's **Configure** dialog and set the **notify service** for approvals, e.g. `notify.mobile_app_pixel_8`. Separate several with commas.

### Notification setup

1. Install the Home Assistant **Companion app** on your phone and sign in. This creates `notify.mobile_app_<phone>`.
2. Enter that service in the options (step 3 above).
3. Test: sign in on the guest network with a contact that has no birthday. You should get:

   > **Guest Wi‑Fi approval**
   > Sam Rivera wants to join the guest Wi‑Fi.
   > Entered birthday: 1990‑02‑03 · 14:32
   > [Approve] [Approve (don't save)] [Deny]

   - **Approve** writes the birthday to the contact in Nextcloud. If several contacts matched, it updates the first one, and the portal's audit log flags it so you can check.

   A guest whose phone number isn't in your contacts types their first and last name instead, and you get:

   > **Guest Wi‑Fi: new person**
   > Alex Kim (+14155550199) is not in your contacts and wants to join the guest Wi‑Fi.
   > Entered birthday: 1988‑07‑14 · 14:32
   > [Approve and add to contacts] [Deny]

   - **Approve and add to contacts** lets them in and adds them, with that phone number and birthday, to your Nextcloud contacts. There is no "don't save" for a new person.
   - If the portal can't add the contact (for example, Nextcloud is down), the request stays pending: the notification stays on your phone and a second one says the request is still waiting, so you can try again.

   Both kinds:

   - Action IDs are `GUEST_WIFI:APPROVE:<request_id>`, `GUEST_WIFI:APPROVE_NO_SAVE:<request_id>` (birthday requests only) and `GUEST_WIFI:DENY:<request_id>`.
   - Requests the portal approves by itself while auto-approve is on never notify you. They only fire `guest_wifi_approval_resolved`, with `decided_by: auto_approve`.
   - The notification `tag` is the request ID. When the request is resolved anywhere, the integration sends `clear_notification` with that tag.
   - On iOS it's sent as *time-sensitive*, on Android as high priority.

### Passkey notifications

When a person registers a passkey for secure guest access, the portal asks you to approve it, and only in its authenticated admin page. The integration tells you and takes you there. It sends to the same notify service as the approvals, for example:

> **Guest Wi‑Fi: passkey approval**
> Maya Chen registered a new passkey and is asking for secure guest access.
> Passkey: Maya's iPhone (additional passkey) · 14:32
> Open the admin page (tap here), compare the code shown there with the one on Maya Chen's screen, and confirm with them over a channel you start yourself (in person, or a call to the number in your contacts) before approving.
> [Open admin page]

- There is exactly one action, *Open admin page*, and tapping the notification itself opens the same page. It uses the portal's `admin_url` for the request (the mobile app `URI` action plus `url` / `clickAction`, so it works on iOS and Android). The page must be reachable from your phone, for example over your VPN. If the portal sends no `admin_url`, or one that isn't `http(s)`, there is no action and the message tells you to open the portal's admin page yourself.
- **There is no approve or deny for passkeys in Home Assistant**: no notification action, no service, no portal call. An action ID made up to look like a passkey decision does nothing, and a Wi-Fi-style one aimed at a passkey ID only reaches the Wi-Fi approval endpoint, which doesn't know that ID.
- The notification `tag` is `guest_wifi_passkey_<id>`, so it never collides with an approval. It is cleared on every phone, also when the event was missed and a later snapshot no longer lists it, when the request is approved, denied, expired, cancelled or revoked, or when the person's passkeys are reset. The integration remembers which requests it notified about in a small Home Assistant store (removed with the integration), so a request resolved while Home Assistant was down is cleared at the next start, and requests that are still pending are not notified again after a restart.
- Switch these off with **Configure > Notify me about new passkey requests** (on by default). The events and the sensor keep working.
- Needs a portal that supports passkeys. An older portal just never sends them, and the sensor stays at 0.

To switch tokens later (for example from a read-only to an access-admin token), open the integration's **⋮ > Reconfigure**. The integration asks the portal what the token may do, at start and whenever the connection comes back, and adds or removes `guest_wifi.set_access_level` to match.

The integration ships its own icon (`custom_components/guest_wifi/brand/`), which Home Assistant shows on the integrations page and the device pages.

## Entities

| Entity | Example | State |
|---|---|---|
| `device_tracker` per person | `device_tracker.guest_portal_person_maya_chen` | `home` / `not_home` from their tracked phone, `unknown` while they have no phone registered. Attributes below |
| `sensor.guest_wi_fi_guests_home` | | number of people home. Attributes: `names`, `elevated_names`, `guests` (name and `access_level` of everyone home) |
| `sensor.guest_wi_fi_elevated_people` | | number of people with the `elevated` access level who are **home** (their tracked phone is on the guest network). Attributes: `names` (who they are), `registered` and `registered_names` (everyone with that level, home or not) |
| `sensor.guest_wi_fi_standard_people` | | the same for the `standard` access level (also anyone an older portal sends without a level) |
| `sensor.guest_wi_fi_unidentified_devices` | | MACs allowed or in session in OPNsense but unknown to the portal |
| `sensor.guest_wi_fi_pending_approvals` | | open requests. Attributes: `requests`, `auto_approve` (below) |
| `sensor.guest_wi_fi_pending_passkeys` | | passkey requests waiting for your decision in the portal's admin page. Attribute: `requests` (below) |

Every sensor also has `live_updates` (the event stream is connected) and `can_change_access` (the token may change access levels).

### Pending approvals

```yaml
requests:
  - request_id: 3f2a...
    kind: birthday            # birthday: a contact without a birthday | new_contact: a number not in your contacts
    contact_name: Sam Rivera  # for new_contact, the name the guest typed
    contact_uids: [6f1c...]   # empty for new_contact
    entered_birthday: "1990-02-03"
    entered_name: null        # "First Last" for new_contact
    entered_phone: null       # E.164 for new_contact
    created_at: ...
auto_approve:                 # the portal's auto-approve switch
  active: true
  until: "2026-11-10T22:00:00+00:00"   # UTC, or null
  kinds: [birthday, new_contact]       # which kinds of request it approves
```

With an older portal that doesn't send these yet, `kind` is `birthday`, `entered_name` and `entered_phone` are `null`, and `auto_approve` is `{active: false, until: null, kinds: []}`.

### Pending passkeys

```yaml
requests:
  - id: 7
    person_name: Maya Chen
    credential_name: Maya's iPhone
    kind: additional          # first | additional | replacement
    created_at: ...
    expires_at: ...
    admin_url: https://wifi-admin.home.example/admin/passkeys/7   # "" when the portal doesn't know its address
```

The portal never sends the confirmation code: it is shown only on the guest's screen and in the portal's admin page. The count follows the events right away and is checked against the portal's snapshot every 5 minutes and after every reconnect.

### One entity per person

Each person is a Home Assistant device of their own, named after them ("Maya Chen"), with one entity that shows the same name and a person icon. Its ID is `device_tracker.guest_portal_person_<name>`. If the contact is renamed, the displayed name follows; the entity ID stays. The entity is tied to the contact, not the name: renaming the contact in Nextcloud keeps the entity and its history, and two people with the same name get `_2`. Its attributes:

```yaml
person_uid: 6f1c...
full_name: Maya Chen
access_level: elevated        # standard | elevated
elevated: true
phone: "+14155550142"
email: maya@example.com
tracked_device:               # the phone that decides home / not_home; null without one
  { label: Phone, type: phone, mac: "aa:bb:cc:00:00:01", ip: 10.0.20.5, online: true, last_seen: ..., device_id: 1 }
other_devices:                # everything else they registered
  - { label: Work laptop, type: other, mac: "aa:bb:cc:00:00:02", ip: null, online: false, last_seen: ..., device_id: 2 }
device_count: 2
blocked: false
home_changed_at: ...
```

A person without a tracked phone shows `unknown`, not `unavailable`: Home Assistant drops every attribute of an unavailable entity, and the access level should stay readable.

There is no entity per device any more. To react to one device, use the `guest_wifi_device_online` / `guest_wifi_device_offline` events (they carry the MAC) or a template on `other_devices`.

New people get their entity automatically. When a person has no devices left (for example, you deleted their MACs in OPNsense), the portal removes them, and their entity and device are removed too. If they sign in again, they come back.

**Upgrading from 0.1:** the `binary_sensor` entities are deleted and the person trackers are renamed from `device_tracker.guest_wi_fi_<name>` to `device_tracker.guest_portal_person_<name>`, once, on the first start. Update dashboards and automations that used the old IDs. Home Assistant 2026.10 or newer is needed.

Tip: add a person's tracker to a Home Assistant **Person** together with the UniFi Network tracker for their phone, for faster "left home" detection.

## Events

`guest_wifi_new_device`, `guest_wifi_unidentified_device`, `guest_wifi_approval_requested`, `guest_wifi_approval_resolved`, `guest_wifi_person_home`, `guest_wifi_person_away`, `guest_wifi_device_online`, `guest_wifi_device_offline`, `guest_wifi_device_revoked`, `guest_wifi_person_revoked`, `guest_wifi_person_unblocked`, `guest_wifi_person_removed`, `guest_wifi_person_access_changed`, `guest_wifi_device_updated`, `guest_wifi_auto_approve_changed`, `guest_wifi_passkey_requested`, `guest_wifi_passkey_approved`, `guest_wifi_passkey_denied`, `guest_wifi_passkey_expired`, `guest_wifi_passkey_cancelled`, `guest_wifi_passkey_revoked`, `guest_wifi_passkeys_reset`, `guest_wifi_app_session_started`, `guest_wifi_app_session_revoked`

`guest_wifi_approval_requested` and `guest_wifi_approval_resolved` carry the request, including `kind`, `entered_name` and `entered_phone`. `decided_by` on `guest_wifi_approval_resolved` is `admin_ui`, `home_assistant` or `auto_approve`. `guest_wifi_auto_approve_changed` carries the same object as the `auto_approve` attribute.

The passkey events carry what the portal sends: `guest_wifi_passkey_requested` has `id`, `person_uid`, `person_name`, `credential_name`, `kind`, `created_at`, `expires_at`, `device_hint` and `admin_url`; the five resolving events have `id`, `person_uid`, `person_name`, `credential_name`, `kind`, `status` and `decided_by`; `guest_wifi_passkeys_reset` has `person_uid`, `person_name`, `revoked` and `decided_by`; the app session events have `id`, `app_id`, `person_uid`, `person_name` and `reason`. They are information for automations. Passkeys can only be decided in the portal's admin page, so there is no service for it. If a portal ever sent a `confirm_code` field, the integration would drop it before notifying or firing the event.

## Services

| Service | Fields |
|---|---|
| `guest_wifi.approve_request` | `request_id`, `save_birthday` (default `true`), `contact_uid` (optional). For a person not in your contacts, approving adds them to the contacts and `save_birthday` is ignored |
| `guest_wifi.deny_request` | `request_id` |
| `guest_wifi.revoke_device` | `device_id` or `mac` |
| `guest_wifi.revoke_person` | `person_uid` (revokes all devices and blocks future sign-ins) |
| `guest_wifi.set_access_level` | target: person trackers (or their devices), or `person_uid`; `access_level`: `standard` or `elevated`. **Only exists with an access-admin token** |

```yaml
action: guest_wifi.set_access_level
target:
  entity_id: device_tracker.guest_portal_person_maya_chen
data:
  access_level: elevated
```

The change applies to all of the person's devices at their next request and is written to the portal's audit log.

All of them return the portal's response when called with `return_response`.

## Example automations

```yaml
- alias: Announce guests arriving
  triggers:
    - trigger: event
      event_type: guest_wifi_person_home
  actions:
    - action: tts.speak
      target: { entity_id: tts.home_assistant_cloud }
      data:
        media_player_entity_id: media_player.kitchen
        message: "{{ trigger.event.data.name.split(' ')[0] }} just arrived."

- alias: Auto-approve family during the party
  triggers:
    - trigger: event
      event_type: guest_wifi_approval_requested
  conditions:
    - condition: state
      entity_id: input_boolean.party_mode
      state: "on"
  actions:
    - action: guest_wifi.approve_request
      data:
        request_id: "{{ trigger.event.data.request_id }}"
        save_birthday: false

- alias: Tell me when auto-approve is switched
  triggers:
    - trigger: event
      event_type: guest_wifi_auto_approve_changed
  actions:
    - action: notify.mobile_app_pixel_8
      data:
        title: Guest Wi‑Fi
        message: >-
          {% if trigger.event.data.active %}
          Auto-approve is on for {{ trigger.event.data.kinds | join(' and ') | replace('_', ' ') }}
          {%- if trigger.event.data.until %} until {{ as_local(as_datetime(trigger.event.data.until)).strftime('%H:%M') }}{% endif %}.
          {% else %}
          Auto-approve is off.
          {% endif %}

- alias: Warn about unidentified devices
  triggers:
    - trigger: event
      event_type: guest_wifi_unidentified_device
  actions:
    - action: notify.mobile_app_pixel_8
      data:
        title: Unknown device on guest Wi‑Fi
        message: "{{ trigger.event.data.mac }} ({{ trigger.event.data.ip or 'no IP' }})"
```

## Development

```bash
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements-test.txt   # pinned with hashes, to one Home Assistant release
```

The tests come in three levels, one folder each, with shared fixtures in `tests/conftest.py`:

| Level | Folder | What it tests | Run it |
| --- | --- | --- | --- |
| unit | `tests/unit/` | Logic that needs no Home Assistant core: the portal client and its error mapping, the SSE parser, the reconnect loop, the entity ID helpers, the sensor values | `pytest tests/unit` |
| component | `tests/component/` | The whole integration loaded into a real Home Assistant core, with the portal's HTTP API mocked | `pytest tests/component` |
| integration | `tests/integration/` | The integration's portal client against the real portal image, started in Docker | see below |

`pytest` alone runs all three; the integration level is skipped unless `CI_IMAGE` names a portal image and docker is available. To run it locally:

```bash
docker build -t guest-wifi-portal:it tests/integration
CI_IMAGE=guest-wifi-portal:it pytest tests/integration
docker image rm guest-wifi-portal:it
```

`tests/integration/Dockerfile` pins the released portal image (`ghcr.io/shreyasajj/guest-wifi-portal`) by version and digest. The tests start it on a random localhost port, check every snapshot key the integration reads, the token rights, the error mapping and the event stream, and remove the container afterwards. Dependabot moves the pin to new portal releases.

Coverage of `custom_components/guest_wifi` across the three levels together must stay at 100% of lines (the CI report enforces it). Locally, unit and component already reach it:

```bash
pytest tests/unit tests/component --cov=custom_components/guest_wifi --cov-branch --cov-report=term-missing
```

`requirements-test.txt` is compiled from `requirements-test.in` with `pip-compile --generate-hashes --output-file=requirements-test.txt --strip-extras requirements-test.in` (pip-tools, on Python 3.14). The `.in` file pins `pytest-homeassistant-custom-component`, and each of its releases pins one Home Assistant version (today HA 2026.10.4). Dependabot updates it; to do it by hand, change the pin in `requirements-test.in` and compile again. Releases for HA 2026.3 and later need Python 3.14, which the workflow uses.

### Repository setup

CI (`.github/workflows/ci.yml`) uses the shared workflows of [shreyasajj/ci](https://github.com/shreyasajj/ci) and runs on every pull request and push to `main`:

- **Tests:** the unit, component and integration levels above, each its own job, with line and branch coverage of `custom_components/guest_wifi`. Each test job builds the portal image from `tests/integration/Dockerfile` (with a shared layer cache) and the integration level runs against it.
- **Hassfest and HACS validation:** Home Assistant's own validator for `manifest.json`, `services.yaml`, `strings.json` and translations, and a check that the repo is installable through HACS.
- **report / CI passed:** the test and coverage report on the run's summary page. It fails if any of the above failed or if the combined line coverage is below 100%, and it's the only check `main` requires.

The repo must be **public**: HACS can't install from private repos, and the HACS validation checks for a description and topics. Repository settings, the ruleset on `main` (a pull request with **report / CI passed** green and up to date, no force-pushes or deleting `main`) and the GitHub App secrets are set up with `scripts/setup_repo.py` from shreyasajj/ci.

**Dependency updates and releases:**

- **Dependabot** (`.github/dependabot.yml`) opens grouped PRs every Monday for the test dependencies, GitHub Actions and the portal image of the integration tests, after a 7-day cooldown, plus security updates as soon as an advisory is published.
- **Auto-merge** (`.github/workflows/automerge.yml`) turns on auto-merge for every Dependabot PR, so it merges once **report / CI passed** is green. A PR that fails CI stays open. A new `pytest-homeassistant-custom-component` means a new Home Assistant core to test against, so the integration only merges updates that keep working on the latest HA.
- **Releases:** every merge to `main` publishes a GitHub release `vX.Y.Z` with `guest_wifi.zip` attached. `hacs.json` has `zip_release` on, so HACS installs that zip, and its `manifest.json` carries the release version. You don't need to edit `version` by hand. The commit messages pick the version: `feat:` raises the minor number, `feat!:` or a `BREAKING CHANGE:` footer the major number, anything else the patch number.
- **CodeQL fix PRs** (`.github/workflows/codeql-fix-prs.yml`) opens a PR with GitHub's suggested fix for each open CodeQL alert, once a day. Those are never merged automatically.

## Native arrivals and one-time claims (0.2)

`guest_wifi_person_arrived` is the event for automations that need a verified individual
arrival. The existing `guest_wifi_person_home` event remains unchanged and can include
replayed events; use the new event for arrival claims. Its payload is:

```yaml
person_uid: 6f1c...
full_name: Maya Chen
entity_id: device_tracker.guest_portal_person_maya_chen
access_level: elevated
home_changed_at: "2026-12-14T18:00:00+00:00"
arrival_id: <sha256 of person UID and normalized actual portal arrival timestamp>
config_entry_id: <portal integration entry ID>
```

The entity registry resolves `entity_id`, including user-renamed trackers. No phone
number, email or MAC is added to this event or the new action responses. Arrival IDs
are stable for a person/timestamp; always use `config_entry_id` as well to distinguish
portals.

An arrival requires all of the following: an observed authorized away baseline, a
live `person_home` SSE event, and an existing coordinator snapshot that changes that
same person from away to home with the same access level and tracked phone. The
snapshot supplies the actual `home_changed_at`; the portal event must follow it by
at most two seconds, must be no more than 90 seconds old, and must belong to the
current stream connection. Initial snapshots, reconnect recovery, historical replay,
attribute updates, promotions, unblocking and phone changes never create opportunities.
If a snapshot gets ahead of the matching event, the opportunity is deliberately missed.
Synchronize the HA and portal hosts' clocks with NTP.

Set `ARRIVAL_MINIMUM_AWAY_SECONDS` in the portal’s `.env` to manage this interval
from the portal. The integration reads it from the existing snapshot. If it is omitted
or the portal does not support it, **Minimum continuous away duration** under
**Settings > Devices & services > Guest Wi-Fi > Configure** applies (default 300
seconds). When the effective value changes, pending claims are cleared and the
integration starts a fresh away baseline. The integration must observe the guest
away continuously, including before the first eligible arrival after startup or
reconnection.
This is in addition to the portal's own away grace period. A brief Wi-Fi dropout
invalidates an opportunity and cannot immediately create another one. Startup, reload,
stream loss and failed snapshots discard pending arrivals. Events about unrelated devices
do not reset away time or invalidate a tracked-phone arrival. Device events check both the ID and MAC against the snapshot, even if the reported
owner is missing or incorrect. Conflicting matches invalidate both owners. An
incomplete event that cannot be tied to any guest clears pending opportunities
and away baselines. Arrivals cannot be recovered
from disk. After a failed snapshot, a new successful baseline is required.

### Actions and responses

These actions reuse the coordinator and never make an extra portal API request:

| Action | Purpose / response |
|---|---|
| `guest_wifi.get_pending_arrivals` | Requires `response_variable`; returns `{arrivals: [...]}` with the event fields above. Optional `config_entry_id`, `access_level`, `maximum_age` (180 seconds by default), `elevated_maximum_age`, `standard_maximum_age`, and `consumer_id` (`default` by default). |
| `guest_wifi.record_detection` | Record a current detection in RAM, accepting `entity_id` and `detection_id`. Returns `{recorded: true/false, detection_id: ...}` on success. |
| `guest_wifi.claim_arrival` | Requires `arrival_id`, `person_uid`, `config_entry_id`, `expected_access_level`, `maximum_age`, `consumer_id`, and `detection_id`. Returns `{claimed: true, ...arrival fields..., detection_id: ...}` or `{claimed: false, reason: ...}`. |

Call `record_detection` **only from a genuine off-to-on state trigger**, checking that
both states exist and neither has the `restored` attribute. Recovery from unknown or
unavailable must not call it. The detection ID is exactly
`entity_id ~ ':' ~ trigger.to_state.last_changed.isoformat()`. This explicit action
lets a camera detection precede the guest arrival without subscribing to all HA state
changes or creating a tracking helper. As with other HA actions, callers are trusted
automations; the action verifies the current on state and timestamp, while the caller
verifies the preceding off state. Re-recording an existing detection does not reset its
consumption. Use the complete example below to satisfy this caller contract.

Immediately before consuming, a claim verifies the current coordinator snapshot,
authorization, phone ownership/type/online status, person presence, identity,
access level, unchanged arrival timestamp, registered tracker state, current detection
state and unchanged detection timestamp. The stream must be connected, the most recent
snapshot successful and no older than 330 seconds (the existing five-minute fallback
plus 30 seconds). Both arrival and detection must be younger than `maximum_age`, and
the absolute time between them must also fit that window. Unknown/missing data fails
closed. A snapshot refresh does not itself prove the portal's upstream router poller
is healthy. Presence accuracy still depends on that poller and its grace period.
Arrival authorization requires explicit device `blocked: false` and `revoked: false`,
matching device ID and MAC, and the correct owner. This payload is verified against
portal 1.1.0. Older portals that omit authorization fields still provide ordinary
tracker and approval functionality, while arrivals from incomplete data are rejected.

Claim validation and both consumptions run in a single HA event-loop turn without
awaits. Simultaneous claims cannot succeed twice. Consumption is per `consumer_id`:
use a stable value such as `front_door` on **every** portal for that door. Detection
consumption is shared across loaded portal entries, so the same camera detection
cannot unlock twice through different portals. A separate `living_room_lights`
consumer can independently consume that arrival/detection. Never generate a random
consumer ID for each run. Failed validation consumes neither; a successful claim stays
consumed even if a later condition or the unlock command fails.

The RAM ledgers retain at most 256 arrivals per entry and 512 detections shared
across entries. Each record accepts at most eight distinct consumers. Consumer IDs
use 1–64 ASCII characters, starting with a letter, digit, or underscore. Later
characters can also include periods, colons, and hyphens. The example uses
`front_door` consistently. Expired records are removed after 600 seconds. At capacity,
new arrivals are skipped, recording returns `detection_capacity`, and claims that
would exceed the consumer limit return `consumer_capacity`. Existing consumption
history is kept until expiration or invalidation.

Claims use dictionary lookups. Snapshots supply the current person and device data,
and expiration callbacks are reused while their deadlines stay the same. Unloading
an entry clears its arrival ledger. Unloading the last entry also clears the shared
detection ledger. The ledgers use no additional polling, entities, permanent tasks,
or persistent storage.

### Ledger memory measurements

Measured with Python 3.14.7 on macOS using `tracemalloc`. Numbers are incremental
Python allocations in KiB, reported as retained / peak. The harness measures the
ledger containers, records, IDs, synthetic identity fields, and consumption sets.
It excludes portal snapshots and their tracked-phone index, Home Assistant
framework overhead, and the event loop’s timer machinery. It reuses eight consumer strings across records, as an
installation with eight recurring consumers would. Results vary by Python version
and workload.

| Workload | Before | After |
|---|---:|---:|
| Empty | 1.1 / 1.3 | 1.1 / 1.3 |
| 10 arrivals, 30 detections | 22.0 / 22.5 | 21.3 / 21.8 |
| 50 arrivals, 100 detections | 80.7 / 81.2 | 78.1 / 78.6 |
| 256 arrivals, 512 detections | 387.8 / 388.3 | 379.6 / 380.1 |
| 256 arrivals, 512 detections, eight consumers each | 771.1 / 771.7 | 762.1 / 762.6 |
| Before-only cap of 4,096 arrivals and 4,096 detections, eight consumers each | 8596.6 / 8597.1 | Rejected above the new caps |
| 50 fill and expire cycles at 256 / 512 with eight consumers | 25.7 / 786.2 | 15.5 / 770.2 |
| 50 ledger creation and teardown cycles at the same load | 25.5 / 786.4 | 14.2 / 769.4 |

After cleanup, the final retained samples across five batches of ten expiry cycles
ranged from 15.3 to 15.5 KiB. Across creation and teardown cycles they ranged from
14.1 to 14.2 KiB. Component tests separately exercise repeated Home Assistant
integration setup and unload, and check that the stores and callbacks are cleared.

Run the benchmark in the test environment. To compare a revision, pass the path
to its checkout as an argument.

```sh
python scripts/measure_arrival_memory.py
python scripts/measure_arrival_memory.py /path/to/baseline-checkout
```

### Automatic front door unlocking

Paste each file separately into **Settings > Automations & scenes > Create automation >
Create new automation > Edit in YAML**:

- [Complete guest arrival unlock automation](examples/guest_arrival_unlock.yaml)
- [Complete 30-minute elevated away override automation](examples/elevated_away_override.yaml)

Both files are standalone automation objects, not lists or `configuration.yaml`
fragments. They use your camera `binary_sensor.front_door_person` and lock
`lock.front_door_bluetooth`. Replace `device_tracker.replace_with_your_phone` with
your actual phone tracker. Timing values are near the beginning; keep the camera
trigger's entity and `camera` variable consistent if you rename it. If changing the
override duration, keep the main automation’s `override_limit`, the override timer
duration, and its one-shot state trigger duration in sync.

Keep these existing helpers (create through **Settings > Devices & services > Helpers**
only if absent):

| Helper | Setting |
|---|---|
| `input_boolean.elevated_guest_access` | Toggle; on for elevated access |
| `input_boolean.standard_guest_access` | Toggle; off unless explicitly allowing standard guests |
| `input_boolean.guest_door_away_override` | Toggle; off by default |
| `timer.elevated_guest_away_override` | Timer; 00:30:00, Restore disabled |

No additional tracking helpers, ledger sensors, or `configuration.yaml` changes are
needed. The three guest count sensors can remain on dashboards, but the automation
uses individual registered guest trackers and the ledger as its authority.

Elevated guests get a 180-second window; standard guests get 30 seconds. Both camera
orders work, but require a genuine camera off-to-on transition captured while the
automation is enabled. A continuously on or restored camera does not produce a new
detection. The lock must be locked and the camera must still be on with the same
detection timestamp. Standard guests always require your phone home. Elevated guests
require your phone home or a valid active override whose toggle was enabled **before**
their actual arrival. Enabling it later cannot authorize an old arrival. The override
resets on HA startup and on an `automation_reloaded` event. It cancels when disabled
and turns off if the timer fails to start, expires, pauses, or becomes invalid.
A separate one-shot state trigger turns off the toggle after 30 minutes even if the
timer was extended. The unlock check independently rejects an override once 1800
seconds have elapsed since the toggle was enabled. Reloading or disabling an
individual automation can cancel its pending trigger. The time check in the unlock
automation still applies. Each guest can independently arrive during the override.
The applicable access toggle must already be on before the guest arrives. Turning
it off and on again cannot revive that arrival.

The main automation queues runs, checks every condition before claiming, then checks
identity, presence, phone, access, timing, camera, your phone/override, toggle and lock
again after a successful claim, immediately before `lock.unlock`. It stops after one
unlock. A later camera detection cannot reuse the same individual's consumed arrival;
another guest has their own opportunity. Unlock errors do not refund claims. Existing
automatic relocking is untouched. HA cannot make external device state changes and a
physical unlock transactional: a state can still change between the final condition
and the lock receiving the command.

Wi-Fi presence plus camera person detection cannot establish that the person at the
door owns the connected phone. Presence can be delayed or stale, and this system may
miss arrivals during outages, reconnects or short departures. Choose automatic door
access with that limitation in mind.

Both examples set `trace.stored_traces` to zero. Home Assistant’s Recorder is
separate and may still retain `guest_wifi_person_arrived`, `automation_triggered`,
and entity history according to its filters. The arrival event includes guest
identity and timing. The integration leaves those filters to the administrator.
[Automation traces](https://www.home-assistant.io/docs/automation/testing/#changing-the-number-of-stored-traces) · [Recorder filters](https://www.home-assistant.io/integrations/recorder/#configure-filter)

### Upgrade and validation

For an unreleased local install, copy the complete updated `custom_components/guest_wifi`
folder into `/config/custom_components/guest_wifi`, then restart HA. Existing config
entries, entities, approvals and services require no migration. Replace both installed
example automations to apply the new toggle timing and trace settings.
Install and enable both example automations after reviewing the entity IDs and helper
states. A restart intentionally clears all pending opportunities. HACS installation
is unchanged once an approved release is published. These changes do not publish a
release; the repository's existing main-branch workflow releases automatically on
merge, so review/approve publication before merging to main.

Run the existing locked test environment on Python 3.14:

```sh
pip install --require-hashes -r requirements-test.txt
ruff check .
ruff format --check .
docker build -t guest-wifi-portal:it tests/integration
CI_IMAGE=guest-wifi-portal:it pytest --cov=custom_components/guest_wifi --cov-report=term-missing
```

The pinned lock targets Linux CI; on macOS its Bluetooth dependency requests an
unlocked platform-only package. For tests that do not exercise Bluetooth, installing
only the exact locked packages with `pip install --require-hashes --no-deps -r
requirements-test.txt` runs the suite without changing the lock. The component suite
executes both example YAML automations in a real HA core, alongside ledger, concurrent
claim, reconciliation, lifecycle and existing regression tests.
