# Changelog

## 0.7.1

- Default to Summary notifications for final results and problem alerts. Existing saved notification preferences remain unchanged.

## 0.7.0

- Show one running summary with friendly names, previous and new versions, confirmed percentage and Core restart status.
- Keep install, backup, Marketplace and restart alerts separate. Clear resolved alerts in Home Assistant.
- Choose progress, summaries or problems only. Optionally send results and alerts to selected Companion app devices. Phone notifications are off by default.

## 0.6.0

- Count the update delay from publication using provider timestamps and public GitHub release lookups for matching tags. Older releases can qualify on the first check.
- Show release dates and delay deadlines in the Web UI.
- Configure undated updates to wait from discovery (default), stay on hold or skip the delay. The maintenance window, backups and exclusions still apply.

## 0.5.0

- Enable all installable updates in the Other group by default for scheduled and manual runs. This also applies when upgrading and may include cameras, NAS packages and automation blueprints.
- Configure `other_entities` with `["*"]`, a list of update IDs or `[]`. Global exclusions, the release delay, backup checks and version confirmation still apply.
- Keep the separate firmware selection and Core policies. Skip Supervisor entities with missing identifiers.

## 0.4.2

- Fix the unresponsive **Start updates** button in 0.4.1. The confirmation button and progress display now have distinct IDs.
- Add a check for duplicate IDs and a browser test that taps the visible button with two reviewed updates.

## 0.4.1

- Show the percentage of confirmed updates alongside the count for manual and scheduled queues.
- Show a separate live percentage for the current install when Home Assistant provides one. Otherwise, show an activity bar while the install is running.
- Keep restart verification visible after the queue reaches 100% confirmed.

## 0.4.0

- Install eligible community updates one at a time and request one Core restart at the end of the queue. A scheduled Core upgrade runs after the integrations and can cover the restart.
- Detect a fresh, healthy Core startup and resume automatically, even if the restart disconnected the app. A pending restart from 0.3.x can recover without changing the manual recovery counter.
- Show restart progress in the Web UI. If verification takes over ten minutes, the app keeps checking and asks you to check the Core logs.

## 0.3.2

- Enable automatic acceptance of missing or revised Marketplace warnings by default for live installs. This applies to the app account, which other apps may share. Disable it in Configuration to require manual approval.
- Verify approval and repeat the install checks before continuing. Preview and Test run remain read-only.
- Allow a user-verified Marketplace rejection to be cleared before automatic approval. Review and start a fresh run to retry.

## 0.3.1

- Check Marketplace approval for the account used by the app. Hold unapproved Marketplace updates while leaving unrelated eligible updates available.
- Add an explicit approval step to the Web UI and verify it through Home Assistant Core.
- Recover a confirmed Marketplace warning rejection from version 0.3.0 without resetting configuration or clearing unrelated retry holds.
- Show the install request status in the panel without exposing raw API response bodies.

## 0.3.0

- Open Web UI to test the full queue and start a one-time maintenance window immediately.
- Optionally skip the release delay for this run only. Existing backup, selection, confirmation and restart rules still apply.
- Review exact versions before starting, monitor progress across restarts and stop remaining manual updates.

## 0.2.0

- Enable live scheduling by default from 03:00 to 05:00 local time. Keep the 48-hour delay and 24-hour backup limit.
- Include stable Core releases, Supervisor, OS, other apps and numeric community releases. Firmware remains opt-in.
- Allow global exclusions and restart Core by default after confirmed community installs.
- Remove the nightly count limit. Wait for confirmation between installs and put OS last.
- Review existing saved settings after upgrading. The Documentation tab lists the new defaults.

## 0.1.0

- Preview available updates and select the system, community and firmware entities to manage.
- Schedule one install per day with a configurable delay and Core version policy.
- Wait for a recent successful automatic backup and pause on unconfirmed installs.
