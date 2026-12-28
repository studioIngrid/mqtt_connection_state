"""Migrations for upgrades: composite device ids (HA 2026.8) and the move to subentries."""

from __future__ import annotations

import logging
from types import MappingProxyType

from homeassistant.config_entries import SOURCE_IGNORE, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.helper_integration import async_remove_helper_devices

from .const import (
    CONF_DEVICE_ID,
    CONF_TOPIC,
    DOMAIN,
    DOMAIN_NAME,
    SUBENTRY_TYPE_DEVICE,
)
from .helpers import resolve_source_device_id

_LOGGER = logging.getLogger(__name__)

MIGRATION_FLAG = "_composite_split_migrated"


def _owning_entry_id(device: dr.DeviceEntry) -> str | None:
    """Return the config entry a device belongs to."""

    return getattr(device, "config_entry_id", None) or device.primary_config_entry


def _is_stale(registry: dr.DeviceRegistry, device_id: str) -> bool:
    """Return whether a device id is a pre-2026.8 composite id.

    Not the same as "the device is gone": async_get() synthesizes a read-only
    composite device for such an id, so it never returns None and cannot be used
    to detect a reference which needs rewriting.
    """

    # async_get() synthesizes a composite device for such an id; without composite
    # devices it resolves to nothing.
    return (
        registry.async_get(device_id) is not None
        and registry.async_get(device_id, include_composite_devices=False) is None
    )


def _resolve_target(
    registry: dr.DeviceRegistry,
    composite_id: str,
    own_entry_ids: set[str],
) -> dr.DeviceEntry | None:
    """Return the live device a pre-2026.8 composite device id should point to.

    Returns None when the id is not a composite id, when this integration was not
    part of the composite, or when the remaining device would be ambiguous.
    """

    get_splits = getattr(registry, "async_get_devices_for_composite_device_id", None)
    if not callable(get_splits):
        return None  # HA < 2026.8 never split any device

    splits = list(get_splits(composite_id))
    if not any(_owning_entry_id(device) in own_entry_ids for device in splits):
        return None  # not ours to repair

    others = [
        device for device in splits if _owning_entry_id(device) not in own_entry_ids
    ]
    if len(others) != 1:
        return None  # ambiguous, leave it to the user
    return others[0]


async def async_migrate_composite_device_ids(hass: HomeAssistant) -> None:
    """Rewrite stale composite device ids, once per Home Assistant start."""

    if hass.data.setdefault(DOMAIN, {}).get(MIGRATION_FLAG):
        return
    hass.data[DOMAIN][MIGRATION_FLAG] = True

    registry = dr.async_get(hass)
    own_entry_ids = {
        entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)
    }
    if not own_entry_ids:
        return

    own_repaired = 0
    external_repaired = 0
    reload_entry_ids: set[str] = set()

    for entry in hass.config_entries.async_entries():
        # A device reference lives in data or in options, depending on the
        # integration which stored it.
        for field in ("data", "options"):
            device_id = getattr(entry, field).get(CONF_DEVICE_ID)
            if not isinstance(device_id, str):
                continue
            if not _is_stale(registry, device_id):
                continue
            if not (target := _resolve_target(registry, device_id, own_entry_ids)):
                continue
            hass.config_entries.async_update_entry(
                entry,
                **{field: {**getattr(entry, field), CONF_DEVICE_ID: target.id}},
            )
            if entry.entry_id in own_entry_ids:
                own_repaired += 1
            else:
                external_repaired += 1
                reload_entry_ids.add(entry.entry_id)

        for subentry in list(entry.subentries.values()):
            sub_device_id = subentry.data.get(CONF_DEVICE_ID)
            if not isinstance(sub_device_id, str):
                continue
            if not _is_stale(registry, sub_device_id):
                continue
            if not (target := _resolve_target(registry, sub_device_id, own_entry_ids)):
                continue
            hass.config_entries.async_update_subentry(
                entry,
                subentry,
                data={**subentry.data, CONF_DEVICE_ID: target.id},
            )
            external_repaired += 1
            reload_entry_ids.add(entry.entry_id)

    if not own_repaired and not external_repaired:
        return

    _LOGGER.info(
        "Repaired %s own and %s external device reference(s) left behind by the "
        "composite device split in HA 2026.8",
        own_repaired,
        external_repaired,
    )

    # Integrations which cached a now-repaired reference need to look again; our own
    # entries are set up right after this migration and need no reload.
    for entry_id in reload_entry_ids - own_entry_ids:
        hass.config_entries.async_schedule_reload(entry_id)


async def async_migrate_legacy_entries(hass: HomeAssistant) -> None:
    """Fold the one-config-entry-per-device layout into subentries.

    Until 0.4.x every monitored device was a config entry of its own. Now there
    is a single entry with a subentry per device. The oldest legacy entry
    becomes that single entry; the others are turned into subentries and
    removed. Each device's binary sensor is moved to its subentry with the same
    entity id, so history, dashboards and automations keep working. Several
    legacy entries for the same device (duplicates) collapse into one subentry.
    """

    legacy = sorted(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.source != SOURCE_IGNORE and CONF_DEVICE_ID in entry.data
        ),
        key=lambda entry: entry.created_at,
    )
    if not legacy:
        return

    main = next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.unique_id == DOMAIN
        ),
        legacy[0],
    )
    entity_registry = er.async_get(hass)
    seen = {sub.unique_id for sub in main.subentries.values()}
    to_remove = []
    moved = 0

    for entry in legacy:
        stored = entry.data[CONF_DEVICE_ID]
        device_id = resolve_source_device_id(hass, stored) or stored

        # The old layout forked a device per entry (HA 2026.8); drop those forks
        # while this entry still owns them. Targeted at this entry only.
        async_remove_helper_devices(
            hass,
            helper_config_entry_id=entry.entry_id,
            source_device_id=device_id,
            remove_all_devices=True,
        )

        if device_id in seen:
            _LOGGER.debug("Dropping duplicate entry %s for device %s", entry.title, device_id)
            if entry is not main:
                to_remove.append(entry)
            continue
        seen.add(device_id)

        subentry = ConfigSubentry(
            data=MappingProxyType(
                {CONF_DEVICE_ID: device_id, CONF_TOPIC: entry.data.get(CONF_TOPIC)}
            ),
            subentry_type=SUBENTRY_TYPE_DEVICE,
            title=entry.title,
            unique_id=device_id,
        )
        hass.config_entries.async_add_subentry(main, subentry)

        entity_id = entity_registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry.entry_id}_connection_state"
        )
        if entity_id:
            entity_registry.async_update_entity(
                entity_id,
                config_entry_id=main.entry_id,
                config_subentry_id=subentry.subentry_id,
                new_unique_id=f"{subentry.subentry_id}_connection_state",
            )
        moved += 1
        if entry is not main:
            to_remove.append(entry)

    hass.config_entries.async_update_entry(
        main, data={}, title=DOMAIN_NAME, unique_id=DOMAIN, version=2
    )
    for entry in to_remove:
        await hass.config_entries.async_remove(entry.entry_id)

    _LOGGER.info(
        "Migrated %d config entries into one entry with %d device subentries "
        "(%d duplicate entries dropped)",
        len(legacy),
        moved,
        len(legacy) - moved,
    )
