"""Helpers for MQTT connection state custom integration."""

from __future__ import annotations

from collections import Counter
import json
import logging
import re
from types import MappingProxyType
from typing import Any

from homeassistant.components.mqtt import debug_info
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import CONF_DEVICE_ID, CONF_TOPIC, DOMAIN, SUBENTRY_TYPE_DEVICE

_LOGGER = logging.getLogger(__name__)


def _is_own_or_unknown_entry(hass: HomeAssistant, config_entry_id: str | None) -> bool:
    """Return True if the config entry is this integration's own, or unknown."""
    if not config_entry_id:
        return True
    entry = hass.config_entries.async_get_entry(config_entry_id)
    return entry is None or entry.domain == DOMAIN


def resolve_source_device_id(
    hass: HomeAssistant,
    device_id: str | None,
) -> str | None:
    """Return the concrete MQTT device a stored (possibly pre-2026.8 composite) id refers to.

    Returns ``None`` when no such device exists.
    """
    if not device_id:
        return None

    device_registry = dr.async_get(hass)

    composite_id: str | None = None
    device = device_registry.async_get(
        device_id, include_child_devices=False, include_composite_devices=False
    )
    if device is not None:
        if not _is_own_or_unknown_entry(hass, device.config_entry_id):
            return device_id
        composite_id = device.composite_device_id
    else:
        # Not a concrete device: this is a pre-2026.8 merged-device id.
        composite_id = device_id

    if composite_id is not None:
        for split in device_registry.async_get_devices_for_composite_device_id(
            composite_id
        ):
            if not _is_own_or_unknown_entry(hass, split.config_entry_id):
                return split.id

    # Last resort: match hardware identity against a concrete device.
    reference = device_registry.async_get(device_id, include_child_devices=False)
    if reference is not None:
        for candidate in device_registry.async_get_devices(
            identifiers=reference.identifiers, connections=reference.connections
        ):
            if not _is_own_or_unknown_entry(hass, candidate.config_entry_id):
                return candidate.id

    return None


def main_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """Return the one config entry that holds all device subentries."""
    return next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.unique_id == DOMAIN
        ),
        None,
    )


def configured_source_device_ids(hass: HomeAssistant) -> set[str]:
    """Return the ids of every device already configured as a subentry."""
    entry = main_entry(hass)
    if entry is None:
        return set()
    return {
        key
        for subentry in entry.subentries.values()
        if (
            key := resolve_source_device_id(hass, subentry.data.get(CONF_DEVICE_ID))
            or subentry.data.get(CONF_DEVICE_ID)
        )
    }


@callback
def async_add_device_subentry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    device_id: str,
    title: str,
    topic: str | None,
) -> ConfigSubentry:
    """Add a device subentry to the main config entry."""
    subentry = ConfigSubentry(
        data=MappingProxyType({CONF_DEVICE_ID: device_id, CONF_TOPIC: topic}),
        subentry_type=SUBENTRY_TYPE_DEVICE,
        title=title,
        unique_id=device_id,
    )
    hass.config_entries.async_add_subentry(entry, subentry)
    _LOGGER.info("Added device %s (topic %s)", title, topic)
    return subentry


def find_device_id_by_topic(hass: HomeAssistant, topic: str | None) -> str | None:
    """Find the MQTT device (not yet monitored) whose connection topic is ``topic``.

    Used to relink a sensor after Home Assistant deleted its device and the
    device came back under a new id.
    """
    if not topic:
        return None
    taken = configured_source_device_ids(hass)
    for device in dr.async_get(hass).devices:
        if device.id in taken or not device.identifiers:
            continue
        if not any(identifier[0] == "mqtt" for identifier in device.identifiers):
            continue
        if find_connection_topic(hass, device.id, log=False) == topic:
            return device.id
    return None


Z2M_IDENTIFIER = re.compile(r"^zigbee2mqtt_(0x[0-9a-fA-F]+)$")


def parse_bridge_devices(payload: Any) -> dict[str, tuple[str, bool]] | None:
    """Return ieee address -> (friendly name, disabled) from a bridge/devices payload."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    return {
        item["ieee_address"].lower(): (
            item["friendly_name"],
            item.get("disabled") is True,
        )
        for item in data
        if isinstance(item, dict)
        and isinstance(item.get("ieee_address"), str)
        and isinstance(item.get("friendly_name"), str)
    }


@callback
def async_store_bridge_devices(
    hass: HomeAssistant, base: str, devices: dict[str, tuple[str, bool]]
) -> None:
    """Remember what a Zigbee2MQTT bridge reports (retained bridge/devices)."""
    hass.data.setdefault(DOMAIN, {}).setdefault("z2m_devices", {})[base] = devices


def z2m_device_info(
    hass: HomeAssistant, device_id: str
) -> tuple[str, str, bool] | None:
    """Return (base topic, friendly name, disabled) of a Zigbee2MQTT device.

    Matched on the ieee address in the MQTT identifier; None for anything else.
    """
    device = dr.async_get(hass).async_get(device_id, include_composite_devices=False)
    if device is None:
        return None
    for domain, value in device.identifiers:
        if domain != "mqtt" or not (match := Z2M_IDENTIFIER.match(value)):
            continue
        ieee = match.group(1).lower()
        for base, devices in hass.data.get(DOMAIN, {}).get("z2m_devices", {}).items():
            if ieee in devices:
                name, disabled = devices[ieee]
                return base, name, disabled
    return None


def _bases_with_availability(hass: HomeAssistant) -> set[str]:
    """Return the Zigbee2MQTT base topics known to publish availability."""
    bases: set[str] = hass.data.setdefault(DOMAIN, {}).setdefault(
        "availability_bases", set()
    )
    entry = main_entry(hass)
    if entry is not None:
        for subentry in entry.subentries.values():
            topic = subentry.data.get(CONF_TOPIC)
            if isinstance(topic, str) and topic.endswith("/availability"):
                bases.add(topic.split("/", 1)[0])
    return bases


def find_connection_topic(
    hass: HomeAssistant,
    device_id: str,
    *,
    log: bool = True,
) -> str | None:
    """Find the connection topic of a device.

    First via the topics the device's MQTT entities subscribe to. A Zigbee2MQTT
    device without such an entity (disabled in Z2M or in Home Assistant, or only
    entities without availability such as last_seen) gets the topic built from
    the friendly name in bridge/devices, when that bridge publishes availability.
    """
    topic = _find_topic_in_entities(hass, device_id, log=log)
    if topic:
        if topic.endswith("/availability"):
            _bases_with_availability(hass).add(topic.split("/", 1)[0])
        return topic

    if (info := z2m_device_info(hass, device_id)) is None:
        return None
    base, name, disabled = info
    if not disabled and base not in _bases_with_availability(hass):
        return None
    topic = f"{base}/{name}/availability"
    if log:
        _LOGGER.debug("Derived connection topic from Zigbee2MQTT: %s", topic)
    return topic


def _find_topic_in_entities(
    hass: HomeAssistant,
    device_id: str,
    *,
    log: bool = True,
) -> str | None:
    """Find the first connection topic for a device via mqtt debug info.

    Set log=False to disable debug/error logging fom this function.
    """
    device_registry = dr.async_get(hass)
    device = device_registry.async_get(device_id)
    device_name = device.name if device else device_id

    try:
        discovery_info = debug_info.info_for_device(hass, device_id)
    except HomeAssistantError as err:
        if log:
            _LOGGER.debug(
                "Failed to fetch debug info for device %s: %s",
                device_name,
                err,
            )
        return None

    entities = discovery_info.get("entities")
    if not isinstance(entities, list):
        return None

    found_topics: list[str] = []

    for entity in entities:
        subscriptions = entity.get("subscriptions")
        if not isinstance(subscriptions, list):
            continue

        for sub in subscriptions:
            topic = sub.get(CONF_TOPIC)
            if isinstance(topic, str) and topic.endswith("/availability"):
                found_topics.append(topic)

        if not found_topics:
            for sub in subscriptions:
                topic = sub.get(CONF_TOPIC)
                if isinstance(topic, str) and topic.endswith("/status"):
                    found_topics.append(topic)

    if found_topics:
        counts = Counter(found_topics)

        if len(counts) > 1:
            if log:
                _LOGGER.warning(
                    "Multiple different connection topics found for device %s. "
                    "Using the last one, but this is ambiguous. Details: %s",
                    device_name,
                    dict(counts),
                )
        else:
            only_topic = next(iter(counts))
            if log:
                _LOGGER.debug(
                    "Single connection topic found for device %s: %s (found %d times)",
                    device_name,
                    only_topic,
                    counts[only_topic],
                )

        return found_topics[-1]

    if log:
        _LOGGER.debug(
            "No connection topics found for device %s",
            device_name,
        )
    return None


def process_message_payload(
    hass: HomeAssistant,
    topic: str,
    payload: Any,
    payload_online: str | None = None,
    payload_offline: str | None = None,
) -> str | None:
    """Process unsafe payload.

    Returns "online", "offline" or None for an unusable payload. Without custom
    payloads the usual values (online, on, true, 1) count as online. With one or
    both custom payloads set, those decide; anything else is the opposite state.
    """

    if isinstance(payload, (bytes, bytearray)):
        payload_raw = payload.decode("utf-8", errors="ignore").strip()
    elif isinstance(payload, (str, int, float, bool)):
        payload_raw = str(payload).strip()
    else:
        _LOGGER.warning(
            "Message on %s ignored, unsupported payload type %s: %s",
            topic,
            type(payload),
            payload,
        )
        return None

    if payload_raw.startswith(("{", "[")):
        try:
            json_payload = json.loads(payload_raw)
        except ValueError:
            _LOGGER.warning("Message on %s ignored, invalid JSON: %s", topic, payload_raw)
            return None

        message = None
        if isinstance(json_payload, dict):
            for key in ("state", "status", "availability"):
                if json_payload.get(key) is not None:
                    message = json_payload[key]
                    break
        if message is None:
            _LOGGER.warning(
                "Message on %s ignored, no state, status or availability: %s",
                topic,
                payload_raw,
            )
            return None
    else:
        message = payload_raw

    value = str(message).strip().lower()
    if payload_online and value == payload_online.strip().lower():
        return "online"
    if payload_offline and value == payload_offline.strip().lower():
        return "offline"
    if payload_online:
        return "offline"
    if payload_offline:
        return "online"
    if value in ("online", "on", "true", "1"):
        return "online"
    return "offline"
