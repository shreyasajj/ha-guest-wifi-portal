"""Constants for the Guest Wi-Fi integration."""

DOMAIN = "guest_wifi"

CONF_URL = "url"
CONF_TOKEN = "token"
CONF_VERIFY_SSL = "verify_ssl"
CONF_NOTIFY = "notify_service"

POLL_INTERVAL_SECONDS = 300

ACCESS_LEVELS = ("standard", "elevated")
SERVICE_SET_ACCESS_LEVEL = "set_access_level"

ACTION_PREFIX = "GUEST_WIFI"
ACTIONS = ("APPROVE_NO_SAVE", "APPROVE", "DENY")  # longest first when parsing

# Approval request kinds: a known contact without a birthday, or a phone number not in the contacts.
KIND_BIRTHDAY = "birthday"
KIND_NEW_CONTACT = "new_contact"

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
}
