# Update Window

## Marketplace approval

**Automatic approval is enabled by default**, including upgrades without an existing preference. The app accepts missing or revised Marketplace warnings for its Supervisor connection immediately before an eligible live install. This approval can apply to other apps that use the same account. Read the notice under **Settings → Marketplace**. Community projects run inside Home Assistant and may have access to your data.

Preview and Test run never record an acceptance. A live run first verifies the backup, schedule, exclusions and update version. If acceptance is needed, the app requests it through Core, reads the result and repeats the install checks. If approval cannot be verified, the Marketplace install is held back. Other update groups remain eligible.

To require manual approval, turn off **Automatically accept Marketplace warnings** in Configuration or set `auto_accept_marketplace_warning: false`, then save and restart Update Window. This does not revoke a previous approval. When a warning is outstanding and preview is off, open the Web UI, read the warning and select **Accept for Update Window** if you agree.

### Recover from a previously rejected request

If an older version paused after a Marketplace rejection, check **Settings → System → Logs → Home Assistant Core** for the relevant update.install entry. Only use these steps when Core explicitly says the Marketplace warning blocked the request.

1. Check that the old version is still installed and no installation is underway. If you disabled automatic approval, review and accept the warning in the app first.
2. With preview off, confirm those checks and select **Clear rejected request**. This ends the old manual run and releases the same-day hold only for the rejected version. It does not initiate a new install.
3. Review the refreshed queue. To retry immediately, select **Skip the 48-hour delay for this run only** if needed, then **Run now → Start updates**. Normal scheduled updates remain enabled.

An unresolved timeout, restart or other error needs investigation. If the target version is already installed, let the app confirm it. Do not clear the request.

## Run the full workflow manually

Open **Settings → Apps → Update Window → Open Web UI**. The app must be running. Use **Start** first if needed.

1. Select **Test run** to review pending updates and backup readiness. This reads the latest states available in Home Assistant. It calls no install, restart or backup actions.
2. To include releases still inside the waiting period, check **Skip the 48-hour delay for this run only**. The number reflects your configured delay. Review the refreshed queue, including any opted-in firmware. Preview mode allows testing only.
3. For real installs, turn off **Preview only** in Configuration if needed, save and restart the app. Review the queue and select **Run now → Start updates**. The review expires after five minutes. If the queue changes before starting, test again.
4. Follow progress on the same page. You can close the page during the run. Use **Stop after current update** to discard the remaining manual queue. A backup or installation already sent to Home Assistant can continue.

A manual run opens a one-time window starting immediately, for the configured window length (two hours by default). It checks the backup, requests one when needed, confirms each update, and applies the configured community restart policy even outside normal hours. This may interrupt Home Assistant. The panel can temporarily disconnect during a restart. OS goes last and may require a separate host reboot.

The saved queue contains only reviewed entities and versions. Newly offered or changed releases cannot join it. Exclusions, firmware selection, skipped versions, backup checks and the same-day retry guard still apply. If the window ends, no more manual installs start. The normal schedule stays independent, including if you stop a manual run during scheduled hours.

## Notifications

Open **Settings → Apps → Update Window → Configuration** and choose **Notifications**. Save and restart Update Window to apply changes.

| Level | Home Assistant | Optional phone notifications |
| --- | --- | --- |
| `progress` | Backup status, one running summary, results and alerts | Results and alerts |
| `summary` (default) | Results and alerts | Results and alerts |
| `problems` | Alerts only | Alerts only |

Existing installations keep their saved level. To switch from Progress, choose Summary and restart the app.

In Progress mode, the summary updates when a version is confirmed. It shows the confirmed count, percentage and up to 12 recent version changes. If the batch needs a Core restart, completion waits for restart verification. Open the Web UI for live installation percentages.

Install, backup, Marketplace and restart issues have separate notifications. The app requests dismissal in Home Assistant when the relevant check succeeds or a request is cleared. An unresolved issue can update its existing alert without sending another phone notification. Preview and Test run are silent.

### Optional phone alerts

Phone notifications are off by default. In **Developer Tools → Actions**, search for `notify.mobile_app_` and copy the exact action for your phone. Add it to **Companion app notifications**. For example, replace the value below with your own action.

    mobile_notify:
      - notify.mobile_app_my_phone

Each listed device can receive update names and versions on its lock screen. Remove all entries to turn off phone notifications. Delivery is best effort. Check the app log if a notification fails. [Companion app notification setup](https://companion.home-assistant.io/docs/notifications/notifications-basic/).

## Reading progress

Open **Update Window → Open Web UI** during a manual or scheduled run. The panel refreshes every four seconds.

- **Queue progress** counts confirmed versions. For example, 2 of 4 confirmed means 50%, regardless of how long each update takes. The manual queue contains the reviewed versions. The scheduled total can change as offers become eligible or unavailable.
- **Current install** shows the percentage reported by the update entity. When only a busy signal is available, the activity bar runs without a number. The app still waits for the expected version before counting the update as confirmed.
- **Core startup** is a separate step. The panel can show 100% of updates confirmed while it verifies the restart. The run finishes once verification succeeds.

## Automatic updates

**Live mode is the default on fresh installs.** Enable **Preview only** before starting if you want to review the plan without calling any actions. Open **Log** to see detected update IDs, groups, versions and eligibility. Save changes under **Configuration** and restart this app to apply them.

| Group | Default behavior |
| --- | --- |
| Core | Stable releases, including new months. Patch limits upgrades to the installed year and month. Disabled skips Core. The Supervisor device identifier identifies renamed Core entities. Keep the configured Core ID current for inventory reporting. |
| System | All apps, OS and Supervisor. Update Window cannot update itself. Update it through the app store. |
| Community | HACS and Marketplace repositories with numeric release tags such as 2.4.0 or v1.3. Pre-release suffixes and unrecognized tags are skipped. Disable pre-releases in each repository, since a plain numeric tag alone cannot prove release status. |
| Firmware | Only explicitly listed device firmware update IDs. |
| Other | All remaining installable update entities. These may include automation blueprints, camera updates, NAS packages and other device software. |

For system, community and other updates, a single `"*"` selects all eligible entities, an empty list disables that group, and a list of IDs selects only those IDs. New entities join wildcard groups automatically. Add exact IDs such as `update.mosquitto_broker_update` to `excluded_entities` to keep them out of every group. Firmware has no wildcard option.

**Upgrading to 0.5.0** enables Other updates by default, including for saved configurations without an `other_entities` setting. Check **Web UI → Test run** to review them. Select **Skip the waiting period** for the test to see new offers immediately.

The Firmware setting applies to entities Home Assistant labels as firmware. Some integrations expose device updates under Other, even when they change firmware. Use `excluded_entities` for devices that should never update unattended, or set `other_entities: []` to disable the group. Other accepts provider version formats such as build strings and commit IDs. It doesn't request a Core restart on its own.

Only enabled update entities with an install action are eligible. Skipped and unavailable versions are ignored. Providers that only support installing the latest version could change their offer between final verification and installation. System updates follow the configured release channels and can include breaking changes.

## Default configuration

If upgrading from 0.1.0, check saved values. To adopt these defaults, edit the configuration as YAML and preserve your own sensor IDs, firmware choices, exclusions and recovery counter.

```yaml
preview: false
start_hour: 3
window_hours: 2
delay_hours: 48
unknown_release: observe
core_entity: update.home_assistant_core_update
core_policy: stable
system_entities: ["*"]
community_entities: ["*"]
other_entities: ["*"]
auto_accept_marketplace_warning: true
excluded_entities: []
firmware_entities: []
restart_after_community: true
backup_age_hours: 24
backup_sensor: sensor.backup_last_successful_automatic_backup
manager_sensor: sensor.backup_backup_manager_state
notification_level: summary
mobile_notify: []
acknowledge: 0
```

## Release timing

The default delay is 48 elapsed hours from publication of the offered version. A release discovered 47 hours after publication has one hour left. An older release can qualify on the first check. The next install still needs an open window, an idle system and a recent backup.

Open **Web UI → Release dates and delay deadlines** with the delay enabled to see times in your browser's time zone. The log shows deadlines in UTC. The deadline only determines eligibility. It does not schedule an install for that exact minute.

The app reads timezone-aware timestamps from `latest_version_published_at`, `release_datetime`, `release_date` or `published_at` on the update entity. It can also read GitHub's `published_at` for the exact release tag of Core, OS, Supervisor and entities with a matching GitHub release link. This sends the public repository and tag to api.github.com, including during preview or review. It sends no Home Assistant credentials. The app caches the date for the offered version and retries failed lookups after 30 minutes. Entity change times and tag creation dates do not determine publication.

If publication time is unavailable, including during a lookup failure, choose **When the publication time is unavailable** in Configuration.

- `observe` (default) waits the configured hours from first observation of that version. A verified date takes precedence as soon as it becomes available.
- `hold` waits for a verified publication time. A manual run can still skip the delay.
- `immediate` skips the age check for undated versions. This can install a new release sooner than intended if the provider is offline.

Setting the delay to zero or skipping it for one run bypasses the age check and GitHub lookup for that run.

## Scheduling and backups

- New installs can start from 03:00 until just before 05:00 in Home Assistant local time. An install can finish after the window closes. Offers are ordered by age, then entity ID, with Core moved after eligible community updates. OS goes last because a reboot may be needed. Each install must be confirmed before the next starts. There is no nightly count limit. Each version has its own release time.
- Configure automatic backups in **Settings → System → Backups**. Include Home Assistant and the apps you want to recover. Verify storage, retention and access to your emergency kit. The app checks the last successful timestamp and the backup manager's idle state. It cannot verify the backup contents or restorability.
- If the last automatic backup is older than the limit or has never succeeded, the app requests one automatic backup per date at most. It waits for the success sensor before installing. A busy manager, missing sensor, invalid time or unavailable backup status blocks installation. Change both sensor IDs if you renamed them.
- Independent update systems keep their own schedules. Review any overlapping app auto-updates and automations. This app does not change those settings or bypass Home Assistant restrictions. Review critical fixes manually if the delay would be too long.
- Home Assistant updates can interrupt automations. A Core update can restart Core. OS updates may require a separate host reboot. The app does not explicitly reboot the host.
- A Home Assistant backup cannot roll back device firmware. Leave locks, alarms, network equipment, power controllers, battery devices requiring wake-up and any equipment where interruption is unsafe off the list. Keep selected devices powered throughout installation.

## Core restarts

With **Restart Core once after community updates** enabled, the app confirms each eligible HACS or Marketplace update, including cards and themes, before continuing. It requests a single Core restart when the queue drains. If a Core upgrade already loaded the changes, the app skips the extra restart. A busy backup or update delays the request. If the window closes first, the app retains the restart for the next eligible window.

The app records the restart request before sending it. If the connection drops, the app checks again every ten seconds and never repeats the same request automatically. It waits for Core to report normal operation outside safe and recovery modes. It checks the [Uptime sensor](https://www.home-assistant.io/integrations/uptime/) when available. Otherwise, it infers a fresh startup when all live entity states have changed since the request, with at least five entities across three domains. This fallback is an estimate. A timeout alone cannot confirm a restart.

**Upgrading with a pending restart from 0.3.x?** Leave the manual recovery counter unchanged. Once the installed version and fresh startup are verified, the app resumes any remaining approved updates within the active window. If the manual window expired, review the queue and use **Run now** to start a new one.

If verification takes more than ten minutes after the request, check **Settings → System → Logs → Home Assistant Core**. Restart Core yourself if the restart never happened. The app keeps checking automatically. If detection remains inconclusive, enable the Uptime integration and verify Core has restarted with the new code.

## If an update stalls

The app records its target in persistent storage before sending the install request. It pauses further installs until the entity reports the expected installed version and no progress. A version match does not prove that the updated device or integration works. Review Home Assistant notifications, the app log and device status. A slow install call may wait up to two hours. An unresolved install triggers a warning at the next check once 30 minutes have elapsed.

1. Check the target in **Settings → System → Updates**. Wait for any active update to finish. Complete a required restart or reboot after checking the device or integration instructions.
2. If the installed version now matches, the app clears the pause automatically in live mode. If an install failed, fix it manually or remove the ID from the selected list before allowing another attempt.
3. Only after verifying the system is safe, increase **Manual recovery counter** by one and restart the app in live mode. This clears a remaining pause without confirming success. The same version on the same entity is never retried that day. This counter is for unresolved installations only.

Stopping this app prevents new requests. An install already handed to Home Assistant can continue. There is no automatic rollback.
