"""Use a standalone sidebar entry only when profiles cannot start the domain."""

import asyncio
import logging
import re

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_IGNORE,
    SOURCE_IMPORT,
    SOURCE_SYSTEM,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.start import async_at_started

from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_PANEL, is_panel_entry
from .frontend import owns_sidebar_panel

_LOGGER = logging.getLogger(__name__)
_TRACKER = f"{DOMAIN}_panel_lifecycle"


def _pristine_panel(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Only retire our original, empty, unmodified sidebar placeholder."""
    return (
        entry.domain == DOMAIN
        and entry.data == {CONF_ENTRY_TYPE: ENTRY_TYPE_PANEL}
        and (entry.version, entry.minor_version) == (1, 1)
        and entry.source in (SOURCE_USER, SOURCE_SYSTEM)
        and entry.state is ConfigEntryState.LOADED
        and entry.disabled_by is None
        and entry.title == "Circadian Pro"
        and re.fullmatch(rf"{DOMAIN}(:panel)+", entry.unique_id or "") is not None
        and not entry.options
        and not entry.subentries
        and not entry.discovery_keys
        and not entry.pref_disable_new_entities
        and not entry.pref_disable_polling
        and not entry.setup_lock.locked()
        and not dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        and not dr.async_child_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        and not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        and not any(
            getattr(issue, "config_entry_id", None) == entry.entry_id
            for issue in ir.async_get(hass).issues.values()
        )
    )


class _PanelLifecycle:
    """Reconcile only on actual entry changes, never on a light or switch event."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.lock = asyncio.Lock()
        self.enabled: set[str] = set()
        self.pending = False

    @callback
    def changed(self, change: ConfigEntryChange, entry: ConfigEntry) -> None:
        """Ignore temporary unloads, explicit panel deletion and other domains."""
        if entry.domain != DOMAIN or entry.source == SOURCE_IGNORE or self.hass.is_stopping:
            return
        if change is ConfigEntryChange.REMOVED:
            self.enabled.discard(entry.entry_id)
            return  # Profile deletion is handled synchronously by async_remove_entry.
        if not is_panel_entry(entry):
            if entry.disabled_by is not None:
                if entry.entry_id in self.enabled:
                    self.enabled.remove(entry.entry_id)
                    if not self.enabled:
                        self.hass.async_create_task(
                            self.restore(), "Circadian Pro restore sidebar", eager_start=False,
                        )
                return
            self.enabled.add(entry.entry_id)
        if entry.state is ConfigEntryState.LOADED and self.enabled and not self.pending:
            # Run after HA releases the entry's setup lock, including on startup.
            self.pending = True
            self.hass.async_create_task(
                self.retire(), "Circadian Pro check sidebar", eager_start=False,
            )

    async def retire(self) -> None:
        """A successfully loaded profile now keeps the sidebar across restarts."""
        try:
            async with self.lock:
                self.pending = False
                if self.hass.is_stopping or not owns_sidebar_panel(self.hass):
                    return
                entries = self.hass.config_entries.async_entries(DOMAIN)
                panels = [entry for entry in entries if is_panel_entry(entry)]
                if len(panels) != 1 or not any(
                    entry.state is ConfigEntryState.LOADED
                    and entry.disabled_by is None
                    and entry.source != SOURCE_IGNORE
                    and not is_panel_entry(entry)
                    and self.hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("platform_setup_complete")
                    for entry in entries
                ):
                    return
                if _pristine_panel(self.hass, panels[0]):
                    await self.hass.config_entries.async_remove(panels[0].entry_id)
        except Exception:
            _LOGGER.exception("Could not retire the empty Circadian Pro panel entry")

    async def restore(self) -> None:
        """Recheck under the lock in case an admin already added another entry."""
        try:
            async with self.lock:
                if self.hass.is_stopping or any(
                    is_panel_entry(entry)
                    or (entry.disabled_by is None and entry.source != SOURCE_IGNORE)
                    for entry in self.hass.config_entries.async_entries(DOMAIN)
                ):
                    return
                # The last profile was removed/disabled by the user. Restore the
                # normal, removable activation entry, not a protected system one.
                await self.hass.config_entries.flow.async_init(
                    DOMAIN, context={"source": SOURCE_USER},
                    data={CONF_ENTRY_TYPE: ENTRY_TYPE_PANEL},
                )
        except Exception:
            _LOGGER.exception("Could not restore the Circadian Pro panel entry")


@callback
def async_track_panel(hass: HomeAssistant) -> None:
    """Start once, outside profile runtime and outside recovery/config checks."""
    if _TRACKER in hass.data or hass.config.safe_mode or hass.config.recovery_mode:
        return
    tracker = hass.data[_TRACKER] = _PanelLifecycle(hass)

    @callback
    def started(hass: HomeAssistant) -> None:
        # Include profiles added by import flows during Home Assistant startup.
        tracker.enabled = {
            entry.entry_id
            for entry in hass.config_entries.async_entries(
                DOMAIN, include_ignore=False, include_disabled=False,
            )
            if not is_panel_entry(entry)
        }
        async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, tracker.changed)
        hass.async_create_task(tracker.retire(), "Circadian Pro check sidebar", eager_start=False)

    async_at_started(hass, started)


@callback
def async_defer_yaml_removal(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Wait for startup, then recheck the import before taking its setup lock."""
    async def remove(hass: HomeAssistant) -> None:
        if (
            _TRACKER in hass.data
            and not hass.is_stopping
            and hass.config_entries.async_get_entry(entry.entry_id) is entry
            and entry.domain == DOMAIN
            and entry.source == SOURCE_IMPORT
            and entry.disabled_by is None
            and not is_panel_entry(entry)
            and entry.unique_id not in hass.data.get(DOMAIN, {}).get("__yaml__", ())
        ):
            await hass.config_entries.async_remove(entry.entry_id)

    async_at_started(hass, remove)


async def async_profile_removed(hass: HomeAssistant) -> None:
    """Finish restoring before HA checks whether to offer package removal."""
    if (tracker := hass.data.get(_TRACKER)) is not None:
        await tracker.restore()
