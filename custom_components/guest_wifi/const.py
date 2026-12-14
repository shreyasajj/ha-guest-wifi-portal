"""Constants for the Guest Wi-Fi integration."""

DOMAIN = "guest_wifi"

CONF_URL = "url"
CONF_TOKEN = "token"
CONF_VERIFY_SSL = "verify_ssl"
CONF_NOTIFY = "notify_service"
CONF_PASSKEY_NOTIFY = "passkey_notifications"

POLL_INTERVAL_SECONDS = 300

ACCESS_LEVELS = ("standard", "elevated")
SERVICE_SET_ACCESS_LEVEL = "set_access_level"

ACTION_PREFIX = "GUEST_WIFI"
ACTIONS = ("APPROVE_NO_SAVE", "APPROVE", "DENY")  # longest first when parsing

# Approval request kinds: a known contact without a birthday, or a phone number not in the contacts.
KIND_BIRTHDAY = "birthday"
KIND_NEW_CONTACT = "new_contact"

# Passkeys are approved only in the portal's admin page. These events only inform and link there.
PASSKEY_TAG_PREFIX = "guest_wifi_passkey_"
PASSKEY_KINDS = {"first": "first passkey", "additional": "additional passkey", "replacement": "replacement passkey"}
PASSKEY_RESOLVED_EVENTS = (
    "passkey_approved",
    "passkey_denied",
    "passkey_expired",
    "passkey_cancelled",
    "passkey_revoked",
)

AUTO_APPROVE_OFF = {"active": False, "until": None, "kinds": []}

# Portal event type -> Home Assistant event name
EVENT_MAP = {
    "new_device": "guest_wifi_new_device",
    "unidentified_device": "guest_wifi_unidentified_device",
    "approval_requested": "guest_wifi_approval_requested",
    "approval_resolved": "guest_wifi_approval_resolved",
    "person_home": "guest_wifi_person_home",
    "person_away": "guest_wifi_person_away",
    "device_online": "guest_wifi_device_online",
    "device_offline": "guest_wifi_device_offline",
    "device_revoked": "guest_wifi_device_revoked",
    "person_revoked": "guest_wifi_person_revoked",
    "person_unblocked": "guest_wifi_person_unblocked",
    "person_removed": "guest_wifi_person_removed",
    "person_access_changed": "guest_wifi_person_access_changed",
    "device_updated": "guest_wifi_device_updated",
    "auto_approve_changed": "guest_wifi_auto_approve_changed",
    "passkey_requested": "guest_wifi_passkey_requested",
    "passkey_approved": "guest_wifi_passkey_approved",
    "passkey_denied": "guest_wifi_passkey_denied",
    "passkey_expired": "guest_wifi_passkey_expired",
    "passkey_cancelled": "guest_wifi_passkey_cancelled",
    "passkey_revoked": "guest_wifi_passkey_revoked",
    "passkeys_reset": "guest_wifi_passkeys_reset",
    "app_session_started": "guest_wifi_app_session_started",
    "app_session_revoked": "guest_wifi_app_session_revoked",
}
