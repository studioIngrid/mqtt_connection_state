"""Config flow for MQTT connection state custom integration."""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.components.mqtt.util import valid_publish_topic
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, selector
from homeassistant.helpers.entity_component import DiscoveryInfoType

from .const import (
    CONF_DEVICE_ID,
    CONF_ERROR_BASE,
    CONF_NAME,
    CONF_PAYLOAD_OFFLINE,
    CONF_PAYLOAD_ONLINE,
    CONF_TOPIC,
    DOMAIN,
    DOMAIN_NAME,
    SUBENTRY_TYPE_DEVICE,
    SUBENTRY_TYPE_TOPIC,
)
from .helpers import (
    async_add_device_subentry,
    configured_source_device_ids,
    find_connection_topic,
    main_entry,
)

_LOGGER = logging.getLogger(__name__)


class ConfigFlowConfig(ConfigFlow, domain=DOMAIN):
    """Config flow.

    One config entry holds the integration; every device is a subentry of it.
    """

    VERSION = 2

    def __init__(self) -> None:
        """Initialize."""
        self._discovery_info: dict | None = None

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types: a device, or a free MQTT topic."""
        return {
            SUBENTRY_TYPE_DEVICE: DeviceSubentryFlow,
            SUBENTRY_TYPE_TOPIC: TopicSubentryFlow,
        }

    async def async_step_user(
        self,
        user_input: dict | None = None,
    ) -> ConfigFlowResult:
        """Create the one config entry; devices are added as subentries."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            return self.async_create_entry(title=DOMAIN_NAME, data={})

        return self.async_show_form(step_id=SOURCE_USER)

    async def async_step_integration_discovery(
        self,
        discovery_info: DiscoveryInfoType,
    ) -> ConfigFlowResult:
        """Handle integration discovery."""
        self._discovery_info = discovery_info

        # Unique ID to allow ignore
        await self.async_set_unique_id(discovery_info[CONF_DEVICE_ID])
        self._abort_if_unique_id_configured()

        entry = main_entry(self.hass)
        if entry is None:
            return self.async_abort(reason="not_configured")
        if discovery_info[CONF_DEVICE_ID] in configured_source_device_ids(self.hass):
            return self.async_abort(reason="already_configured")

        self.context["title_placeholders"] = {
            "name": discovery_info.get("name"),
            "manufacturer": discovery_info.get("manufacturer"),
            "model": discovery_info.get("model"),
        }

        return await self.async_step_from_discovery()

    async def async_step_from_discovery(
        self,
        user_input: dict | None = None,
    ) -> ConfigFlowResult:
        """Confirm a discovered device and add it as a subentry."""

        assert self._discovery_info is not None
        device_name = self._discovery_info.get("name")

        if not device_name:
            device_registry = dr.async_get(self.hass)
            device = device_registry.async_get(self._discovery_info.get(CONF_DEVICE_ID))
            device_name = device.name if device else "unknown device"

        if user_input is not None:
            check, errors, connection_topic = await validate_input(
                self.hass, self._discovery_info
            )
            entry = main_entry(self.hass)
            if check and entry is not None:
                async_add_device_subentry(
                    self.hass,
                    entry,
                    device_id=self._discovery_info[CONF_DEVICE_ID],
                    title=device_name,
                    topic=connection_topic,
                )
                return self.async_abort(reason="device_added")

            return self.async_show_form(
                step_id="from_discovery",
                errors=errors,
                description_placeholders={
                    "device_name": device_name,
                    "connection_topic": connection_topic or "not found",
                },
            )

        connection_topic = find_connection_topic(
            self.hass, self._discovery_info.get(CONF_DEVICE_ID), log=False
        )
        return self.async_show_form(
            step_id="from_discovery",
            description_placeholders={
                "device_name": device_name,
                "connection_topic": connection_topic or "not found",
            },
        )


class DeviceSubentryFlow(ConfigSubentryFlow):
    """Add a device to monitor."""

    async def async_step_user(
        self,
        user_input: dict | None = None,
    ) -> SubentryFlowResult:
        """Pick an MQTT device."""
        errors: dict[str, str] = {}

        if user_input is not None:
            device_id = user_input[CONF_DEVICE_ID]
            if device_id in configured_source_device_ids(self.hass):
                errors[CONF_ERROR_BASE] = "already_configured"
            else:
                check, errors, connection_topic = await validate_input(
                    self.hass, user_input
                )
                if check:
                    device = dr.async_get(self.hass).async_get(device_id)
                    return self.async_create_entry(
                        title=device.name if device else "unknown device",
                        data={
                            CONF_DEVICE_ID: device_id,
                            CONF_TOPIC: connection_topic,
                        },
                        unique_id=device_id,
                    )

        return self.async_show_form(
            step_id=SOURCE_USER,
            data_schema=get_schema(user_input),
            errors=errors,
        )


class TopicSubentryFlow(ConfigSubentryFlow):
    """Add or change a connection state entity for any MQTT topic."""

    async def async_step_user(
        self,
        user_input: dict | None = None,
    ) -> SubentryFlowResult:
        """Add a topic."""
        return await self._async_step_form("user", user_input)

    async def async_step_reconfigure(
        self,
        user_input: dict | None = None,
    ) -> SubentryFlowResult:
        """Change a topic."""
        return await self._async_step_form("reconfigure", user_input)

    async def _async_step_form(
        self, step_id: str, user_input: dict | None
    ) -> SubentryFlowResult:
        """Show or process the topic form."""
        errors: dict[str, str] = {}
        reconfigure = step_id == "reconfigure"
        current = self._get_reconfigure_subentry() if reconfigure else None
        defaults = user_input or (dict(current.data) if current else {})

        if user_input is not None:
            topic = user_input[CONF_TOPIC].strip()
            try:
                valid_publish_topic(topic)
            except vol.Invalid:
                errors[CONF_TOPIC] = "invalid_topic"
            else:
                unique_id = f"{SUBENTRY_TYPE_TOPIC}:{topic}"
                taken = any(
                    sub.unique_id == unique_id
                    and (current is None or sub.subentry_id != current.subentry_id)
                    for sub in self._get_entry().subentries.values()
                )
                if taken:
                    errors[CONF_ERROR_BASE] = "already_configured"
                else:
                    data = {
                        CONF_NAME: user_input[CONF_NAME].strip(),
                        CONF_TOPIC: topic,
                        CONF_PAYLOAD_ONLINE: user_input.get(CONF_PAYLOAD_ONLINE) or None,
                        CONF_PAYLOAD_OFFLINE: user_input.get(CONF_PAYLOAD_OFFLINE)
                        or None,
                    }
                    _LOGGER.debug("Topic %s: %s", "changed" if current else "added", topic)
                    if current:
                        return self.async_update_and_abort(
                            self._get_entry(),
                            current,
                            title=data[CONF_NAME],
                            unique_id=unique_id,
                            data=data,
                        )
                    return self.async_create_entry(
                        title=data[CONF_NAME], data=data, unique_id=unique_id
                    )

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_NAME, default=defaults.get(CONF_NAME, vol.UNDEFINED)
                    ): str,
                    vol.Required(
                        CONF_TOPIC, default=defaults.get(CONF_TOPIC, vol.UNDEFINED)
                    ): str,
                    vol.Optional(
                        CONF_PAYLOAD_ONLINE,
                        description={"suggested_value": defaults.get(CONF_PAYLOAD_ONLINE)},
                    ): str,
                    vol.Optional(
                        CONF_PAYLOAD_OFFLINE,
                        description={"suggested_value": defaults.get(CONF_PAYLOAD_OFFLINE)},
                    ): str,
                }
            ),
            errors=errors,
        )


def get_schema(user_input: dict | None = None) -> vol.Schema:
    """Return the user step schema."""
    if user_input is None:
        user_input = {}

    return vol.Schema(
        {
            vol.Required(
                CONF_DEVICE_ID,
                default=user_input.get(CONF_DEVICE_ID),
            ): selector.DeviceSelector(
                config=selector.DeviceSelectorConfig(
                    filter=[selector.DeviceFilterSelectorConfig(integration="mqtt")]
                )
            )
        }
    )


async def validate_input(
    hass: HomeAssistant, user_input: dict
) -> tuple[bool, dict[str, str], str | None]:
    """Validate the selected device and resolve connection topic."""

    errors: dict[str, str] = {}
    connection_topic: str | None = None

    device_id = user_input.get(CONF_DEVICE_ID, "")
    device_registry = dr.async_get(hass)

    if not device_registry.async_get(device_id):
        _LOGGER.debug("Validation failed: unknown device %s", device_id)
        errors[CONF_ERROR_BASE] = "device_unknown"
        return False, errors, None

    connection_topic = find_connection_topic(hass, device_id)

    if not connection_topic:
        _LOGGER.debug("Validation failed: no connection topic for device %s", device_id)
        errors[CONF_ERROR_BASE] = "no_connection_topic"
        return False, errors, None

    return True, errors, connection_topic
