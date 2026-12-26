# Changelog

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
