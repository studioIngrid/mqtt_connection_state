"""MQTT connection state custom integration."""

from __future__ import annotations

import asyncio
import json
import logging

import voluptuous as vol

from homeassistant.components.mqtt import (
    async_subscribe,
    async_wait_for_mqtt_client,
    models,
)
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import (
    async_track_device_registry_updated_event,
    async_track_time_interval,
)
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DEVICE_ID,
    CONF_DISCOVERY_INTERVAL,
    CONF_TOPIC,
    DOMAIN,
    SERV_ADD_NEW_DEVICES,
    SUBENTRY_TYPE_DEVICE,
    SUBENTRY_TYPE_TOPIC,
)
from .discovery import async_discover_devices, async_trigger_discovery
from .helpers import (
    async_store_bridge_devices,
    main_entry,
    parse_bridge_devices,
    resolve_source_device_id,
)
from .migration import (
    async_migrate_composite_device_ids,
    async_migrate_legacy_entries,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

SCHEMA_NEW_CONFIG_ENTRY = vol.Schema({vol.Required("list"): str})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up discovery once."""

    hass.data.setdefault(DOMAIN, {})

    if hass.data[DOMAIN].get("_initialized"):  # already setup
        return True
    hass.data[DOMAIN]["_initialized"] = True

    # Repair references to devices which HA 2026.8 split into one device per
    # config entry; a no-op on older versions and once every id resolves again.
    await async_migrate_composite_device_ids(hass)

    # Before 0.5.0 every device had its own config entry; fold them into one
    # config entry with a subentry per device.
    await async_migrate_legacy_entries(hass)

    if "new_devices" not in hass.data[DOMAIN]:
        hass.data[DOMAIN]["new_devices"] = []
    if "seen_device_ids" not in hass.data[DOMAIN]:
        hass.data[DOMAIN]["seen_device_ids"] = set()

    _LOGGER.info("Setup discovery")
    if not await async_wait_for_mqtt_client(hass):
        _LOGGER.error("MQTT integration not available")
        return False

    discovery_lock = asyncio.Lock()

    async def _async_discovery(now=None) -> None:
        if main_entry(hass) is None:
            return
        if discovery_lock.locked():
            return
        async with discovery_lock:
            async_trigger_discovery(hass, await async_discover_devices(hass))

    @callback
    def _on_bridge_state(message: models.ReceiveMessage) -> None:
        try:
            payload = json.loads(message.payload)
        except ValueError:
            _LOGGER.debug("Ignoring bridge state %s: invalid JSON", message.topic)
            return

        if isinstance(payload, dict) and payload.get("state") == "online":
            _LOGGER.debug(
                "Bridge online on %s, running discovery",
                message.topic,
            )
            hass.async_create_task(_async_discovery())

    await async_subscribe(
        hass,
        "+/bridge/state",
        _on_bridge_state,
    )

    async def _on_bridge_devices(message: models.ReceiveMessage) -> None:
        devices = await hass.async_add_executor_job(
            parse_bridge_devices, message.payload
        )
        if devices is None:
            _LOGGER.debug("Ignoring %s: not a list of devices", message.topic)
            return
        async_store_bridge_devices(hass, message.topic.split("/", 1)[0], devices)
        # Devices without an availability entity are found through this list.
        hass.async_create_task(_async_discovery())

    await async_subscribe(hass, "+/bridge/devices", _on_bridge_devices)

    async_track_time_interval(
        hass, _async_discovery, CONF_DISCOVERY_INTERVAL, cancel_on_shutdown=True
    )

    # Register custom services in services.py
    async_setup_services(hass)

    async def async_handle_add_config_entry(call: ServiceCall) -> ServiceResponse:
        """Service handler for adding a config entry."""

        _LOGGER.debug("Run add devices action")
        try:
            payload = json.loads(call.data.get("list"))

        except ValueError as Err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="Invalid JSON string",
                translation_placeholders={},
            ) from Err

        # when flow is completed, call.hass.config_entries.flow._progress is changed, first collect the id's then execute

        ids: set[str] = {item["id"] for item in payload if "id" in item}

        entry = main_entry(call.hass)
        configured_device_ids: set[str] = {
            subentry.data[CONF_DEVICE_ID]
            for subentry in (entry.subentries.values() if entry else ())
            if CONF_DEVICE_ID in subentry.data
        }
        configured_ids = ids & configured_device_ids

        to_configure: list[dict] = []
        for flow in list(call.hass.config_entries.flow._progress.values()): # noqa: SLF001
            if flow.handler is not DOMAIN:
                continue

            device_id = flow.init_data.get("device_id")
            if device_id in (ids - configured_device_ids):
                to_configure.append(
                    {
                        "flow_id": flow.flow_id,
                        "user_input": flow.init_data,
                    }
                )

        created: set[str] = set()
        failed: set[str] = set()

        for flow in to_configure:
            result = await call.hass.config_entries.flow._async_configure(  # noqa: SLF001
                flow["flow_id"],
                flow["user_input"],
            )
            device_id = flow["user_input"].get("device_id")

            if (
                result["type"] == FlowResultType.ABORT
                and result.get("reason") == "device_added"
            ):
                created.add(device_id)
            else:
                failed.add(device_id)

        _LOGGER.info(
            "Add devices action: %d requested, %d already configured, %d added, %d failed",
            len(ids),
            len(configured_ids),
            len(created),
            len(failed),
        )
        return {
            "response": {
                "devices_requested": len(ids),
                "devices_already_configured": len(configured_ids),
                "devices_to_configure": len(to_configure),
                "devices_configure_success": len(created),
                "devices_configure_fail": len(failed),
                "device_ids": {"success": created, "failed": failed},
            }
        }

    _LOGGER.debug("Setup admin services")
    async_register_admin_service(
        hass,
        DOMAIN,
        SERV_ADD_NEW_DEVICES,
        async_handle_add_config_entry,
        schema=SCHEMA_NEW_CONFIG_ENTRY,
        supports_response=SupportsResponse.OPTIONAL,
    )

    @callback
    def _report_state(_hass: HomeAssistant) -> None:
        """Summarise migration state once everything has loaded."""
        healed = hass.data[DOMAIN].get("healed", 0)
        if healed:
            _LOGGER.info(
                "Healed %d stale device reference(s) from before the Home Assistant "
                "2026.8 device-registry migration",
                healed,
            )

    async_at_started(hass, _report_state)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the config entry; every device is a subentry."""

    hass.data.setdefault(DOMAIN, {})
    device_registry = dr.async_get(hass)

    _LOGGER.debug("Setup entry with %d devices", len(entry.subentries))
    for subentry in list(entry.subentries.values()):
        if subentry.subentry_type != SUBENTRY_TYPE_DEVICE:
            continue
        _setup_device(hass, entry, subentry, device_registry)

    # Adding or removing a device (subentry) needs a reload to create or drop
    # its entity. The sensor itself also updates its subentry (topic), which
    # must not trigger a reload, so only react to changes in the set of devices.
    def _fingerprint() -> dict[str, object]:
        # A device subentry is also updated by the sensor itself (topic), so only
        # its presence counts; a topic subentry reloads when its settings change.
        return {
            sub_id: (
                dict(sub.data) if sub.subentry_type == SUBENTRY_TYPE_TOPIC else None
            )
            for sub_id, sub in entry.subentries.items()
        }

    known = _fingerprint()

    async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
        nonlocal known
        current = _fingerprint()
        if current != known:
            known = current
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(
        entry, [Platform.BINARY_SENSOR]
    )

    return True


def _setup_device(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subentry: ConfigSubentry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Heal the device reference of a subentry and keep its title in sync."""

    _LOGGER.debug(
        "Setup device: %s, listening to topic: %s",
        subentry.title,
        subentry.data.get(CONF_TOPIC),
    )
    device_id = subentry.data.get(CONF_DEVICE_ID)

    # The stored device id may be a pre-2026.8 merged-device id that the 2026.8
    # device-registry migration turned into a non-concrete "composite". Resolve
    # it to the current concrete MQTT device and heal the subentry.
    resolved_device_id = resolve_source_device_id(hass, device_id)
    if resolved_device_id and resolved_device_id != device_id:
        _LOGGER.debug("Heal device reference: %s -> %s", device_id, resolved_device_id)
        hass.data[DOMAIN]["healed"] = hass.data[DOMAIN].get("healed", 0) + 1
        hass.config_entries.async_update_subentry(
            entry,
            subentry,
            data={**subentry.data, CONF_DEVICE_ID: resolved_device_id},
            unique_id=resolved_device_id,
        )
        device_id = resolved_device_id

    def _update_title() -> None:
        device = device_registry.async_get(device_id)
        if not device:
            return
        name = device.name_by_user if device.name_by_user is not None else device.name
        current = entry.subentries.get(subentry.subentry_id)
        if name and current and current.title != name:
            _LOGGER.info("Change device title: %s -> %s", current.title, name)
            hass.config_entries.async_update_subentry(entry, current, title=name)

    @callback
    def _async_device_registry_updated(event: Event[EventStateChangedData]) -> None:
        if event.data.get("action") == "update":
            changes = event.data.get("changes", {})
            if "name" in changes or "name_by_user" in changes:
                _update_title()

    _update_title()

    entry.async_on_unload(
        async_track_device_registry_updated_event(
            hass, [device_id], _async_device_registry_updated
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""

    return await hass.config_entries.async_unload_platforms(
        entry, [Platform.BINARY_SENSOR]
    )
