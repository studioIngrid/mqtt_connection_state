"""Repair device references broken by the composite device split in HA 2026.8.

Home Assistant 2026.8 restricts a device to a single config entry. Devices which
belonged to several config entries were split into one device per entry, and the
original device id no longer refers to a registered device - it only survives as
``composite_device_id`` on each of the split devices.

Until version 0.4.0 this integration attached its entities to the MQTT device by
reusing that device's identifiers, which turned every one of those devices into a
composite device. After the 2026.8 migration two kinds of references are left
dangling: this integration's own config entries, and any other integration which
stored one of those device ids (Battery Notes keeps one per battery note).

The migration below rewrites both to the surviving MQTT device. It only touches
composite devices this integration was part of, it skips anything ambiguous, and
it is a no-op once every reference resolves again.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import CONF_DEVICE_ID, DOMAIN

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

    is_composite = getattr(registry, "async_is_composite_device_id", None)
    return callable(is_composite) and bool(is_composite(device_id))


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
