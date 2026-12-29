"""Exercise real HA config flows, registries, switch setup and persisted restarts.

Run inside the pinned, network-isolated Core images in panel-lifecycle.yml.
Each phase runs in a fresh process against the same temporary configuration.
"""

import asyncio
import json
import logging
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from homeassistant import bootstrap, loader
from homeassistant.components import frontend
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

DOMAIN = "circadian_pro"
PANEL = "circadian-pro-calibration"
PHASES = (
    ("legacy", "upgrade", "rollback", "upgrade"),
    ("activate", "create", "disable", "enable", "parallel", "remove", "uninstall", "verify"),
    ("custom", "preserved"),
    ("yaml", "yaml_restart", "yaml_removed"),
)
LEGACY = {"legacy", "rollback"}


class CheckLogs(logging.Handler):
    """Treat errors reported by HA in background jobs as test failures."""

    def __init__(self, legacy):
        super().__init__(logging.WARNING)
        self.legacy = legacy
        self.failures = []

    def emit(self, record):
        if record.levelno >= logging.ERROR or (
            not self.legacy and DOMAIN in record.getMessage() and "deprecated" in record.getMessage().lower()
        ):
            self.failures.append(record.getMessage())


def snapshot(hass):
    """Include the entry, configuration, device and switch identities and live states."""
    data = {}
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get("entry_type") == "panel":
            continue
        assert entry.state is ConfigEntryState.LOADED, (entry.title, entry.state, entry.reason)
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert len(devices) == 1 and len(entities) == 4, (entry.title, devices, entities)
        switches = {e.entity_id: [e.unique_id, hass.states.get(e.entity_id).state] for e in entities}
        assert all(state in ("on", "off") for _, state in switches.values()), switches
        data[entry.entry_id] = [entry.title, entry.unique_id, dict(entry.data), dict(entry.options),
                                devices[0].id, switches]
    return data


async def phase(hass, name, baseline):
    manager = hass.config_entries

    def entries():
        return manager.async_entries(DOMAIN)

    def panel_entry():
        panels = [e for e in entries() if e.data.get("entry_type") == "panel"]
        assert len(panels) == 1, [(e.title, e.state) for e in entries()]
        assert panels[0].state is ConfigEntryState.LOADED
        assert panels[0].source == "user"
        return panels[0]

    def sidebar():
        panel = hass.data[frontend.DATA_PANELS][PANEL]
        assert panel.config_panel_domain == DOMAIN and panel.require_admin

    if name == "verify":
        assert not entries() and DOMAIN not in manager.async_domains()
        assert PANEL not in hass.data.get(frontend.DATA_PANELS, {})
        return
    if name in ("activate", "legacy", "custom"):
        assert not entries()
        source = "system" if name == "legacy" else "user"
        result = await manager.flow.async_init(DOMAIN, context={"source": source})
        assert result["type"] == "create_entry", result
        await hass.async_block_till_done()
        sidebar()
        if name == "activate":
            assert entries() == [panel_entry()]
            return
        if name == "custom":
            manager.async_update_entry(panel_entry(), title="Control panel", pref_disable_polling=True)
            result = await manager.flow.async_init(DOMAIN, context={"source": "user"})
            result = await manager.flow.async_configure(result["flow_id"], {"name": "Circadian Pro"})
            assert result["type"] == "create_entry", result
            await hass.async_block_till_done()
            assert len(entries()) == 2 and panel_entry().title == "Control panel"
            return snapshot(hass)
    sidebar()
    if name == "preserved":
        assert panel_entry().title == "Control panel" and panel_entry().pref_disable_polling
        assert snapshot(hass) == baseline and len(entries()) == 2
        return
    if name in ("yaml", "yaml_restart", "yaml_removed"):
        if name == "yaml_removed":
            assert entries() == [panel_entry()]
        else:
            assert len(entries()) == 1 and entries()[0].source == "import"
            assert len(snapshot(hass)) == 1
        return
    if name in ("create", "legacy"):
        if name == "create":
            assert entries() == [panel_entry()]
        for title in ("Kitchen", "Reading", "Hall", "Office"):
            result = await manager.flow.async_init(DOMAIN, context={"source": "user"})
            if result.get("step_id") == "menu":
                result = await manager.flow.async_configure(result["flow_id"], {"action": "new"})
            assert result["step_id"] == "user", result
            result = await manager.flow.async_configure(result["flow_id"], {"name": title})
            assert result["type"] == "create_entry", result
            await hass.async_block_till_done()
            entry = result["result"]
            manager.async_update_entry(entry, options={**entry.options, "cal_rgb_warm_g": 82})
            assert await manager.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            if name == "create":
                assert all(e.data.get("entry_type") != "panel" for e in entries())
        assert len(entries()) == 4 + int(name == "legacy")
        sidebar()
        # Turn one master off. This is different from disabling a configuration entry.
        switch = next(e for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
                      if e.unique_id == entry.title)
        await hass.services.async_call("switch", "turn_off", {"entity_id": switch.entity_id}, blocking=True)
        await hass.async_block_till_done()
        assert hass.states.get(switch.entity_id).state == "off"
        if name == "legacy":
            assert any(e.source == "system" and e.data == {"entry_type": "panel"} for e in entries())
        else:
            assert len(entries()) == 4
        return snapshot(hass)
    if name == "rollback":
        assert len(entries()) == 5 and snapshot(hass) == baseline
        assert any(e.source == "system" and e.data == {"entry_type": "panel"} for e in entries())
        return
    if name == "upgrade":
        assert snapshot(hass) == baseline and len(entries()) == 4
        assert not any(e.source == "system" for e in entries())
    elif name == "disable":
        assert snapshot(hass) == baseline and len(entries()) == 4
        for index, entry in enumerate(entries()):
            assert await manager.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
            await hass.async_block_till_done()
            assert len(entries()) == 4 + int(index == 3)
        panel_entry()
    elif name == "enable":
        anchor = panel_entry()
        assert len(entries()) == 5
        for key in baseline:
            assert await manager.async_set_disabled_by(key, None)
            await hass.async_block_till_done()
            assert manager.async_get_entry(anchor.entry_id) is None
        assert snapshot(hass) == baseline and len(entries()) == 4
    elif name == "parallel":
        assert snapshot(hass) == baseline and len(entries()) == 4
        for disabled in (ConfigEntryDisabler.USER, None):
            assert all(await asyncio.gather(*(
                manager.async_set_disabled_by(key, disabled) for key in baseline
            )))
            await hass.async_block_till_done()
            if disabled:
                assert len(entries()) == 5
                panel_entry()
            else:
                assert snapshot(hass) == baseline and len(entries()) == 4
    elif name == "remove":
        assert snapshot(hass) == baseline and len(entries()) == 4
        for key in list(baseline):
            assert not (await manager.async_remove(key))["require_restart"]
            baseline.pop(key)
            if not baseline:
                panel_entry()  # Already restored before the delete response.
            await hass.async_block_till_done()
            assert snapshot(hass) == baseline
            assert len(entries()) == max(1, len(baseline))
    elif name == "uninstall":
        assert entries() == [panel_entry()]
        assert not (await manager.async_remove(panel_entry().entry_id))["require_restart"]
        await hass.async_block_till_done()
        assert not entries() and DOMAIN not in manager.async_domains()
        return
    sidebar()


async def run(folder, name, baseline):
    hass = HomeAssistant(str(folder))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    # Keep HA's real startup path but omit unrelated discovery/cloud components.
    bootstrap.DEFAULT_INTEGRATIONS = {"frontend", "light", "switch", "zone", "network"}
    config = {"homeassistant": {"time_zone": "UTC", "unit_system": "metric",
                               "latitude": 0.0, "longitude": 0.0, "elevation": 0},
              "http": {"server_host": ["127.0.0.1"]}}
    if name in ("yaml", "yaml_restart"):
        config[DOMAIN] = [{"name": "YAML profile", "lights": []}]
    try:
        assert await bootstrap.async_from_config_dict(config, hass) is hass
        await hass.async_start()
        await hass.async_block_till_done()
        return await phase(hass, name, baseline)
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    assert __version__ == sys.argv[1]
    if len(sys.argv) == 2:
        for scenario in PHASES:
            with TemporaryDirectory() as temp:
                link = Path(temp) / "custom_components"
                for step in scenario:
                    root = Path.cwd() / "previous-release" if step in LEGACY else Path.cwd()
                    link.symlink_to(root / "custom_components")
                    print(f"Core {__version__} / {step}", flush=True)
                    subprocess.run([sys.executable, "-u", __file__, __version__, temp, step],
                                   check=True, timeout=55)
                    link.unlink()
    else:
        logging.basicConfig(level=logging.WARNING)
        directory, step = Path(sys.argv[2]), sys.argv[3]
        checks = CheckLogs(step in LEGACY)
        logging.getLogger().addHandler(checks)
        path = directory / "profiles.json"
        result = asyncio.run(run(directory, step, json.loads(path.read_text()) if path.exists() else {}))
        assert not checks.failures, checks.failures
        if result is not None:
            path.write_text(json.dumps(result))
        print(f"Passed {step}")
