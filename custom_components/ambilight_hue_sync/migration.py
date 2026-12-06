"""Explicit, opt-in migration from this project's 1.x integration."""

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.loader import IntegrationNotFound, async_get_integration

from .const import CONF_BRIDGE_ID, DOMAIN

LEGACY = "hue_entertainment"
LEGACY_ENTRY = "ambilight_hue_sync_migrated_from"
DOCUMENTATION = "https://github.com/TheVosh/ha-ambilight-hue-sync"
_SUFFIXES = {"entertainment_active", "connected", "ambilight_hue_sync", "status"}


async def async_legacy_entry(hass: HomeAssistant) -> config_entries.ConfigEntry | None:
    """Only import a disabled, unambiguous entry from this repository."""
    entries = hass.config_entries.async_entries(LEGACY)
    if len(entries) != 1:
        return None
    entry = entries[0]
    if (
        entry.disabled_by != config_entries.ConfigEntryDisabler.USER
        or entry.state != config_entries.ConfigEntryState.NOT_LOADED
        or not entry.data.get(CONF_BRIDGE_ID)
    ):
        return None
    try:
        integration = await async_get_integration(hass, LEGACY)
    except IntegrationNotFound:
        return None
    manifest = integration.manifest
    if manifest.get("documentation") != DOCUMENTATION or not str(
        manifest.get("version", "")
    ).startswith("1."):
        return None
    return entry


async def async_copy_legacy_stores(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, old_id: str
) -> None:
    """Preserve pairings and saved controls without modifying the source stores."""
    for old_key, new_key in (
        (f"{LEGACY}.users", f"{DOMAIN}.users"),
        (f"{LEGACY}.{old_id}.sync_control", f"{DOMAIN}.{entry.entry_id}.sync_control"),
    ):
        target: Store[dict] = Store(hass, version=1, key=new_key)
        if await target.async_load() is not None:
            continue
        source: Store[dict] = Store(hass, version=1, key=old_key)
        data = await source.async_load()
        if data is not None:
            await target.async_save(data)


@callback
def async_move_legacy_registry(
    hass: HomeAssistant, old: config_entries.ConfigEntry, entry: config_entries.ConfigEntry
) -> None:
    """Reassociate known unloaded entities, preserving their IDs and settings."""
    bridge = entry.data[CONF_BRIDGE_ID]
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    items = er.async_entries_for_config_entry(entities, old.entry_id)
    moves = []
    for item in items:
        suffix = item.unique_id.removeprefix(f"{old.entry_id}_")
        if item.platform != LEGACY or suffix not in _SUFFIXES:
            continue
        new_unique = f"{entry.entry_id}_{suffix}"
        if hass.states.get(item.entity_id) is not None:
            raise ValueError(f"Legacy entity is still running: {item.entity_id}")
        if entities.async_get_entity_id(item.domain, DOMAIN, new_unique):
            raise ValueError("A target registry entry already exists.")
        moves.append((item, new_unique))
    lookup = getattr(devices, "async_get_device_by_identifier", None)
    if lookup is not None:
        # HA 2026.12 scopes device identifiers to a single config entry. The
        # older add_config_entry_id would only queue a move until old removal.
        device = lookup((LEGACY, bridge), old.entry_id)
        if device is not None:
            existing = lookup((DOMAIN, bridge), entry.entry_id)
            if existing and existing.id != device.id:
                raise ValueError("A target bridge device already exists.")
            move: dict = {
                "new_config_entry_id": entry.entry_id,
                "new_identifiers": (set(device.identifiers) - {(LEGACY, bridge)})
                | {(DOMAIN, bridge)},
            }
            # Move the entities first without a device assignment. On this Core
            # generation the device move deletes entities of the previous owner.
            for item, new_unique in moves:
                entities.async_update_entity_platform(
                    item.entity_id,
                    DOMAIN,
                    new_config_entry_id=entry.entry_id,
                    new_unique_id=new_unique,
                    new_device_id=None,
                )
            devices.async_update_device(device.id, **move)
            for item, _ in moves:
                entity_changes: dict = {"device_id": item.device_id}
                if item.disabled_by == er.RegistryEntryDisabler.CONFIG_ENTRY:
                    entity_changes["disabled_by"] = None
                entities.async_update_entity(item.entity_id, **entity_changes)
            return
    else:
        device = devices.async_get_device(identifiers={(LEGACY, bridge)})
        if device and old.entry_id in device.config_entries:
            existing = devices.async_get_device(identifiers={(DOMAIN, bridge)})
            if existing and existing.id != device.id:
                raise ValueError("A target bridge device already exists.")
            changes: dict = {}
            if device.disabled_by == dr.DeviceEntryDisabler.CONFIG_ENTRY:
                changes["disabled_by"] = None
            devices.async_update_device(
                device.id,
                add_config_entry_id=entry.entry_id,
                merge_identifiers={(DOMAIN, bridge)},
                **changes,
            )
    for item, new_unique in moves:
        entities.async_update_entity_platform(
            item.entity_id,
            DOMAIN,
            new_config_entry_id=entry.entry_id,
            new_unique_id=new_unique,
        )
        if item.disabled_by == er.RegistryEntryDisabler.CONFIG_ENTRY:
            entities.async_update_entity(item.entity_id, disabled_by=None)
