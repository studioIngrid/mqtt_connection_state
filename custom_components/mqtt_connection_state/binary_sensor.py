"""Binary sensor platform for MQTT connection state custom integration."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.mqtt import async_subscribe, models
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_device_registry_updated_event

from .const import CONF_DEVICE_ID, CONF_TOPIC, DOMAIN
from .helpers import (
    find_connection_topic,
    process_message_payload,
    resolve_source_device_id,
)

_LOGGER = logging.getLogger(__name__)


def _friendly_names(payload: Any) -> set[str] | None:
    """Return the friendly names from a Z2M bridge/devices or bridge/groups payload."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    return {
        item["friendly_name"]
        for item in data
        if isinstance(item, dict) and isinstance(item.get("friendly_name"), str)
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize from the config entry."""
    # _LOGGER.info("Initialize binary_sensor: %s", entry.title)
    async_add_entities([MqttConnectionSensorEntity(hass, entry)])


class MqttConnectionSensorEntity(BinarySensorEntity):
    """Binary Sensor Entity."""

    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "connection_state"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize Sensor."""
        _LOGGER.debug("Setup Binary Sensor: %s", entry.title)

        self.hass = hass
        self._startup_listener = None
        self.entry = entry
        self.entity_id = async_generate_entity_id(
            BINARY_SENSOR_DOMAIN + ".{}_connection_state", entry.title, hass=hass
        )

        # The stored id can be a pre-2026.8 merged-device id; resolve it to the
        # current concrete MQTT device.
        stored_device_id = entry.data[CONF_DEVICE_ID]
        device_id = resolve_source_device_id(hass, stored_device_id) or stored_device_id
        self._device_id = device_id

        device_registry = dr.async_get(hass)

        # Home Assistant 2026.8+: a device belongs to a single config entry. Link
        # this helper entity directly to the source integration's device instead
        # of declaring a DeviceInfo that carries that device's identifiers, which
        # would fork a duplicate, config-entry-owned device.
        self.device_entry = device_registry.async_get(device_id)

        self._attr_unique_id = f"{entry.entry_id}_connection_state"
        self._attr_is_on = None
        self._attr_available = True
        self._connection_topic: str | None = entry.data.get(CONF_TOPIC)

        self._unsubscribe = None
        self._unsub_device = None
        self._unsub_bridge = None
        self._message_received = None
        self._bridge_recheck_task: asyncio.Task | None = None
        self._last_mqtt_message: datetime | None = None

        # Zigbee2MQTT keeps the retained availability message ("online") on the
        # broker when a device disappears from its database, so no "offline"
        # ever arrives. bridge/devices and bridge/groups (retained) list what
        # Z2M still knows; a name missing from both means the device is gone.
        self._unsub_bridge_lists: list = []
        self._bridge_names: dict[str, set[str]] = {}
        self._bridge_missing = False
        self._reported_on: bool | None = None

    @property
    def _device_name(self) -> str:
        """Best-effort device name for logs and events."""
        if self.device_entry and self.device_entry.name:
            return self.device_entry.name
        return self.entry.title

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        device_registry = dr.async_get(self.hass)

        async def _async_delayed_resolve() -> None:
            await asyncio.sleep(1)

            new_topic = find_connection_topic(self.hass, self._device_id, log=False)

            if new_topic and new_topic != self._connection_topic:
                _LOGGER.info(
                    "Connection topic updated via registry: %s -> %s",
                    self._connection_topic,
                    new_topic,
                )

                if self._unsubscribe:
                    self._unsubscribe()
                    self._unsubscribe = None

                self._connection_topic = new_topic
                self.hass.config_entries.async_update_entry(
                    self.entry,
                    data={**self.entry.data, CONF_TOPIC: new_topic},
                )

                self._unsubscribe = await async_subscribe(
                    self.hass,
                    new_topic,
                    self._message_received,
                )

        @callback
        def _on_device_registry_updated(event: Event) -> None:
            if event.data.get("action") == "remove":
                return

            if event.data.get("device_id") != self._device_id:
                return

            new_device_entry = device_registry.async_get(self._device_id)
            if (
                new_device_entry.config_entry_id if new_device_entry else None
            ) is None:
                return

            _LOGGER.debug(
                "Registry updated, check topic of %s",
                self._device_name,
            )
            self.hass.async_create_task(_async_delayed_resolve())

        async def _on_bridge_state(message: models.ReceiveMessage) -> None:
            try:
                payload = json.loads(message.payload)
            except ValueError:
                return

            if payload["state"] == "online":
                # if a message has been received in the last minute before bride online state don't recheck.
                now = datetime.now(UTC)
                if (
                    self._last_mqtt_message
                    and now - self._last_mqtt_message < timedelta(minutes=1)
                ):
                    return
                # Wait in a background task: MQTT message callbacks run as tracked
                # tasks, so sleeping here blocked Home Assistant startup for ~59 s.
                if self._bridge_recheck_task:
                    self._bridge_recheck_task.cancel()
                self._bridge_recheck_task = self.hass.async_create_background_task(
                    _async_bridge_recheck(message.topic),
                    f"mqtt_connection_state bridge recheck {self.entity_id}",
                )

        async def _async_bridge_recheck(topic: str) -> None:
            # if a massage has been receive in the first minute after bride online state don't recheck.
            await asyncio.sleep(59)
            now2 = datetime.now(UTC)
            if (
                self._last_mqtt_message
                and now2 - self._last_mqtt_message < timedelta(minutes=1)
            ):
                return

            _LOGGER.debug(
                "Bridge online on %s, check topic of %s",
                topic,
                self._device_name,
            )
            self.hass.async_create_task(_async_delayed_resolve())

        @callback
        def message_received(message: models.ReceiveMessage) -> None:
            """Receive a MQTT message."""
            self._last_mqtt_message = datetime.now(UTC)

            _LOGGER.debug(
                "Message received on %s: %s",
                message.topic,
                message.payload,
            )

            if not message.payload:
                self._handle_message_updates(None)
                return

            self.hass.async_create_task(message_received_process(message))

        async def message_received_process(message: models.ReceiveMessage) -> None:
            state_message = await self.hass.async_add_executor_job(
                process_message_payload,
                self.hass,
                message.topic,
                message.payload,
            )

            self._handle_message_updates(message.topic, state_message)

        self._message_received = message_received

        _LOGGER.debug(
            "Subscribed to topic %s",
            self._connection_topic,
        )

        self._unsubscribe = await async_subscribe(
            self.hass,
            self._connection_topic,
            message_received,
        )
        self._unsub_device = async_track_device_registry_updated_event(
            self.hass,
            [self._device_id],
            _on_device_registry_updated,
        )

        base = self._connection_topic.split("/", 1)[0]
        self._unsub_bridge = await async_subscribe(
            self.hass,
            f"{base}/bridge/state",
            _on_bridge_state,
        )

        async def _on_bridge_list(message: models.ReceiveMessage) -> None:
            kind = message.topic.rsplit("/", 1)[-1]
            names = await self.hass.async_add_executor_job(
                _friendly_names, message.payload
            )
            if names is None:
                return
            self._bridge_names[kind] = names
            self._check_bridge_lists()

        for kind in ("devices", "groups"):
            self._unsub_bridge_lists.append(
                await async_subscribe(
                    self.hass,
                    f"{base}/bridge/{kind}",
                    _on_bridge_list,
                )
            )

    def _z2m_friendly_name(self) -> str | None:
        """Return the Z2M friendly name derived from the connection topic."""
        parts = (self._connection_topic or "").split("/")
        # <base>/<friendly name, may contain slashes>/availability
        if len(parts) < 3:
            return None
        return "/".join(parts[1:-1])

    @callback
    def _check_bridge_lists(self) -> None:
        """Mark the device offline when Z2M no longer lists it."""
        # Only decide once both lists are in, otherwise groups look missing.
        if "devices" not in self._bridge_names or "groups" not in self._bridge_names:
            return
        name = self._z2m_friendly_name()
        if not name or name.startswith("bridge"):
            return
        known = name in self._bridge_names["devices"] or name in self._bridge_names["groups"]
        self._set_bridge_missing(not known)

    def _set_bridge_missing(self, missing: bool) -> None:
        if missing == self._bridge_missing:
            return
        if missing:
            _LOGGER.warning(
                "%s is no longer known by Zigbee2MQTT (not in bridge/devices), "
                "marking connection as offline",
                self._z2m_friendly_name(),
            )
        else:
            _LOGGER.info(
                "%s is known by Zigbee2MQTT again", self._z2m_friendly_name()
            )
        old_state = self._attr_is_on
        old_available = self._attr_available
        self._bridge_missing = missing
        if missing:
            self._attr_is_on = False
        else:
            self._attr_is_on = self._reported_on
        self._attr_available = True
        self._notify_change(old_state, old_available, self._connection_topic)

    async def async_will_remove_from_hass(self) -> None:
        """When removing unsubscribe all."""

        for unsub in self._unsub_bridge_lists:
            unsub()
        self._unsub_bridge_lists = []

        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None

        if self._unsub_device:
            self._unsub_device()
            self._unsub_device = None

        if self._unsub_bridge:
            self._unsub_bridge()
            self._unsub_bridge = None

        if self._bridge_recheck_task:
            self._bridge_recheck_task.cancel()
            self._bridge_recheck_task = None

    def _handle_message_updates(self, state_topic, state_message: str | None) -> None:
        old_state = self._attr_is_on
        old_available = self._attr_available

        if state_message is None:
            self._attr_available = False
            if old_available:
                self.async_write_ha_state()
            return

        self._reported_on = state_message == "online"
        self._attr_is_on = self._reported_on and not self._bridge_missing

        self._attr_available = True

        self._notify_change(old_state, old_available, state_topic)

    def _notify_change(
        self, old_state: bool | None, old_available: bool, state_topic: str | None
    ) -> None:
        """Write the state and fire the changed event when something changed."""
        if old_state != self._attr_is_on or old_available != self._attr_available:
            self.async_write_ha_state()

            event_data = {
                "topic": state_topic,
                "state": "online" if self._attr_is_on else "offline",
                "device_id": self._device_id,
                "device_name": self._device_name,
                "entity_id": self.entity_id,
            }

            def _fire_event(_event=None):
                self.hass.bus.fire(
                    DOMAIN + "_changed",
                    event_data,
                )

            if self.hass.is_running:
                _fire_event()
                return
            if self._startup_listener is None:
                self._startup_listener = self.hass.bus.async_listen_once(
                    EVENT_HOMEASSISTANT_STARTED,
                    _fire_event,
                )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the sensor."""
        return {
            "topic": self._connection_topic,
        }
