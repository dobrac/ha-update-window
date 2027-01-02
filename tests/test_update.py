import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock

import yaml
from update_window import updater as app

CORE = "update.home_assistant_core_update"
HACS = "update.custom"
OS = "update.home_assistant_operating_system_update"
FW = "update.bulb"
APP = "update.mosquitto_broker_update"
STAMP = "sensor.backup_last_successful_automatic_backup"
MANAGER = "sensor.backup_backup_manager_state"


def update(old="1", new="2", **extra):
    return {"state": "on", "attributes": dict(installed_version=old, latest_version=new,
            supported_features=1, in_progress=False, **extra)}


class TestWindow(unittest.TestCase):
    def setUp(self):
        self.opts = yaml.safe_load(Path("update_window/config.yaml").read_text())["options"]
        self.opts.update(delay_hours=0, preview=False, system_entities=[], community_entities=[])
        self.now = datetime.fromisoformat("2026-12-26T03:01:00+01:00")
        self.states = {CORE: update("2026.12.1", "2026.12.2"), HACS: update(),
                       FW: update(device_class="firmware"), OS: update(), APP: update(),
                       STAMP: {"state": self.now.isoformat()}, MANAGER: {"state": "idle"}}
        self.system = {CORE: "core", APP: "core_mosquitto", OS: "OS"}
        self.community = {HACS}
        self.backup = {STAMP, MANAGER}
        self.journal = {}
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(app, "DATA", Path(self.tmp)))
        self.snap = self.enterContext(patch.object(app, "snapshot", side_effect=self.snapshot))
        self.req = self.enterContext(patch.object(app, "request"))
        self.published = self.enterContext(patch.object(app, "github_published", return_value=None))

        self.boot = self.now - timedelta(days=1)
        self.config = dict(state="RUNNING", safe_mode=False, recovery_mode=False, version="2026.12.2")
        self.req.side_effect = self.api

    def api(self, path, payload=None, timeout=30):
        if path.startswith("states/"):
            return self.states.get(path.split("/", 1)[1])
        if path == "config":
            return self.config
        if path == "template":
            return ["uptime", self.boot.timestamp()]

    def restarts(self):
        return sum(c.args[0] == "services/homeassistant/restart" for c in self.req.call_args_list)

    def confirm(self, entity):
        self.assertEqual(self.journal["pending"]["entity"], entity)
        row = self.states[entity]
        row["attributes"]["installed_version"] = row["attributes"]["latest_version"]
        row["state"] = "off"
        self.tick()

    def snapshot(self):
        return self.now, self.states, self.system, self.community, self.backup

    def tick(self):
        return app.tick(self.opts, self.journal)

    def notices(self, action="persistent_notification/create"):
        return [c.args[1] for c in self.req.call_args_list if c.args[0] == "services/" + action]

    def test_manual_summary_survives_reload_and_waits_for_restart(self):
        self.opts["notification_level"] = "progress"
        panel = self.panel()
        self.opts.update(core_policy="disabled", system_entities=[APP],
                         mobile_notify=["notify.mobile_app_test"])
        self.states[HACS]["attributes"]["friendly_name"] = "Weather cards"
        self.states[APP]["attributes"]["friendly_name"] = "Message broker"
        app.tick(self.opts, self.journal, command=self.approved(panel))
        self.confirm(HACS)
        self.assertIn("1 of 2 confirmed (50%)", self.notices()[-1]["message"])
        self.tick()
        self.confirm(APP)
        self.assertIn("restart pending", self.notices()[-1]["title"])
        self.assertFalse(self.notices("notify/mobile_app_test"))
        self.journal = app.load_journal()
        self.now += timedelta(minutes=1)
        self.boot = self.now
        self.tick()
        self.tick()
        self.assertEqual({n["notification_id"] for n in self.notices()}, {"update_window_status"})
        final = self.notices()[-1]
        self.assertIn("Updates complete", final["title"])
        for text in ("Manual run", "2 of 2 confirmed (100%)", "Weather cards · 1 → 2",
                     "Message broker · 1 → 2", "Core restarted"):
            self.assertIn(text, final["message"])
        self.assertEqual(len(self.notices("notify/mobile_app_test")), 1)

    def test_missing_level_defaults_to_summary(self):
        del self.opts["notification_level"]
        self.opts["system_entities"] = [APP]
        self.states[STAMP]["state"] = "unknown"
        self.tick()
        self.states[STAMP]["state"] = self.now.isoformat()
        self.tick()
        self.confirm(CORE)
        self.assertEqual(self.notices(), [])
        self.tick()
        self.confirm(APP)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn("2 of 2 confirmed", self.notices()[0]["message"])

    def test_summary_mode_scheduled_and_os_hint(self):
        self.assertEqual(self.opts["notification_level"], "summary")
        self.opts["system_entities"] = ["*"]
        for entity in (CORE, APP, OS):
            self.tick()
            self.confirm(entity)
        self.assertEqual(len(self.notices()), 1)
        text = self.notices()[0]["message"]
        self.assertIn("Scheduled run", text)
        self.assertIn("3 of 3 confirmed", text)
        self.assertIn("2026.12.1 → 2026.12.2", text)
        self.assertIn("host reboot", text)
        self.assertFalse(any(c.args[0].startswith("services/notify/") for c in self.req.call_args_list))

    def test_install_alert_escalates_without_duplicate_push_and_clears(self):
        self.opts.update(notification_level="problems", mobile_notify=["notify.mobile_app_test"] * 2)
        def fail_install(path, *args, **kwargs):
            if path.endswith("/install"):
                raise TimeoutError()
        self.req.side_effect = fail_install
        with self.assertRaises(TimeoutError):
            self.tick()
        self.now += timedelta(minutes=31)
        self.tick()
        self.tick()
        self.assertEqual(len(self.notices()), 2)
        self.assertEqual(len(self.notices("notify/mobile_app_test")), 1)
        self.assertEqual({n["notification_id"] for n in self.notices()}, {"update_window_install"})
        self.confirm(CORE)
        self.assertEqual(self.notices("persistent_notification/dismiss"),
                         [{"notification_id": "update_window_install"}])
        self.assertEqual(len(self.notices()), 2)

    def test_unrelated_confirmation_preserves_marketplace_alert(self):
        self.market_offer()
        self.opts.update(system_entities=[APP])
        with patch.object(app, "marketplace", return_value=False):
            self.tick()
        self.tick()
        self.confirm(APP)
        self.assertEqual([n["notification_id"] for n in self.notices()],
                         ["update_window_marketplace", "update_window_status"])
        self.assertFalse(self.notices("persistent_notification/dismiss"))
        self.states[HACS]["marketplace_accepted"] = True
        self.tick()
        self.assertEqual(self.notices("persistent_notification/dismiss"),
                         [{"notification_id": "update_window_marketplace"}])

    def test_backup_problem_clears_only_after_success(self):
        self.opts["notification_level"] = "progress"
        self.states[STAMP]["state"] = "unknown"
        def fail_backup(path, *args, **kwargs):
            if path.endswith("/create_automatic"):
                raise TimeoutError()
        self.req.side_effect = fail_backup
        with self.assertRaises(TimeoutError):
            self.tick()
        self.assertEqual([n["notification_id"] for n in self.notices()],
                         ["update_window_backup_progress", "update_window_backup"])
        self.tick()
        self.assertEqual(len(self.notices()), 2)
        self.states[STAMP]["state"] = self.now.isoformat()
        self.tick()
        self.assertEqual([n["notification_id"] for n in self.notices("persistent_notification/dismiss")],
                         ["update_window_backup_progress", "update_window_backup"])
        self.assertEqual(self.journal["pending"]["entity"], CORE)

    def test_notification_failures_do_not_repeat_update(self):
        self.opts["mobile_notify"] = ["notify.mobile_app_test"]
        self.tick()
        self.req.side_effect = TimeoutError()
        with self.assertLogs(app.LOG, level="WARNING"):
            self.confirm(CORE)
        self.tick()
        self.assertNotIn("pending", app.load_journal())
        self.assertEqual(sum(c.args[0].endswith("/install") for c in self.req.call_args_list), 1)

    def test_mobile_actions_are_restricted_and_preview_is_quiet(self):
        for wrong in ("notify.mobile_app_test", ["notify.notify"], ["homeassistant.restart"],
                      ["notify.mobile_app_x/another"], [1]):
            with self.assertRaises(ValueError):
                app.validate(dict(self.opts, mobile_notify=wrong))
        self.opts.update(mobile_notify=["notify.mobile_app_test"], preview=True)
        app.notify(self.opts, "Test", "Preview", push=True)
        self.tick()
        self.req.assert_not_called()

    def test_preview(self):
        self.opts = yaml.safe_load(Path("update_window/config.yaml").read_text())["options"]
        self.opts["preview"] = True
        self.opts["delay_hours"] = 0
        self.assertIn("eligible", str(self.tick()))
        self.req.assert_not_called()

    def test_core_policy(self):
        for v in ("2026.12.1", "2027.1.0", "2026.12.3b0", "2026.12.0", "bad"):
            self.assertFalse(app.core_allowed("2026.12.1", v, "patch"))
        self.assertTrue(app.core_allowed("2026.12.1", "2027.1.0", "stable"))
        self.assertFalse(app.core_allowed("2026.12.1", "2026.12.2", "disabled"))

    def test_core_pinning(self):
        self.states[CORE]["attributes"]["supported_features"] = 3
        self.tick()
        self.req.assert_called_once_with("services/update/install", {"entity_id": CORE,
                                          "version": "2026.12.2"}, timeout=7200)

    def test_next_install_requires_confirmation(self):
        self.opts["system_entities"] = [APP]
        self.tick()
        self.tick()
        self.assertEqual(self.req.call_count, 1)
        self.states[CORE]["attributes"]["installed_version"] = "2026.12.2"
        self.tick()
        self.assertNotIn("pending", self.journal)
        self.tick()
        self.assertEqual(sum(c.args[0].endswith("install") for c in self.req.call_args_list), 2)
        self.assertEqual(self.journal["pending"]["entity"], APP)

    def test_selection(self):
        self.opts["core_policy"] = "disabled"
        for entity, group in [(OS, "system"), (APP, "system"), (HACS, "community"),
                              (FW, "firmware")]:
            for choice in app.GROUPS:
                opts = dict(self.opts, **{choice + "_entities": [entity]})
                ready = app.plan(self.snapshot(), opts, {})[0]
                self.assertEqual([x[1] for x in ready], [entity] if choice == group else [])

    def test_no_wildcards_or_duplicates(self):
        for bad in [["*"], ["update.*"], [CORE], ["all"], [FW, FW], ["light.lamp"]]:
            with self.assertRaises(ValueError):
                app.validate(dict(self.opts, firmware_entities=bad))

    def test_other_default_handles_build_strings_and_opaque_versions(self):
        self.opts.update(core_policy="disabled", delay_hours=48)
        self.assertEqual(self.opts["other_entities"], ["*"])
        self.states["update.automation"] = update("a12b345c", "beef1245")
        self.states["update.camera"] = update("1.2 Build 44", "1.3 Build 61")
        self.tick()
        self.req.assert_not_called()
        self.now += timedelta(hours=48)
        self.states[STAMP]["state"] = self.now.isoformat()
        for entity in ("update.automation", "update.camera"):
            self.tick()
            self.assertEqual(self.journal["pending"]["group"], "other")
            self.req.assert_called_with("services/update/install", {"entity_id": entity}, timeout=7200)
            self.confirm(entity)
        self.assertEqual(self.restarts(), 0)

    def test_other_upgrade_and_selection(self):
        self.opts.update(core_policy="disabled", firmware_entities=[])
        self.opts.pop("other_entities", None)
        self.states["update.camera"] = update()
        self.states["update.package"] = update()
        def selected():
            return [row[1] for row in app.plan(self.snapshot(), self.opts, {})[0]]
        self.assertEqual(selected(), ["update.camera", "update.package"])
        self.opts["other_entities"] = []
        self.assertEqual(selected(), [])
        self.opts["other_entities"] = ["update.package"]
        self.assertEqual(selected(), ["update.package"])
        self.opts["excluded_entities"] = ["update.package"]
        self.assertEqual(selected(), [])
        self.opts["other_entities"] = ["*"]
        self.assertEqual(selected(), ["update.camera"])

    def test_other_respects_provider_and_backup_checks(self):
        self.opts.update(core_policy="disabled", firmware_entities=[], other_entities=["*"])
        self.states["update.package"] = update(skipped_version="2")
        self.states["update.read_only"] = update()
        self.states["update.read_only"]["attributes"]["supported_features"] = 0
        self.states["update.unknown"] = update(old=None)
        self.states["update.offline"] = dict(update(), state="unavailable")
        self.tick()
        self.req.assert_not_called()
        self.states["update.camera"] = update()
        self.states[MANAGER]["state"] = "creating_backup"
        self.tick()
        self.req.assert_not_called()
        self.states[MANAGER]["state"] = "idle"
        self.tick()
        self.assertEqual(self.journal["pending"]["entity"], "update.camera")

    def test_other_manual_run_only_installs_reviewed_entities(self):
        panel = self.panel()
        self.opts.update(core_policy="disabled", system_entities=[], community_entities=[],
                         firmware_entities=[], other_entities=["*"])
        self.states["update.camera"] = update()
        self.assertFalse(panel.review(False)["targets"])
        cmd = self.approved(panel)
        self.assertEqual(cmd["targets"], [["update.camera", "other", "1", "2"]])
        app.tick(self.opts, self.journal, command=cmd)
        self.states["update.package"] = update()
        self.confirm("update.camera")
        self.tick()
        self.assertEqual(sum(c.args[0].endswith("/install") for c in self.req.call_args_list), 1)
        self.assertIn("1 of 1 confirmed", self.journal["last_run"])

    def test_other_does_not_bypass_known_groups(self):
        self.opts.update(core_policy="disabled", firmware_entities=[], other_entities=["*"])
        self.states["update.renamed"] = update()
        self.system["update.renamed"] = "abc123_update_window"
        self.states["update.unresolved"] = update()
        self.system["update.unresolved"] = ""
        for slug in ("core", "different_slug", None):
            if slug is None:
                del self.system[CORE]
            else:
                self.system[CORE] = slug
            self.assertFalse(app.plan(self.snapshot(), self.opts, {})[0])

    def test_other_rejects_mixed_wildcard_and_invalid_ids(self):
        for bad in (["*", "update.app"], ["update.*"], [CORE], ["sensor.lamp"],
                    ["update.app", "update.app"], "*"):
            with self.assertRaises(ValueError):
                app.validate(dict(self.opts, other_entities=bad))

    def test_skip_and_unavailable(self):
        for status in ("off", "unknown", "unavailable"):
            self.states[CORE]["state"] = status
            self.tick()
        self.states[CORE]["state"] = "on"
        self.states[CORE]["attributes"]["skipped_version"] = "2026.12.2"
        self.tick()
        del self.states[CORE]["attributes"]["skipped_version"]
        self.states[CORE]["attributes"]["supported_features"] = 0
        self.tick()
        self.req.assert_not_called()

    def test_busy_zero_percent(self):
        self.states[FW]["attributes"]["in_progress"] = 0
        self.tick()
        self.req.assert_not_called()

    def test_outside_window(self):
        self.now += timedelta(hours=2)
        self.tick()
        self.req.assert_not_called()

    def test_release_age_on_first_check_and_cached_after_reload(self):
        self.opts["delay_hours"] = 48
        stamp = self.now.timestamp() - 48 * 3600 + 1
        self.published.return_value = stamp
        self.tick()
        self.req.assert_not_called()
        self.assertEqual(self.published.call_args.args[:2], ("home-assistant/core", "2026.12.2"))
        app.save(self.journal)
        self.journal = app.load_journal()
        self.published.return_value = None
        self.now += timedelta(seconds=1)
        self.tick()
        self.assertEqual(self.journal["pending"]["entity"], CORE)
        self.assertEqual(self.published.call_count, 1)

    def test_old_release_does_not_wait_again_after_upgrade(self):
        self.opts["delay_hours"] = 48
        self.journal["seen"] = {CORE: dict(target=["core", "2026.12.1", "2026.12.2"],
                                          since=self.now.timestamp())}
        self.published.return_value = self.now.timestamp() - 7 * 86400
        self.tick()
        self.assertEqual(self.journal["pending"]["entity"], CORE)

    def test_provider_time_uses_offset_and_changed_target_resets(self):
        self.opts["delay_hours"] = 48
        attrs = self.states[CORE]["attributes"]
        attrs["release_date"] = "2026-12-24T05:01:00+03:00"
        panel = app.Panel(self.opts)
        self.assertEqual(panel.review(False)["targets"][0][0], CORE)
        self.published.assert_not_called()
        app.plan(self.snapshot(), self.opts, self.journal)
        attrs.update(latest_version="2026.12.3", release_date="2026-12-24T05:01:01+03:00")
        self.tick()
        self.req.assert_not_called()
        attrs["release_date"] = "2026-12-28T00:00:00Z"
        self.tick()
        self.req.assert_not_called()
        self.assertGreater(self.journal["seen"][CORE]["published"], self.now.timestamp())

    def test_new_release_replaces_observation_but_never_reuses_previous_date(self):
        self.opts["delay_hours"] = 48
        self.tick()
        self.published.return_value = self.now.timestamp() - 4 * 86400
        self.assertTrue(app.plan(self.snapshot(), self.opts, self.journal)[0])
        self.states[CORE]["attributes"]["latest_version"] = "2026.12.3"
        self.published.return_value = self.now.timestamp() - 3600
        self.tick()
        self.req.assert_not_called()
        self.assertEqual(self.published.call_args.args[1], "2026.12.3")

    def test_release_skip_zero_and_outside_window(self):
        self.opts["delay_hours"] = 48
        self.assertTrue(app.Panel(self.opts).review(True)["targets"])
        self.published.assert_not_called()
        self.now += timedelta(hours=5)
        self.published.return_value = self.now.timestamp() - 4 * 86400
        self.tick()
        self.req.assert_not_called()
        self.opts["delay_hours"] = 0
        self.published.reset_mock()
        self.tick()
        self.published.assert_not_called()

    def test_unknown_release_modes_and_manual_override(self):
        self.opts.update(delay_hours=48, unknown_release="hold")
        panel = app.Panel(self.opts)
        review = panel.review(False)
        self.assertIsNone(review["timing"][0]["due"])
        self.assertFalse(review["targets"])
        self.assertTrue(panel.review(True)["targets"])
        self.opts["unknown_release"] = "immediate"
        self.assertTrue(panel.review(False)["targets"])
        self.opts["unknown_release"] = "observe"
        self.assertFalse(panel.review(False)["targets"])
        self.published.return_value = self.now.timestamp() - 47 * 3600
        for policy in ("immediate", "hold", "observe"):
            self.opts["unknown_release"] = policy
            review = panel.review(False)
            self.assertFalse(review["targets"])
            self.assertEqual(review["timing"][0]["due"], self.now.timestamp() + 3600)

    def test_release_lookup_only_for_selected_offers(self):
        self.opts.update(delay_hours=48, excluded_entities=[CORE], community_entities=["*"])
        self.states[HACS]["attributes"]["release_url"] = "https://github.com/org/project/releases/tag/v2"
        self.published.return_value = app.publication_time("2026-12-19T21:13:25Z")
        self.tick()
        self.published.assert_called_once()
        self.assertEqual(self.published.call_args.args[:2], ("org/project", "v2"))
        self.assertEqual(self.journal["pending"]["entity"], HACS)

    def test_delay_tracks_version(self):
        self.opts["delay_hours"] = 48
        self.tick()
        self.now += timedelta(days=2)
        self.states[CORE]["attributes"]["latest_version"] = "2026.12.3"
        self.tick()
        self.req.assert_not_called()
        self.now += timedelta(days=2)
        self.states[STAMP]["state"] = self.now.isoformat()
        self.tick()
        self.assertEqual(self.journal["pending"]["new"], "2026.12.3")

    def test_backup_before_install(self):
        self.states[STAMP]["state"] = (self.now - timedelta(days=2)).isoformat()
        self.tick()
        self.tick()
        self.assertEqual([c.args[0] for c in self.req.call_args_list],
                         ["services/backup/create_automatic"])
        self.states[STAMP]["state"] = self.now.isoformat()
        self.tick()
        self.assertEqual(self.req.call_args.args[0], "services/update/install")

    def test_backup_not_ready(self):
        for stamp in ("unavailable", "bad", (self.now + timedelta(hours=1)).isoformat()):
            self.states[STAMP]["state"] = stamp
            self.tick()
        self.states[STAMP]["state"] = self.now.isoformat()
        self.states[MANAGER]["state"] = "create_backup"
        self.tick()
        self.states[MANAGER]["state"] = "idle"
        self.backup.clear()
        self.tick()
        self.req.assert_not_called()

    def test_changed_during_preflight(self):
        second = dict(self.states, **{CORE: update("2026.12.1", "2026.12.3")})
        self.snap.side_effect = [self.snapshot(), (self.now, second, self.system,
                                                    self.community, self.backup)]
        self.tick()
        self.req.assert_not_called()

    def test_uncertain_install_persists(self):
        self.req.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            self.tick()
        self.journal = json.loads((Path(self.tmp) / "journal.json").read_text())
        self.req.reset_mock(side_effect=True)
        self.now += timedelta(days=1)
        self.tick()
        self.tick()
        self.assertIn("pending", self.journal)
        self.assertEqual(self.req.call_count, 1)
        self.assertTrue(self.req.call_args.args[0].endswith("/create"))
        self.opts["acknowledge"] = 1
        self.tick()
        self.assertNotIn("pending", self.journal)

    def test_scheduled_batch_restarts_once_after_every_confirmation(self):
        self.opts.update(community_entities=["*"], core_policy="disabled", system_entities=[APP])
        other = "update.z_custom"
        self.community.add(other)
        self.states[other] = update()
        for entity in (HACS, APP, other):
            self.tick()
            self.assertEqual(self.restarts(), 0)
            self.confirm(entity)
            self.journal = app.load_journal()
        self.assertEqual(self.restarts(), 1)
        self.tick()
        self.assertTrue(app.waiting_for_core(self.journal))
        self.now += timedelta(minutes=1)
        self.boot = self.now
        self.tick()
        self.assertEqual(self.restarts(), 1)
        self.assertNotIn("restart", app.load_journal())

    def test_manual_batch_waits_for_restart_before_completion(self):
        panel = self.panel()
        self.opts.update(core_policy="disabled", system_entities=[])
        other = "update.z_custom"
        self.community.add(other)
        self.states[other] = update()
        app.tick(self.opts, self.journal, command=self.approved(panel))
        self.confirm(HACS)
        self.assertEqual(self.restarts(), 0)
        self.assertTrue(panel.status()["restart_due"])
        self.journal = app.load_journal()
        self.tick()
        self.confirm(other)
        self.assertTrue(panel.status()["restarting"])
        self.assertTrue(panel.status()["busy"])
        self.assertIsNone(panel.status()["last"])
        self.journal = app.load_journal()
        self.now += timedelta(minutes=1)
        self.boot = self.now
        self.tick()
        self.assertIn("2 of 2 confirmed", panel.status()["last"])
        self.assertFalse(panel.status()["restarting"])
        self.assertFalse(panel.status()["busy"])
        self.assertEqual(self.restarts(), 1)

    def test_core_upgrade_loads_all_integrations(self):
        self.opts.update(community_entities=["*"])
        other = "update.z_custom"
        self.community.add(other)
        self.states[other] = update()
        for entity in (HACS, other):
            self.tick()
            self.confirm(entity)
        self.tick()
        self.config["version"] = "2026.12.1"
        self.confirm(CORE)
        self.assertIn("pending", self.journal)
        self.config["version"] = "2026.12.2"
        self.tick()
        self.assertNotIn("pending", self.journal)
        self.assertNotIn("restart", self.journal)
        self.assertEqual(self.restarts(), 0)

    def test_disable_restart(self):
        self.opts.update(community_entities=["*"], core_policy="disabled", restart_after_community=False)
        self.tick()
        self.confirm(HACS)
        self.tick()
        self.assertEqual(self.restarts(), 0)
        self.assertNotIn("restart", self.journal)

    def test_live_defaults(self):
        opts = yaml.safe_load(Path("update_window/config.yaml").read_text())["options"]
        self.assertFalse(opts["preview"])
        self.assertTrue(opts["restart_after_community"])
        self.assertEqual(opts["core_policy"], "stable")
        self.assertEqual((opts["start_hour"], opts["window_hours"], opts["delay_hours"],
                          opts["backup_age_hours"]), (3, 2, 48, 24))
        self.system["update.supervisor"] = "supervisor"
        self.system["update.renamed"] = "abc123_update_window"
        self.states["update.supervisor"] = update()
        self.states["update.renamed"] = update()
        self.states[CORE] = update("2026.12.1", "2027.1.0")
        self.assertFalse(app.plan(self.snapshot(), opts, self.journal)[0])
        self.now += timedelta(hours=48)
        ready = app.plan(self.snapshot(), opts, self.journal)[0]
        self.assertEqual({x[1] for x in ready}, {CORE, APP, OS, HACS, "update.supervisor"})

    def test_exclusions_win(self):
        self.opts.update(excluded_entities=[CORE, FW, APP, HACS], firmware_entities=[FW],
                         system_entities=["*"], community_entities=["*"])
        self.assertEqual([x[1] for x in app.plan(self.snapshot(), self.opts, {})[0]], [OS])

    def test_community_requires_stable_tag(self):
        self.opts.update(core_policy="disabled", community_entities=["*"])
        for tag in ("v2.0.0-rc.1", "2.0b1", "main", "abcde123", "v2.0.0", "2026.12.4"):
            self.states[HACS] = update(new=tag)
            self.assertEqual(bool(app.plan(self.snapshot(), self.opts, {})[0]),
                             tag in ("v2.0.0", "2026.12.4"))

    def test_window(self):
        for hour in range(24):
            self.assertEqual(app.in_window(self.now.replace(hour=hour, minute=59), self.opts),
                             hour in (3, 4))
            self.assertEqual(app.in_window(self.now.replace(hour=hour), dict(self.opts, start_hour=23)),
                             hour in (23, 0))

    def test_no_retry_after_ack_same_day(self):
        self.tick()
        self.opts["acknowledge"] = 1
        self.tick()
        self.tick()
        self.assertNotIn("pending", self.journal)

    def confirm_after_cutoff(self):
        self.opts.update(core_policy="disabled", community_entities=["*"])
        self.tick()
        self.now += timedelta(hours=2)
        self.states[HACS]["attributes"]["installed_version"] = "2"
        self.tick()
        self.assertNotIn("services/homeassistant/restart", [c.args[0] for c in self.req.call_args_list])

    def test_no_restart_after_cutoff(self):
        self.confirm_after_cutoff()
        self.assertFalse(app.waiting_for_core(self.journal))

    def test_deferred_restart_waits_for_next_window_and_idle_backup(self):
        self.confirm_after_cutoff()
        self.journal = app.load_journal()
        self.now = self.now.replace(hour=3) + timedelta(days=1)
        self.states[MANAGER]["state"] = "creating_backup"
        self.tick()
        self.assertEqual(self.restarts(), 0)
        self.states[MANAGER]["state"] = "idle"
        self.tick()
        self.assertEqual(self.restarts(), 1)

    def test_earlier_external_restart_avoids_second_restart(self):
        self.opts.update(core_policy="disabled", community_entities=["*"])
        self.tick()
        self.now += timedelta(minutes=2)
        self.boot = self.now
        self.confirm(HACS)
        self.assertEqual(self.restarts(), 0)
        self.assertNotIn("restart", self.journal)

    def test_renamed_core_policy(self):
        self.system[APP] = "core"
        self.states[APP] = update("2026.11.1", "2026.12.2")
        self.opts.update(core_policy="disabled", system_entities=["*"], excluded_entities=[OS])
        self.tick()
        self.req.assert_not_called()


    def test_preflight_crosses_cutoff(self):
        snap = self.snapshot()
        self.snap.side_effect = [snap, (self.now.replace(hour=5), *snap[1:])]
        self.tick()
        self.req.assert_not_called()

    def test_lost_restart_response_auto_resumes_only_after_healthy_boot(self):
        self.opts.update(core_policy="disabled", community_entities=["*"])
        self.tick()

        def disconnect(path, payload=None, timeout=30):
            if path.endswith("/restart"):
                self.assertTrue(app.waiting_for_core(app.load_journal()))
                raise TimeoutError()
            return self.api(path, payload, timeout)

        self.req.side_effect = disconnect
        self.confirm(HACS)
        self.journal = app.load_journal()
        self.opts["system_entities"] = ["*"]
        self.now += timedelta(minutes=11)
        self.tick()
        self.assertTrue(app.Panel(self.opts).status()["restart_delayed"])
        self.boot = self.now
        for unhealthy in (dict(state="STARTING"), dict(safe_mode=True), dict(recovery_mode=True)):
            with patch.dict(self.config, unhealthy):
                self.tick()
                self.assertTrue(app.waiting_for_core(self.journal))
                self.assertNotIn("pending", self.journal)
        self.tick()
        self.assertNotIn("restart", self.journal)
        self.tick()
        self.assertEqual(self.journal["pending"]["entity"], APP)
        self.assertEqual(self.restarts(), 1)

    def test_legacy_restart_resumes_manual_queue_without_replay(self):
        panel = self.panel()
        self.opts.update(core_policy="disabled", system_entities=[APP])
        app.tick(self.opts, self.journal, command=self.approved(panel))
        self.journal["pending"]["restart_uncertain"] = True
        app.save(self.journal)
        self.journal = app.load_journal()
        self.now += timedelta(minutes=2)
        self.boot = self.now
        self.confirm(HACS)
        self.assertFalse(panel.status()["restarting"])
        self.tick()
        self.confirm(APP)
        self.assertEqual(self.restarts(), 0)
        self.assertIn("2 of 2 confirmed", panel.status()["last"])

    def test_restart_evidence_without_uptime(self):
        stamp = self.now.timestamp()
        for evidence, expected in ((["states", stamp, 200, 6], False),
                                   (["states", stamp + 1, 2, 1], None),
                                   (["states", stamp + 1, 200, 6], True),
                                   (["uptime", None], None)):
            self.req.side_effect = [self.config, evidence]
            self.assertIs(app.core_restarted(stamp), expected)

    def test_queue_drains_os_last(self):
        self.opts.update(system_entities=["*"], community_entities=["*"])
        for entity in [HACS, CORE, APP, OS]:
            self.tick()
            self.assertEqual(self.journal["pending"]["entity"], entity)
            attrs = self.states[entity]["attributes"]
            attrs["installed_version"] = attrs["latest_version"]
            self.states[entity]["state"] = "off"
            self.tick()
        self.tick()
        self.assertNotIn("pending", self.journal)
        self.assertEqual(sum(call.args[0].endswith("/install") for call in self.req.call_args_list), 4)


    def panel(self):
        self.now = self.now.replace(hour=14)
        self.opts.update(delay_hours=48, system_entities=["*"], community_entities=["*"])
        return app.Panel(self.opts)

    def approved(self, panel):
        offer = panel.review(True)["offer"]
        body = {"action": "run", "token": panel.csrf, "offer": offer}
        self.assertTrue(panel.submit(body))
        self.assertFalse(panel.submit(body))
        return panel.commands.get_nowait()

    def test_live_progress_while_install_call_is_blocking(self):
        panel = self.panel()
        cmd = self.approved(panel)
        def install(path, payload=None, timeout=30):
            if path.endswith("/install"):
                self.states[HACS]["attributes"].update(in_progress=True, update_percentage=37.5)
                state = panel.status(live=True)
                self.assertEqual(state["percent"], 0)
                self.assertTrue(state["installing"])
                self.assertEqual(state["install_percent"], 37.5)
            return self.api(path, payload, timeout)
        self.req.side_effect = install
        app.tick(self.opts, self.journal, command=cmd)
        self.req.assert_called_with("states/" + HACS, timeout=2)
        self.states[HACS]["attributes"]["in_progress"] = False
        self.confirm(HACS)
        state = app.Panel(self.opts).status(live=True)
        self.assertEqual(state["percent"], 25)
        self.assertIsNone(state["install_percent"])
        self.assertFalse(state["installing"])

    def test_progress_handles_zero_legacy_values_and_unknown_totals(self):
        attrs = self.states[CORE]["attributes"]
        for active, reported, expected in (
                (False, 99, (False, None)), (True, None, (True, None)),
                (True, 0, (True, 0)), (True, 100, (True, 100)),
                (0, None, (True, 0)), (45, None, (True, 45)),
                (True, True, (True, None)), (True, 101, (True, None)),
                (True, -1, (True, None)), (True, "50", (True, None))):
            attrs.update(in_progress=active, update_percentage=reported)
            self.assertEqual(app.install_progress(CORE), expected)
        self.states[CORE]["state"] = "unavailable"
        self.assertEqual(app.install_progress(CORE), (False, None))

    def test_install_status_timeout_preserves_queue(self):
        self.tick()
        before = app.load_journal()
        self.req.side_effect = TimeoutError()
        state = app.Panel(self.opts).status(live=True)
        self.assertIsNone(state["install_percent"])
        self.assertEqual(state["pending"], CORE)
        self.assertEqual(state["percent"], 0)
        self.assertEqual(before, app.load_journal())

    def test_scheduled_progress_persists_and_follows_eligible_queue(self):
        panel = app.Panel(self.opts)
        self.opts.update(system_entities=["*"])
        self.tick()
        self.assertIsNone(panel.status()["run"])
        self.assertEqual(panel.status()["scheduled"]["total"], 3)
        self.confirm(CORE)
        self.journal = app.load_journal()
        self.assertEqual(panel.status()["percent"], 33)
        self.opts["excluded_entities"] = [OS]
        self.tick()
        self.assertEqual(panel.status()["percent"], 50)
        self.confirm(APP)
        self.assertNotIn("scheduled", self.journal)
        self.assertIn("2 of 2 confirmed (100%)", self.journal["last_run"])

    def test_confirmed_install_percentage_during_restart(self):
        self.opts.update(core_policy="disabled", community_entities=["*"])
        self.tick()
        self.confirm(HACS)
        self.req.reset_mock()
        state = app.Panel(self.opts).status(live=True)
        self.assertTrue(state["restarting"])
        self.assertEqual(state["percent"], 100)
        self.assertIsNone(state["install_percent"])
        self.req.assert_not_called()
        self.now += timedelta(minutes=1)
        self.boot = self.now
        self.tick()
        self.assertIn("100%", app.load_journal()["last_run"])

    def test_manual_whole_workflow_after_backup_and_reload(self):
        panel = self.panel()
        self.states[STAMP]["state"] = (self.now - timedelta(days=2)).isoformat()
        self.assertEqual(panel.review(False)["delayed"], 4)
        self.assertIsNone(panel.review(False)["offer"])
        cmd = self.approved(panel)
        self.req.assert_not_called()
        app.tick(self.opts, self.journal, command=cmd)
        self.assertEqual(self.req.call_args.args[0], "services/backup/create_automatic")
        self.assertTrue(panel.status()["run"])
        self.assertIsNone(panel.review(True)["offer"])
        self.states[STAMP]["state"] = self.now.isoformat()
        self.states["update.other"] = update()
        self.system["update.other"] = "other_addon"
        for entity in [HACS, CORE, APP, OS]:
            self.journal = app.load_journal()
            self.tick()
            self.assertEqual(self.journal["pending"]["entity"], entity)
            self.tick()
            row = self.states[entity]
            row["attributes"]["installed_version"] = row["attributes"]["latest_version"]
            row["state"] = "off"
            self.tick()
        self.assertIn("4 of 4 confirmed", panel.status()["last"])
        self.assertIsNone(panel.status()["run"])
        self.assertEqual(self.opts["delay_hours"], 48)
        self.tick()
        calls = [c.args[0] for c in self.req.call_args_list]
        self.assertEqual(calls.count("services/update/install"), 4)
        self.assertEqual(calls.count("services/homeassistant/restart"), 0)
        self.assertEqual(calls.count("services/backup/create_automatic"), 1)

    def test_manual_preview_does_not_install(self):
        panel = self.panel()
        self.opts["preview"] = True
        review = panel.review(True)
        self.assertEqual(len(review["targets"]), 4)
        self.assertIsNone(review["offer"])
        with self.assertLogs(app.LOG, level="WARNING"):
            app.tick(self.opts, self.journal, command={"skip": True, "targets": review["targets"]})
        self.assertFalse(app.load_journal())
        self.req.assert_not_called()

    def test_manual_respects_all_filters(self):
        panel = self.panel()
        self.opts.update(excluded_entities=[OS], core_policy="disabled")
        self.states[HACS] = update(new="2.0.0-rc.2")
        self.assertEqual(panel.review(True)["targets"], [[APP, "system", "1", "2"]])
        self.states[APP]["attributes"]["skipped_version"] = "2"
        self.assertFalse(panel.review(True)["targets"])

    def test_manual_changed_queue_fails_closed(self):
        panel = self.panel()
        cmd = self.approved(panel)
        self.states[CORE]["attributes"]["latest_version"] = "2026.12.3"
        app.tick(self.opts, self.journal, command=cmd)
        self.assertNotIn("manual", self.journal)
        self.assertIn("changed", self.journal["last_run"])
        self.req.assert_not_called()

    def test_manual_stop_after_current(self):
        panel = self.panel()
        app.tick(self.opts, self.journal, command=self.approved(panel))
        self.assertTrue(panel.submit({"action": "stop", "token": panel.csrf}))
        app.tick(self.opts, self.journal, command=panel.commands.get_nowait())
        self.assertNotIn("manual", self.journal)
        self.assertIn("pending", self.journal)
        self.states[HACS]["attributes"]["installed_version"] = "2"
        self.tick()
        self.tick()
        self.assertNotIn("pending", self.journal)
        self.assertEqual(sum(c.args[0].endswith("/install") for c in self.req.call_args_list), 1)

    def test_manual_expiry(self):
        panel = self.panel()
        app.tick(self.opts, self.journal, command=self.approved(panel))
        self.now += timedelta(hours=2)
        self.tick()
        self.assertNotIn("manual", self.journal)
        self.assertIn("pending", self.journal)

    def test_manual_keeps_delay_when_not_overridden(self):
        panel = self.panel()
        self.tick()
        app.save(self.journal)
        self.now += timedelta(hours=48)
        self.states[STAMP]["state"] = self.now.isoformat()
        review = panel.review(False)
        self.assertTrue(panel.submit(dict(action="run", offer=review["offer"], token=panel.csrf)))
        app.tick(self.opts, self.journal, command=panel.commands.get_nowait())
        self.assertFalse(self.journal["manual"]["skip"])
        self.assertEqual(self.journal["pending"]["entity"], HACS)

    def test_manual_rejects_busy_and_bad_requests(self):
        panel = self.panel()
        offer = panel.review(True)["offer"]
        self.assertFalse(panel.submit(dict(action="run", offer=offer, token="wrong")))
        with patch.object(app.time, "monotonic", return_value=app.time.monotonic() + 301):
            self.assertFalse(panel.submit(dict(action="run", offer=offer, token=panel.csrf)))
        self.states[MANAGER]["state"] = "create_backup"
        self.assertIsNone(panel.review(True)["offer"])
        self.states[MANAGER]["state"] = "idle"
        self.states[FW]["attributes"]["in_progress"] = True
        self.assertIsNone(panel.review(True)["offer"])
        self.assertTrue(panel.commands.empty())
        self.req.assert_not_called()

    def test_ingress_only(self):
        self.assertTrue(app.Ingress.verify_request(None, None, ("172.30.32.2", 123)))
        self.assertFalse(app.Ingress.verify_request(None, None, ("172.30.32.5", 123)))


    def market_offer(self):
        self.opts.update(core_policy="disabled", community_entities=[HACS])
        self.states[HACS]["marketplace_accepted"] = False

    def test_auto_approval_default_and_upgrade(self):
        self.market_offer()
        self.assertIs(self.opts["auto_accept_marketplace_warning"], True)
        self.assertTrue(app.auto_accept({}))
        with patch.object(app, "marketplace") as approval:
            def accept(*, accept):
                self.assertTrue(accept)
                self.req.assert_not_called()
                self.states[HACS]["marketplace_accepted"] = True
                return True
            approval.side_effect = accept
            self.tick()
            approval.assert_called_once_with(accept=True)
        self.req.assert_called_once_with("services/update/install", {"entity_id": HACS}, timeout=7200)

    @patch.object(app, "marketplace")
    def test_preview_and_test_runs_never_accept(self, approval):
        self.market_offer()
        panel = app.Panel(self.opts)
        review = panel.review(True)
        self.assertTrue(review["needs_approval"])
        self.assertEqual((review["held"], review["delayed"]), (0, 0))
        self.opts["preview"] = True
        self.tick()
        self.assertIsNone(panel.review(True)["offer"])
        approval.assert_not_called()
        self.req.assert_not_called()

    @patch.object(app, "marketplace")
    def test_no_accept_for_ineligible_installs(self, approval):
        self.market_offer()
        for change in (dict(delay_hours=48), dict(start_hour=8), dict(excluded_entities=[HACS]),
                       dict(auto_accept_marketplace_warning=False), dict(community_entities=[])):
            app.tick(dict(self.opts, **change), {})
        self.states[MANAGER]["state"] = "create_backup"
        self.tick()
        self.states[MANAGER]["state"] = "idle"
        self.states[FW]["attributes"]["in_progress"] = True
        self.tick()
        self.states[FW]["attributes"]["in_progress"] = False
        self.states[HACS]["marketplace_accepted"] = None
        self.tick()
        self.req.assert_not_called()
        self.states[HACS]["marketplace_accepted"] = False
        self.states[STAMP]["state"] = "unknown"
        self.tick()
        self.assertEqual(self.req.call_args.args[0], "services/backup/create_automatic")
        approval.assert_not_called()

    @patch.object(app, "marketplace", return_value=True)
    def test_rereads_marketplace_and_versions_after_accepting(self, approval):
        self.market_offer()
        self.tick()  # The entity still reports approval missing.
        self.req.assert_not_called()
        def changed(**kwargs):
            self.states[HACS]["marketplace_accepted"] = True
            self.states[HACS]["attributes"]["latest_version"] = "3"
            return True
        approval.side_effect = changed
        self.tick()
        self.req.assert_not_called()
        self.assertNotIn("attempts", self.journal)

    @patch.object(app, "marketplace", side_effect=TimeoutError)
    def test_approval_failure_holds_only_marketplace(self, approval):
        self.market_offer()
        self.opts["system_entities"] = [APP]
        with self.assertLogs(app.LOG, level="WARNING"):
            self.tick()
        self.assertNotIn("pending", self.journal)
        self.assertNotIn("attempts", self.journal)
        self.tick()
        approval.assert_called_once_with(accept=True)
        self.assertEqual(self.journal["pending"]["entity"], APP)

    def test_legacy_recovery_with_auto_approval(self):
        panel, command = self.legacy_rejection()
        self.states[HACS]["marketplace_accepted"] = False
        self.assertTrue(panel.submit(command))
        with patch.object(app, "marketplace") as approval:
            app.tick(self.opts, self.journal, command=panel.commands.get_nowait())
            self.assertIsNone(panel.status()["pending"])
            self.assertTrue(panel.review(True)["needs_approval"])
            approval.assert_not_called()

    def test_marketplace_approval_holds_only_marketplace(self):
        self.opts["auto_accept_marketplace_warning"] = False
        panel = self.panel()
        for accepted in (False, None):
            self.states[HACS]["marketplace_accepted"] = accepted
            result = panel.review(True)
            self.assertEqual(result["held"], 1)
            self.assertEqual([r[0] for r in result["targets"]], [CORE, APP, OS])
        self.states[HACS]["marketplace_accepted"] = True
        self.assertIn(HACS, [r[0] for r in panel.review(True)["targets"]])
        self.req.assert_not_called()

    def legacy_rejection(self):
        panel = self.panel()
        self.journal.update(pending=dict(group="community", entity=HACS, new="2", start=123, ack=0),
                            attempts={HACS: ["2026-12-26","2"], APP: ["2026-12-26","2"]},
                            manual=dict(confirmed=0,total=3,remaining=[]))
        app.save(self.journal)
        command = dict(action="clear_rejection", token=panel.csrf, start=123,
                       entity=HACS, confirmed=True)
        return panel, command

    def test_legacy_recovery_allows_review_without_installing(self):
        self.opts["notification_level"] = "progress"
        panel, command = self.legacy_rejection()
        self.states[HACS]["marketplace_accepted"] = True
        for bad in (dict(confirmed=False), dict(token="wrong"), dict(start=30), dict(entity=APP)):
            self.assertFalse(panel.submit(dict(command, **bad)))
        self.assertTrue(panel.submit(command))
        app.tick(self.opts, self.journal, command=panel.commands.get_nowait())
        self.assertIsNone(panel.status()["pending"])
        self.assertIsNone(panel.status()["run"])
        self.assertIn(APP, app.load_journal()["attempts"])
        self.assertNotIn(HACS, app.load_journal()["attempts"])
        self.assertIn(HACS, [r[0] for r in panel.review(True)["targets"]])
        self.assertEqual([c.args[0] for c in self.req.call_args_list],
                         ["services/persistent_notification/create"])
        self.assertFalse(panel.submit(command))

    def test_never_clear_unverified_or_uncertain_installs(self):
        self.opts["auto_accept_marketplace_warning"] = False
        panel, command = self.legacy_rejection()
        with self.assertLogs(app.LOG, level="WARNING"):
            for row in (update(), dict(update(), marketplace_accepted=False),
                        dict(update(), marketplace_accepted=True, state="unavailable"),
                        dict(update(old="2"), marketplace_accepted=True),
                        dict(update(), marketplace_accepted=True, attributes=dict(in_progress=True,installed_version="1"))):
                self.states[HACS] = row
                app.tick(self.opts, self.journal, command=command)
                self.assertIn("pending", self.journal)
        self.journal["pending"].update(preflight=True, issue="TimeoutError")
        app.save(self.journal)
        self.assertFalse(panel.submit(command))
        self.req.assert_not_called()


class TestMarketplace(unittest.TestCase):
    def exchange(self, *answers, accept=False):
        with patch.dict(os.environ, SUPERVISOR_TOKEN="test"), patch.object(app, "connect") as conn:
            ws = conn.return_value.__enter__.return_value
            frames = [{"type":"auth_required"}, {"type":"auth_ok"}]
            for i, result in enumerate(answers, 1):
                frames.append(dict(type="result", success=True, id=i, result=result))
            ws.recv.side_effect = [json.dumps(msg) for msg in frames]
            result = app.marketplace(accept=accept)
            sent = [json.loads(c.args[0])["type"] for c in ws.send.call_args_list]
            self.assertIsNone(conn.call_args.kwargs["proxy"])
            self.assertEqual(conn.call_args.args[0], "ws://supervisor/core/websocket")
            return result, sent

    def test_check_does_not_accept(self):
        self.assertEqual(self.exchange({"warning_accepted":False}),
                         (False, ["auth", "marketplace/info"]))
        self.assertEqual(self.exchange({"warning_accepted":True}, accept=True),
                         (True, ["auth", "marketplace/info"]))

    def test_accept_requires_readback(self):
        for value in (True,False):
            result, sent = self.exchange({"warning_accepted":False}, None, {"warning_accepted":value},
                                         accept=True)
            self.assertEqual(result, value)
            self.assertEqual(sent, ["auth", "marketplace/info", "marketplace/warning/accept",
                                    "marketplace/info"])

    def test_recognized_rejection_with_no_raw_body_leak(self):
        with patch.dict(os.environ, SUPERVISOR_TOKEN="test"), patch.object(app, "HTTPConnection") as ctor:
            conn = ctor.return_value
            msg = {"message":"Open the Marketplace and read the warning first. private content"}
            conn.getresponse.return_value = Mock(status=500, read=Mock(return_value=json.dumps(msg)))
            with self.assertRaisesRegex(RuntimeError, "Marketplace warning not accepted") as thrown:
                app.request("services/update/install", {"entity_id":HACS})
            self.assertNotIn("private content", str(thrown.exception))


class TestReleases(unittest.TestCase):
    def test_repository_mapping_and_tag_validation(self):
        attrs = dict(latest_version="1.2")
        for slug, name in (("OS", "operating-system"), ("supervisor", "supervisor"), ("core", "core")):
            self.assertEqual(app.github_release(slug, attrs), ("home-assistant/" + name, "1.2"))
        url = "https://github.com/example/project/releases/tag/v1.2"
        self.assertEqual(app.github_release(None, dict(attrs, release_url=url)), ("example/project", "v1.2"))
        for bad in (url + "3", url.replace("github.com", "github.com.example"), url + "/extra"):
            self.assertIsNone(app.github_release(None, dict(attrs, release_url=bad)))

    def test_no_ambiguous_dates(self):
        for value in (None, "2026-12-01", "2026-12-01T10:00", "unknown", 123):
            self.assertIsNone(app.publication_time(value))

    def test_public_lookup_checks_tag_and_caches(self):
        with patch.object(app, "build_opener") as opener, patch.dict(app._release_cache, clear=True):
            fetch = opener.return_value.open
            reply = fetch.return_value.__enter__.return_value
            data = dict(tag_name="v2", published_at="2026-12-19T21:13:25Z")
            reply.read.return_value = json.dumps(data)
            deadline = app.time.monotonic() + 10
            for _ in range(2):
                self.assertEqual(app.github_published("org/project", "v2", deadline), 1797714805)
            fetch.assert_called_once()
            request = fetch.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/repos/org/project/releases/tags/v2")
            self.assertFalse(request.has_header("Authorization"))
            self.assertIsNone(app.github_published("org/project", "v3", deadline))
            fetch.side_effect = TimeoutError()
            self.assertIsNone(app.github_published("org/project", "v4", deadline))


class TestProxy(unittest.TestCase):
    @patch.object(app, "marketplace", return_value=False)
    def test_snapshot_proxy(self, marketplace_check):
        rows = [{"entity_id": "update.x", "state": "on"}, {"entity_id": "person.x"}]
        template = ["2026-12-26T03:15:00+01:00", [], ["update.hacs_item"], ["update.x"], []]
        with patch.dict(os.environ, SUPERVISOR_TOKEN="test"), patch.object(app, "HTTPConnection") as ctor:
            conn = ctor.return_value
            conn.getresponse.side_effect = [Mock(status=200, read=Mock(return_value=json.dumps(v)))
                                            for v in [rows, template]]
            now, states, _, community, _ = app.snapshot()
            self.assertEqual(now.hour, 3)
            self.assertEqual(list(states), ["update.x"])
            self.assertIs(states["update.x"]["marketplace_accepted"], False)
            marketplace_check.assert_called_once_with()
            self.assertEqual(community, {"update.hacs_item", "update.x"})
            self.assertEqual(conn.request.call_args.args[3]["Authorization"], "Bearer test")
            self.assertEqual(conn.request.call_args.args[:2], ("POST", "/core/api/template"))

    def test_http_failure(self):
        with patch.dict(os.environ, SUPERVISOR_TOKEN="test"), patch.object(app, "HTTPConnection") as ctor:
            ctor.return_value.getresponse.return_value.status = 403
            with self.assertRaises(RuntimeError):
                app.request("states")


if __name__ == "__main__":
    unittest.main()
