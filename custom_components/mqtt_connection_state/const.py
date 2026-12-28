"""Constants for MQTT connection state custom integration."""

from datetime import timedelta
import json
from pathlib import Path

manifestfile = Path(__file__).parent / "manifest.json"
with Path(manifestfile).open(encoding="UTF-8") as json_file:
    manifest_data = json.load(json_file)

DOMAIN = manifest_data.get("domain")
DOMAIN_NAME = manifest_data.get("name")
VERSION = manifest_data.get("version")

DOMAIN_NAME = "MQTT connection state"

CONF_DEVICE_ID = "device_id"
CONF_DISCOVERY_INTERVAL = timedelta(minutes=10)
CONF_ERROR_BASE = "base"
CONF_TOPIC = "topic"
CONF_NAME = "name"
CONF_PAYLOAD_ONLINE = "payload_online"
CONF_PAYLOAD_OFFLINE = "payload_offline"

SERV_LIST_NEW_DEVICES = "list_new_devices"
SERV_ADD_NEW_DEVICES = "add_new_devices"

SUBENTRY_TYPE_DEVICE = "device"
SUBENTRY_TYPE_TOPIC = "topic"
