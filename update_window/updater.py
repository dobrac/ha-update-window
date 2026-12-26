"""One update at a time through the local Home Assistant Core API."""
import json
import logging
import os
import re
import time
from datetime import datetime
from http.client import HTTPConnection
from pathlib import Path

DATA = Path("/data")
LOG = logging.getLogger("update_window")
TEMPLATE = """{% set ns = namespace(system=[]) %}
{% for entity in integration_entities('hassio') if entity.startswith('update.') %}
  {% for domain, slug in device_attr(entity, 'identifiers') or [] if domain == 'hassio' %}
    {% set ns.system = ns.system + [[entity, slug]] %}
  {% endfor %}
{% endfor %}
{{ [now().isoformat(), ns.system,
integration_entities('hacs') | list, integration_entities('marketplace') | list,
integration_entities('backup') | list] | to_json }}"""
GROUPS = ("system", "community", "firmware")
INSTALL = 1  # UpdateEntityFeature.INSTALL
SPECIFIC_VERSION = 2


def validate(opts):
    ids = [opts["core_entity"]]
    for group in GROUPS:
        items = opts[group + "_entities"]
        if not isinstance(items, list):
            raise ValueError(f"{group} must be a list")
        if group != "firmware" and items == ["*"]:
            continue
        ids.extend(items)
    excluded = opts["excluded_entities"]
    if not isinstance(excluded, list) or not all(re.fullmatch(r"update\.[a-z0-9_]+", x) for x in excluded):
        raise ValueError("Exclusions must be exact update entity IDs")
    if len(set(ids)) != len(ids) or not all(re.fullmatch(r"update\.[a-z0-9_]+", x) for x in ids):
        raise ValueError("Use unique update IDs. Only system and community accept a single *")
    for option in ("backup_sensor", "manager_sensor"):
        if not re.fullmatch(r"sensor\.[a-z0-9_]+", opts[option]):
            raise ValueError("Expected a sensor.* ID")
    if opts["core_policy"] not in ("patch", "stable", "disabled"):
        raise ValueError("Invalid Core policy")
    return ids


def request(path, data=None, timeout=30):
    # No redirects or environment proxy. Never forward the token to another host.
    conn = HTTPConnection("supervisor", timeout=timeout)
    try:
        headers = {"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"],
                   "Content-Type": "application/json"}
        conn.request("GET" if data is None else "POST", "/core/api/" + path,
                     None if data is None else json.dumps(data), headers)
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError(f"{path} returned HTTP {res.status}")
        raw = res.read()
        return json.loads(raw) if not path.startswith("services/") else None
    finally:
        conn.close()


def snapshot():
    states = {s["entity_id"]: s for s in request("states")
              if s["entity_id"].startswith(("update.", "sensor."))}
    stamp, system, hacs, market, backup = request("template", {"template": TEMPLATE})
    now = datetime.fromisoformat(stamp)
    if now.tzinfo is None:
        raise ValueError("Home Assistant time has no offset")
    return now, states, dict(system), set(hacs + market), set(backup)


def busy(attrs):
    value = attrs.get("in_progress")
    return value is not None and value is not False  # integer 0 is 0% progress


def core_allowed(old, new, policy):
    if policy == "disabled" or not all(re.fullmatch(r"\d{4}\.(?:[1-9]|1[0-2])\.\d+", v)
                                       for v in (old, new)):
        return False
    a, b = [tuple(map(int, v.split("."))) for v in (old, new)]
    return b > a and (policy == "stable" or a[:2] == b[:2])


def classify(entity, attrs, system, community, opts):
    if entity in system:
        slug = system[entity]
        if slug.endswith("_update_window") or slug == "update_window":
            return "self"
        if slug == "core":
            return "core"
        if entity == opts["core_entity"]:
            return "other"  # Misconfigured Core ID
        return "system"
    if attrs.get("device_class") == "firmware":
        return "firmware"
    if entity in community:
        return "community"
    return "other"


def in_window(now, opts):
    return (now.hour - opts["start_hour"]) % 24 < opts["window_hours"]


def stable_tag(version):
    # Opaque hashes and pre-release tags cannot be assumed stable.
    return bool(re.fullmatch(r"[vV]?[0-9]+(?:[.][0-9]+)*(?:[+][0-9A-Za-z.-]+)?", str(version)))


def plan(snap, opts, journal):
    now, states, system, community, backup = snap
    previous = journal.get("seen", {})
    seen, ready, report = {}, [], []
    blocked = False
    for entity in sorted(set(validate(opts)) | {x for x in states if x.startswith("update.")}):
        row = states.get(entity, {})
        a = row.get("attributes", {})
        group = classify(entity, a, system, community, opts)
        old, new = a.get("installed_version"), a.get("latest_version")
        choices = opts.get(group + "_entities", [])
        selected = group == "core" or entity in choices or (
            group in ("system", "community") and choices == ["*"])
        status = row.get("state", "missing")
        if busy(a):
            status, blocked = "in progress", True
        elif status == "on":
            if entity in opts["excluded_entities"]:
                status = "excluded"
            elif group == "self":
                status = "managed separately by Supervisor"
            elif not selected:
                status = "not selected or wrong group"
            elif not (a.get("supported_features", 0) & INSTALL):
                status = "no install action"
            elif not old or not new or old == new or a.get("skipped_version") == new:
                status = "unknown, unchanged or skipped version"
            elif group == "core" and not core_allowed(old, new, opts["core_policy"]):
                status = "outside Core policy"
            elif group == "community" and not stable_tag(new):
                status = "pre-release or unrecognized community version"
            elif journal.get("attempts", {}).get(entity) == [now.date().isoformat(), new]:
                status = "already attempted this version today"
            else:
                target = [group, old, new]
                first = previous.get(entity, {})
                since = first["since"] if first.get("target") == target else now.timestamp()
                since = min(since, now.timestamp())
                seen[entity] = {"target": target, "since": since}
                due = since + opts["delay_hours"] * 3600
                if now.timestamp() >= due:
                    ready.append((since, entity, group, old, new))
                    status = "eligible"
                else:
                    status = "waiting for delay"
        report.append(f"{group} {entity} {old} -> {new} [{status}]")
    journal["seen"] = seen
    reason = "another update is running" if blocked else ""
    manager, last = opts["manager_sensor"], opts["backup_sensor"]
    if not {manager, last} <= backup or manager not in states or last not in states:
        reason = "check backup sensor IDs and integration"
    elif states[manager]["state"] != "idle":
        reason = "backup manager is not idle"
    stamp = states.get(last, {}).get("state")
    age = None
    if stamp == "unknown":
        age = float("inf")
    elif stamp:
        try:
            age = (now - datetime.fromisoformat(stamp)).total_seconds()
        except (ValueError, TypeError):
            pass
    if (age is None or age < 0) and not reason:
        reason = "backup timestamp unavailable or invalid"
    # A staged OS upgrade may wait for a manual reboot. Run it last.
    ready.sort(key=lambda item: (system.get(item[1]) == "OS", item[0], item[1]))
    return ready, report, reason, age is not None and age <= opts["backup_age_hours"] * 3600


def save(journal):
    tmp = DATA / "journal.tmp"
    with tmp.open("w") as f:
        json.dump(journal, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(DATA / "journal.json")
    fd = os.open(DATA, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def notify(message):
    LOG.info("%s", message)
    try:
        request("services/persistent_notification/create",
                {"title": "Update Window", "message": message,
                 "notification_id": "update_window_status"})
    except Exception as exc:
        LOG.warning("Notification unavailable (%s)", exc)


def reconcile(snap, opts, journal, blocked):
    pending = journal["pending"]
    entity = pending["entity"]
    attrs = snap[1].get(entity, {}).get("attributes", {})
    confirmed = (snap[1].get(entity, {}).get("state") in ("on", "off")
                 and attrs.get("installed_version") == pending["new"] and not busy(attrs))
    if confirmed or opts["acknowledge"] > pending["ack"]:
        restart = (confirmed and pending["group"] == "community"
                   and opts["restart_after_community"] and entity not in opts["excluded_entities"]
                   and in_window(snap[0], opts))
        if restart and blocked:
            return
        if pending.get("restart_uncertain") and opts["acknowledge"] <= pending["ack"]:
            return
        if restart and opts["acknowledge"] <= pending["ack"]:
            pending["restart_uncertain"] = True
            save(journal)
            LOG.info("Requesting Core restart after %s", entity)
            try:
                request("services/homeassistant/restart", {}, timeout=120)
            except Exception:
                LOG.error("Check Core restart after %s and acknowledge before resuming", entity)
                raise
        del journal["pending"]
        save(journal)
        result = "reports the requested version" if confirmed else "was acknowledged manually"
        hint = ""
        if restart and opts["acknowledge"] <= pending["ack"]:
            hint = " Core restart requested."
        elif confirmed and pending["group"] == "community":
            hint = " Restart Core if required to load the new code."
        elif confirmed and pending["group"] == "system":
            hint = " Check Settings for any pending reboot."
        notify(f"{entity} {result} ({pending['new']}).{hint}")
    elif not pending.get("warned") and snap[0].timestamp() - pending["start"] >= 1800:
        notify(f"Paused. {entity} has not confirmed {pending['new']}. Check installation, "
               "power and any required restart. No further updates until confirmed or acknowledged.")
        pending["warned"] = True
        save(journal)


def tick(opts, journal, previous_report=None):
    snap = snapshot()
    now = snap[0]
    day = now.date().isoformat()
    ready, report, reason, fresh = plan(snap, opts, journal)
    blocked = bool(reason)
    if journal.get("pending"):
        if journal["pending"].get("restart_uncertain"):
            reason = "verify Core restart, then acknowledge " + journal["pending"]["entity"]
        else:
            reason = "awaiting confirmation for " + journal["pending"]["entity"]
    elif not fresh and not reason:
        report.append("Backup needed before installing")
    if reason:
        report.append("Paused: " + reason)
    if ready and not in_window(now, opts):
        report.append("Outside maintenance window")
    if report != previous_report:
        LOG.info("%s, maintenance starts at %02d:00 local for %d hour(s)\n%s",
                 "Preview" if opts["preview"] else "Live", opts["start_hour"], opts["window_hours"], "\n".join(report))
    if opts["preview"] is not False:
        return report
    if journal.get("pending"):
        reconcile(snap, opts, journal, blocked)
        return report
    if reason or not ready or not in_window(now, opts):
        return report
    if not fresh:
        if journal.get("backup_day", "") < day:
            journal["backup_day"] = day
            save(journal)
            notify("Requesting an automatic backup. Installation waits for a successful backup.")
            try:
                request("services/backup/create_automatic", {}, timeout=1800)
            except Exception:
                notify("Backup request failed or timed out. Check Settings → System → Backups. "
                       "A successful backup is required before installation.")
                raise
        return report

    # Read again before committing. Never carry a stale selection through a backup.
    candidate = ready[0]
    check = snapshot()
    ready, _, reason, fresh = plan(check, opts, journal)
    if (reason or not fresh or candidate not in ready or not in_window(check[0], opts)
            or check[0].date() != now.date()):
        return report
    _, entity, group, old, new = candidate
    journal["attempts"] = {key: item for key, item in journal.get("attempts", {}).items()
                           if item[0] == day}
    journal["attempts"][entity] = [day, new]
    journal["pending"] = dict(entity=entity, group=group, new=new, start=check[0].timestamp(),
                              ack=opts["acknowledge"])
    save(journal)  # Write before the POST. A restart or timeout must never cause a replay.
    LOG.info("Requesting %s %s -> %s", entity, old, new)
    try:
        payload = {"entity_id": entity}
        if group == "core" and check[1][entity]["attributes"]["supported_features"] & SPECIFIC_VERSION:
            payload["version"] = new
        request("services/update/install", payload, timeout=7200)
    except Exception:
        notify(f"Could not confirm install request for {entity} {new}. Automatic updates paused.")
        raise
    return report


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    opts = json.loads((DATA / "options.json").read_text())
    validate(opts)
    path = DATA / "journal.json"
    journal = json.loads(path.read_text()) if path.exists() else {}
    previous = None
    while True:
        before = json.dumps(journal)
        try:
            previous = tick(opts, journal, previous)
        except Exception as exc:
            LOG.error("Check failed: %s (%s)", type(exc).__name__, exc)
        if before != json.dumps(journal):
            save(journal)
        # Check promptly while a queue drains, including after a Core restart.
        active = journal.get("pending") or (
            previous and "Outside maintenance window" not in previous
            and any("[eligible]" in line for line in previous))
        time.sleep(30 if active and not opts["preview"] else 300)


if __name__ == "__main__":
    main()
