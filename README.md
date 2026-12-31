# Update Window for Home Assistant OS

Schedule Home Assistant Core, Supervisor, apps, OS, HACS, Marketplace and other installable updates.

[![Add this repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdobrac%2Fha-update-window)

**Experimental community app.** **Automatic installs and Marketplace warning acceptance are enabled by default.** Offline tests simulate Home Assistant. Review your backup settings and device requirements before allowing unattended updates. A Home Assistant backup cannot restore device firmware.

## Install on Home Assistant OS

1. Tap **Add this repository to Home Assistant** above and confirm **Add**. Alternatively, open **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/dobrac/ha-update-window`.
2. Find **Update Window** in the app store. If needed, choose **⋮ → Check for updates** and refresh the page.
3. Choose **Install**. To review the plan first, enable **Preview only** in Configuration before selecting **Start**. Home Assistant builds the app from this repository on your 64-bit ARM or x86 device. The initial install pulls the Python base image.
4. Open **Log** to see your update entities. Follow the [configuration and recovery guide](update_window/DOCS.md) to select them and verify your backups.

The default policy waits **48 hours** after the offered version was published, then starts updates one at a time from **03:00 to 05:00** local time. Each install waits for confirmation of the previous one. There is no nightly count limit. A backup no older than 24 hours is required. If the publication time is unavailable, the default fallback waits 48 hours after discovery. [Release sources and fallback settings](update_window/DOCS.md#release-timing).

**New in 0.5.0** — The [Other group](update_window/DOCS.md#automatic-updates) now includes all remaining installable updates by default, even on upgrades. This can include camera software, automation blueprints and NAS packages. Entities labeled as firmware still require explicit selection. Review your exclusions before starting.

**[Notifications](update_window/DOCS.md#notifications)** show a running summary with version changes and keep problems separate. Choose summaries or alerts only for fewer notifications. Companion app push notifications are optional.

**Live progress.** Open the Web UI to see the percentage of updates confirmed and the current installation percentage when available. [Reading progress](update_window/DOCS.md#reading-progress).

**One Core restart per batch.** The app waits for all eligible updates in the queue, then requests one restart for community updates if still needed. It detects when Core is running again and resumes automatically. [How restart detection works](update_window/DOCS.md#core-restarts).

**Upgrading from 0.1.0?** Check saved options after upgrading. To use the new policy, apply the [default configuration](update_window/DOCS.md#default-configuration), preserving any custom sensor IDs, exclusions, firmware selections and recovery counter.

This package requires the Home Assistant Core API, which grants the app administrator-level access through the Supervisor proxy. The control panel runs behind Home Assistant ingress with no port published to the host. The updater does not request the Docker socket, host mounts or a Supervisor manager role.

## Marketplace

Before a live Marketplace install, the app automatically accepts missing or revised warnings for its account, which may be shared with other apps. Turn off `auto_accept_marketplace_warning` to require manual approval. Preview and Test run leave approval unchanged. [Approval and recovery instructions](update_window/DOCS.md#marketplace-approval).

## Run now

Open **Update Window → Open Web UI** and choose **Test run** to inspect the entire queue without applying changes. To test real upgrades immediately, tick **Skip the 48-hour delay for this run only**, check the list, and choose **Run now → Start updates**. The run uses your existing backup checks and restart policy. [Manual workflow and stop controls](update_window/DOCS.md#run-the-full-workflow-manually).

## Check the source

Run `python3 -B -m unittest discover -s tests -v` from the repository root with Python 3.11+, PyYAML and `websockets==16.0`. Tests simulate the Core API, the update entities and the clock. The app uses the Python standard library and websockets for the local Marketplace API. The container and real device updates still need live validation.

## References

- [Install a local app](https://contributors.home-assistant.io/apps/first-app/)
- [Home Assistant update action](https://www.home-assistant.io/actions/update.install/)
- [Automatic backups](https://www.home-assistant.io/actions/backup.create_automatic/)
- [HACS update entities](https://hacs.dev/docs/use/entities/update/)
- [Marketplace changes in Home Assistant 2026.11](https://www.home-assistant.io/blog/2026/11/04/release-202611/)
