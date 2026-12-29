"""Panel-only activation and profile lifecycle without Home Assistant I/O."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import re
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import test_calibration_flow as flow_fixtures
import test_audit_config as audit_fixtures


def panel_entry(unique_id="circadian_pro:panel"):
    return SimpleNamespace(
        entry_id="panel", unique_id=unique_id, title="Circadian Pro",
        data={"entry_type": "panel"}, options={}, source="system", disabled_by=None,
        domain="circadian_pro", state="loaded", subentries={}, discovery_keys={}, version=1, minor_version=1,
        pref_disable_new_entities=False, pref_disable_polling=False, setup_lock=asyncio.Lock(),
    )


def profile_entry(name="Bedroom"):
    return SimpleNamespace(
        entry_id=f"profile-{name}", unique_id=name, title=name,
        data={"name": name}, options={"lights": ["light.bedroom"]}, source="user",
        domain="circadian_pro", state="loaded", disabled_by=None,
    )


class PanelBootstrapFlowTests(unittest.TestCase):
    def setUp(self):
        fixture = flow_fixtures.ConfigCreationTests()
        fixture.setUp()
        self.namespace = fixture.namespace
        self.Flow = fixture.Flow
        self.immediate = flow_fixtures.immediate

    def test_first_activation_creates_only_panel_without_a_name_form(self):
        flow = self.Flow()
        result = self.immediate(flow.async_step_user())
        self.assertEqual(result, {
            "type": "create_entry", "title": "Circadian Pro",
            "data": {"entry_type": "panel"},
        })
        self.assertEqual(flow.unique_id, "circadian_pro:panel")
        self.assertNotIn("lights", result["data"])

    def test_only_panel_opens_name_form_for_actual_first_profile(self):
        flow = self.Flow([panel_entry()])
        result = self.immediate(flow.async_step_user())
        self.assertEqual(result["step_id"], "user")
        created = self.immediate(flow.async_step_user({"name": "Desk"}))
        self.assertEqual(created["data"], {"name": "Desk"})

    def test_system_bootstrap_detects_marked_panel_even_with_different_id(self):
        entry = panel_entry("old-id")
        flow = self.Flow([entry, profile_entry()])
        self.assertEqual(self.immediate(flow.async_step_system()), {
            "type": "abort", "reason": "panel_already_configured",
        })
        self.assertEqual(flow.created_entries, [])

    def test_panel_identity_preserves_legacy_profiles_named_like_internal_id(self):
        entries = [profile_entry("circadian_pro:panel"), profile_entry("circadian_pro:panel:panel")]
        before = deepcopy(entries)
        flow = self.Flow(entries)
        result = self.immediate(flow.async_step_system())
        self.assertEqual(flow.unique_id, "circadian_pro:panel:panel:panel")
        self.assertEqual(result["data"], {"entry_type": "panel"})
        self.assertEqual(entries, before)

    def test_concurrent_creation_is_rejected_by_shared_unique_id_guard(self):
        flow = self.Flow(in_progress=["circadian_pro:panel"])
        with self.assertRaises(self.namespace["AbortFlow"]) as caught:
            self.immediate(flow.async_step_panel())
        self.assertEqual(caught.exception.reason, "already_in_progress")
        self.assertEqual(flow.created_entries, [])

    def test_restore_when_all_profiles_disabled_never_opens_a_profile_form(self):
        profile = profile_entry()
        profile.disabled_by = "user"
        request = {"entry_type": "panel"}
        flow = self.Flow([profile])
        self.assertEqual(self.immediate(flow.async_step_user(request))["data"], request)
        for existing in (profile_entry("New"), panel_entry()):
            flow = self.Flow([profile, existing])
            self.assertEqual(self.immediate(flow.async_step_user(request))["type"], "abort")
            self.assertEqual(flow.created_entries, [])

    def test_duplicate_menu_hides_panel_and_rejects_forged_targets(self):
        panel = panel_entry()
        profile = profile_entry()
        flow = self.Flow([panel, profile])
        form = self.immediate(flow.async_step_user())
        choices = next(iter(form["data_schema"].schema.values()))
        self.assertEqual({option["value"] for option in choices.options}, {"new", profile.entry_id})
        self.assertEqual(choices.translation_key, "profile_action")
        self.assertEqual(choices.options[-1]["label"], profile.title)
        for target in (panel, profile_entry("foreign")):
            flow.hass.config_entries.async_get_entry = lambda _entry_id, target=target: target
            result = self.immediate(flow.async_step_menu({"action": target.entry_id}))
            self.assertEqual(result["errors"], {"base": "profile_missing"})
            self.assertIsNone(flow.source_options)

    def test_panel_options_direct_to_panel_before_any_profile_validation(self):
        handler = self.namespace["OptionsFlowHandler"]

        class Flow(handler):
            config_entry = panel_entry()

            def async_abort(self, **kwargs):
                return {"type": "abort", **kwargs}

        self.namespace["validate_entry"] = lambda _: self.fail("Panel is not a profile")
        self.assertEqual(self.immediate(Flow().async_step_init()), {
            "type": "abort", "reason": "panel_configuration",
        })

    def test_yaml_name_collision_cannot_overwrite_panel_entry(self):
        flow_fixtures.load_nodes(self.namespace, "config_flow.py", {"async_step_import"}, class_name="ConfigFlow")
        self.Flow.async_step_import = self.namespace["async_step_import"]
        panel = panel_entry()
        flow = self.Flow([panel])
        flow.hass.data = {}
        flow.hass.config_entries.async_update_entry = lambda *args, **kwargs: self.fail("Panel must not be overwritten")
        result = self.immediate(flow.async_step_import({"name": panel.unique_id, "lights": ["light.bedroom"]}))
        self.assertEqual(result, {"type": "abort", "reason": "panel_name_reserved"})
        self.assertEqual(panel.data, {"entry_type": "panel"})

    def test_activation_and_options_messages_link_directly_to_panel(self):
        for filename in ("strings.json", "translations/en.json", "translations/es.json"):
            data = json.loads((flow_fixtures.COMPONENT / filename).read_text(encoding="utf-8"))
            self.assertIn("/circadian-pro-calibration", data["config"]["create_entry"]["default"])
            self.assertIn("/circadian-pro-calibration", data["options"]["abort"]["panel_configuration"])


class PanelBootstrapLifecycleTests(unittest.TestCase):
    def setUp(self):
        fixture = audit_fixtures.ConfigAuditTests()
        fixture.setUp()
        self.namespace, self.modules = fixture.lifecycle()
        self.tracked = []
        self.namespace.update({"CONF_SOURCE": "source", "async_track_panel": self.tracked.append})
        flow_fixtures.load_nodes(self.namespace, "__init__.py", {"async_setup"})
        self.frontend_calls = []

        async def frontend(hass):
            self.frontend_calls.append(hass)

        frontend_module = ModuleType("audit_config_package.frontend")
        frontend_module.async_setup_frontend = frontend
        self.modules["audit_config_package.frontend"] = frontend_module
        self.immediate = flow_fixtures.immediate

    def test_legacy_setup_registers_tracker_without_scheduling_a_system_entry(self):
        profile = profile_entry()
        before = deepcopy(profile)
        tasks = []
        calls = []

        async def init(domain, **kwargs):
            calls.append((domain, kwargs))

        hass = SimpleNamespace(
            async_create_task=tasks.append,
            config_entries=SimpleNamespace(async_entries=lambda _: [profile], flow=SimpleNamespace(async_init=init)),
        )
        with patch.dict(sys.modules, self.modules):
            self.assertTrue(self.immediate(self.namespace["async_setup"](hass, {})))
        self.assertEqual(self.frontend_calls, [hass])
        self.assertEqual(calls, [])  # No nested await of entry setup.
        self.assertEqual(tasks, [])
        self.assertEqual(self.tracked, [hass])
        self.assertEqual(profile, before)

    def test_restart_with_only_panel_registers_sidebar_without_creating_another_entry(self):
        hass = SimpleNamespace(
            async_create_task=lambda _: self.fail("Existing panel must not be recreated"),
            config_entries=SimpleNamespace(async_entries=lambda _: [panel_entry()]),
        )
        with patch.dict(sys.modules, self.modules):
            self.assertTrue(self.immediate(self.namespace["async_setup"](hass, {})))
        self.assertEqual(self.frontend_calls, [hass])

    def test_anchor_setup_and_unload_do_not_touch_profile_runtime_or_configuration(self):
        panel = panel_entry()
        del panel.setup_lock
        before = deepcopy(panel)
        # No attributes at all: any runtime/configuration access is a failure.
        hass = SimpleNamespace()
        self.assertTrue(self.immediate(self.namespace["async_setup_entry"](hass, panel)))
        self.assertTrue(self.immediate(self.namespace["async_unload_entry"](hass, panel)))
        self.assertEqual(panel, before)

    def test_last_profile_unload_releases_manager_even_while_panel_is_configured(self):
        calls = []

        async def unload(*args):
            return True

        manager = SimpleNamespace(
            rebuild_lights=lambda: calls.append("rebuild"), disable=lambda: calls.append("disable"),
        )
        hass = SimpleNamespace(
            data={"circadian_pro": {"profile-Bedroom": {"switch": object()}, "manager": manager}},
            config_entries=SimpleNamespace(async_entries=lambda _: [panel_entry(), profile_entry()], async_unload_platforms=unload),
        )
        with patch.dict(sys.modules, self.modules):
            self.assertTrue(self.immediate(self.namespace["async_unload_entry"](hass, profile_entry())))
        self.assertEqual(calls, ["rebuild", "disable"])
        self.assertNotIn("circadian_pro", hass.data)


class PanelLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entries = []
        self.tasks = []
        self.removed = []
        self.flows = []
        self.signals = []
        self.registries = {}
        self.issues = {}
        self.hass = SimpleNamespace(
            config=SimpleNamespace(safe_mode=False, recovery_mode=False),
            data={}, is_stopping=False,
            config_entries=SimpleNamespace(
                async_entries=self.list_entries, async_remove=self.remove,
                flow=SimpleNamespace(async_init=self.create),
            ),
            async_create_task=self.defer,
        )
        def registry(name):
            return SimpleNamespace(
                async_get=lambda hass: name,
                async_entries_for_config_entry=lambda reg, key: self.registries.get((reg, key), []),
                async_child_entries_for_config_entry=lambda reg, key: self.registries.get(("children", key), []),
            )
        ns = self.ns = flow_fixtures.production_namespace()
        ns.update({
            "asyncio": asyncio, "re": re, "callback": lambda f: f,
            "owns_sidebar_panel": lambda hass: True,
            "_TRACKER": "tracker", "SOURCE_USER": "user", "SOURCE_SYSTEM": "system",
            "SOURCE_IGNORE": "ignore", "SOURCE_IMPORT": "import",
            "er": registry("entities"), "dr": registry("devices"),
            "ir": SimpleNamespace(async_get=lambda hass: SimpleNamespace(issues=self.issues)),
            "ConfigEntryState": SimpleNamespace(LOADED="loaded"),
            "ConfigEntryChange": SimpleNamespace(REMOVED="removed"),
            "SIGNAL_CONFIG_ENTRY_CHANGED": "changed",
            "async_at_started": lambda hass, f: f(hass),
            "async_dispatcher_connect": lambda hass, event, f: self.signals.append(f),
        })
        flow_fixtures.load_nodes(ns, "panel_lifecycle.py", {
            "_pristine_panel", "_PanelLifecycle", "async_track_panel", "async_profile_removed",
            "async_defer_yaml_removal",
        })
        flow_fixtures.load_nodes(ns, "__init__.py", {"async_remove_entry"})

    def list_entries(self, domain, include_ignore=True, include_disabled=True):
        return [e for e in self.entries if e.domain == domain
                and (include_ignore or e.source != "ignore")
                and (include_disabled or e.disabled_by is None)]

    def defer(self, coro, name, *, eager_start):
        self.assertFalse(eager_start)
        self.tasks.append(coro)

    async def drain(self):
        while self.tasks:
            await self.tasks.pop(0)

    async def start(self, *entries):
        self.entries.extend(entries)
        self.hass.data["circadian_pro"] = {
            entry.entry_id: {"platform_setup_complete": True}
            for entry in entries if entry.data.get("entry_type") != "panel"
        }
        self.ns["async_track_panel"](self.hass)
        await self.drain()

    async def remove(self, key):
        entry = next(e for e in self.entries if e.entry_id == key)
        self.entries.remove(entry)
        self.removed.append(key)
        await self.ns["async_remove_entry"](self.hass, entry)
        self.signals[0](self.ns["ConfigEntryChange"].REMOVED, entry)

    async def create(self, domain, **kwargs):
        self.flows.append((domain, kwargs))
        panel = panel_entry()
        panel.source = kwargs["context"]["source"]
        self.entries.append(panel)
        self.signals[0]("updated", panel)

    async def test_only_empty_helper_is_removed_with_four_loaded_profiles(self):
        profiles = [profile_entry(name) for name in ("Kitchen", "Desk", "Circadian Pro", "Bedroom")]
        before = deepcopy(profiles)
        await self.start(panel_entry(), *profiles)
        self.ns["async_track_panel"](self.hass)
        self.assertEqual(len(self.signals), 1)
        self.assertEqual(self.removed, ["panel"])
        self.assertEqual(self.entries, before)
        self.assertEqual(self.flows, [])

    async def test_preserve_customized_ambiguous_disabled_and_busy_entries(self):
        profile = profile_entry()
        await self.start(profile)
        for field, value in (
            ("title", "Personal panel"), ("source", "import"), ("source", "ignore"),
            ("unique_id", "something-else"), ("data", {"entry_type": "panel", "name": "Custom"}),
            ("options", {"custom": 1}), ("state", "setup_error"), ("disabled_by", "user"),
            ("pref_disable_polling", True), ("pref_disable_new_entities", True),
            ("version", 2), ("minor_version", 2),
            ("subentries", {"a": {}}), ("discovery_keys", {"a": []}),
        ):
            with self.subTest(field=field):
                panel = panel_entry()
                setattr(panel, field, value)
                self.entries[:] = [profile, panel]
                await self.hass.data["tracker"].retire()
                self.assertEqual(self.removed, [])
        panel = panel_entry()
        self.entries[:] = [profile, panel, panel_entry("circadian_pro:panel:panel")]
        await self.hass.data["tracker"].retire()
        self.entries.pop()
        async with panel.setup_lock:
            await self.hass.data["tracker"].retire()
        for registry in ("entities", "devices", "children"):
            self.registries = {(registry, panel.entry_id): ["linked"]}
            await self.hass.data["tracker"].retire()
        self.registries.clear()
        self.issues["repair"] = SimpleNamespace(config_entry_id=panel.entry_id)
        await self.hass.data["tracker"].retire()
        self.issues.clear()
        self.hass.data["circadian_pro"].clear()
        await self.hass.data["tracker"].retire()
        self.assertEqual(self.removed, [])

    async def test_does_not_remove_placeholder_when_a_dashboard_owns_the_panel_path(self):
        self.ns["owns_sidebar_panel"] = lambda hass: False
        await self.start(panel_entry(), profile_entry())
        self.assertEqual(self.removed, [])

    async def test_failed_or_reloading_profile_cannot_retire_anchor_until_success(self):
        profile = profile_entry()
        profile.state = "setup_error"
        await self.start(profile, panel_entry())
        for state in ("setup_retry", "not_loaded", "setup_in_progress", "loaded", "loaded"):
            profile.state = state
            self.signals[0]("updated", profile)
        self.assertEqual(len(self.tasks), 1)
        self.assertFalse(self.removed)
        await self.drain()
        self.assertEqual(self.removed, ["panel"])
        profile.state = "not_loaded"
        self.signals[0]("updated", profile)
        await self.drain()
        self.assertFalse(self.flows)

    async def test_disable_then_enable_last_profile_and_deliberate_uninstall(self):
        left, right = profile_entry("Left"), profile_entry("Right")
        await self.start(left, right)
        for profile in (left, right):
            profile.disabled_by = "user"
            self.signals[0]("updated", profile)
            self.signals[0]("updated", profile)
            await self.drain()
            self.assertEqual(len(self.flows), int(profile is right))
        self.assertEqual(self.flows[0], ("circadian_pro", {
            "context": {"source": "user"}, "data": {"entry_type": "panel"},
        }))
        right.disabled_by = None
        self.signals[0]("updated", right)
        await self.drain()
        self.assertEqual(self.entries, [left, right])
        await self.remove(right.entry_id)
        self.assertEqual(self.entries[-1].data, {"entry_type": "panel"})
        await self.remove("panel")
        await self.remove(left.entry_id)
        await self.drain()
        self.assertEqual(self.entries, [])
        self.assertEqual(len(self.flows), 2)

    async def test_recheck_rapid_disable_and_competing_profile_deletions(self):
        entry = profile_entry()
        await self.start(entry)
        entry.disabled_by = "user"
        self.signals[0]("updated", entry)
        entry.disabled_by = None
        self.signals[0]("updated", entry)
        await self.drain()
        self.assertEqual(self.flows, [])
        self.entries.clear()
        await asyncio.gather(*(self.ns["async_profile_removed"](self.hass) for _ in range(3)))
        await self.drain()
        self.assertEqual(len(self.flows), 1)

    async def test_no_writes_in_recovery_safe_mode_or_shutdown(self):
        for field in ("recovery_mode", "safe_mode"):
            setattr(self.hass.config, field, True)
            await self.start()
            self.assertEqual(self.signals, [])
            setattr(self.hass.config, field, False)
        self.hass.is_stopping = True
        await self.start(profile_entry(), panel_entry())
        self.entries.clear()
        await self.ns["async_profile_removed"](self.hass)
        self.assertFalse(self.removed or self.flows)

    async def test_deferred_yaml_removal_rechecks_identity_and_declared_names(self):
        entry = profile_entry()
        entry.source = "import"
        await self.start(entry)
        pending = []
        self.ns["async_at_started"] = lambda hass, f: pending.append(f)
        self.hass.config_entries.async_get_entry = lambda key: self.entries[0]
        for scenario in ("redeclared", "replaced", "disabled", "removed"):
            self.ns["async_defer_yaml_removal"](self.hass, entry)
            self.assertFalse(self.removed)
            self.entries[:] = [deepcopy(entry) if scenario == "replaced" else entry]
            self.hass.data["circadian_pro"]["__yaml__"] = (
                {entry.unique_id} if scenario == "redeclared" else set()
            )
            entry.disabled_by = "user" if scenario == "disabled" else None
            await pending.pop()(self.hass)
            await self.drain()
            self.assertEqual(self.removed, [entry.entry_id] if scenario == "removed" else [])

    async def test_failed_restore_is_logged_and_shutdown_cancellation_propagates(self):
        await self.start()
        async def fail(*args, **kwargs):
            raise failure
        self.hass.config_entries.flow.async_init = fail
        failure = RuntimeError("storage failed")
        with self.assertLogs(self.ns["_LOGGER"], level="ERROR") as captured:
            await self.ns["async_profile_removed"](self.hass)
        self.assertIn("storage failed", captured.output[0])
        failure = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.ns["async_profile_removed"](self.hass)


if __name__ == "__main__":
    unittest.main()
