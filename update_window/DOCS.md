# Update Window

## Start with the log

Leave **Preview only** enabled. Open **Log** after starting the app to see each update entity, group, current version, offered version and status. Preview records the time each selected version was first seen, but calls no Home Assistant actions. The app checks every five minutes and every minute while awaiting confirmation.

On **Configuration**, copy exact entity IDs from the log into the appropriate fields. Save and restart this app to load changes. Check the log again before turning off preview. The delay includes time spent in preview, so switching to live during the maintenance hour can start an eligible install immediately.

| Group in log | What to set |
| --- | --- |
| core | Confirm the Core entity ID. The default patch policy allows only a higher patch number in the same year and month. Stable also allows later monthly versions. Disabled leaves Core alone. |
| system | Select individual apps, OS or Supervisor entities. If you renamed Core, set its correct ID in the Core field first. Never put Core in this list, which has no patch filter. Leave Update Window itself out. |
| community | Select specific HACS or Marketplace repositories. Check pre-release settings for each. Restart Core after updates to loaded integrations. |
| firmware | Select individual firmware entities only after verifying that the devices can update unattended. |
| other | No action. The entity does not belong to a recognized group. |

Only enabled update entities with an install action can be updated. Devices must advertise the firmware device class. Versions marked skipped, unavailable entities and updates already running are left alone. All non-Core groups use the version the integration offers. They may include major changes and pre-releases. Check release channels, especially on community repositories. The app rechecks the offer immediately before installation. Providers that only support installing the latest version could still change it during the request.

## Example

These IDs are illustrative. Use the actual IDs printed by your instance. If using the form, enter one ID per list item. To use the YAML editor, replace the example values first.

```yaml
preview: true
start_hour: 3
delay_hours: 48
core_entity: update.home_assistant_core_update
core_policy: patch
system_entities:
  - update.mosquitto_broker_update
  - update.home_assistant_operating_system_update
community_entities:
  - update.example_integration_update
firmware_entities:
  - update.desk_lamp_firmware
restart_after_community: false
backup_age_hours: 24
backup_sensor: sensor.backup_last_successful_automatic_backup
manager_sensor: sensor.backup_backup_manager_state
acknowledge: 0
```

## Scheduling and backups

- The default maintenance hour is 03:00–03:59 in Home Assistant's time zone. Only the start time is limited. Long installs can extend beyond the hour. The oldest eligible offer goes first, with ties sorted by entity ID. At most one install is requested per local date. A new version resets the delay.
- Configure automatic backups in **Settings → System → Backups**. Include Home Assistant and the apps you want to recover. Verify storage, retention and access to your emergency kit. The app checks the last successful timestamp and the backup manager's idle state. It cannot verify the backup contents or restorability.
- If the last automatic backup is older than the limit or has never succeeded, the app requests one automatic backup per date at most. It waits for the success sensor before installing. A busy manager, missing sensor, invalid time or unavailable backup status blocks installation. Change both sensor IDs if you renamed them.
- Independent update systems keep their own schedules. Review any overlapping app auto-updates and automations. This app does not change those settings or bypass Home Assistant restrictions. Review critical fixes manually if the delay would be too long.
- Home Assistant updates can interrupt automations. A Core update can restart Core. OS updates may require a separate host reboot. The app does not explicitly reboot the host. For community updates the optional restart setting requests a Core restart only after the selected entity reports the expected version immediately after installation, while still inside the window and with no other update or backup detected. It applies to cards and themes as well. If the version appears later or needs a restart to appear, check Settings and restart manually.
- A Home Assistant backup cannot roll back device firmware. Leave locks, alarms, network equipment, power controllers, battery devices requiring wake-up and any equipment where interruption is unsafe off the list. Keep selected devices powered throughout installation.

## If an update stalls

The app records its target in persistent storage before sending the install request. It pauses further installs until the entity reports the expected installed version and no progress. A version match does not prove that the updated device or integration works. Review Home Assistant notifications, the app log and device status. A slow install call may wait up to two hours. An unresolved install triggers a warning at the next check once 30 minutes have elapsed.

1. Check the target in **Settings → System → Updates**. Wait for any active update to finish. Complete a required restart or reboot after checking the device or integration instructions.
2. If the installed version now matches, the app clears the pause automatically in live mode. If an install failed, fix it manually or remove the ID from the selected list before allowing another attempt.
3. Only after verifying the system is safe, increase **Manual recovery counter** by one and restart the app in live mode. This clears a remaining pause without confirming success. The daily limit still applies. An eligible version can be retried on a later check.

Stopping this app prevents new requests. An install already handed to Home Assistant can continue. There is no automatic rollback.
