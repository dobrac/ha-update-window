"""One update at a time through the local Home Assistant Core API."""
import json
import logging
import os
import re
import time
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Full, Queue
from threading import Lock, Thread
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, HTTPException
from urllib.request import HTTPRedirectHandler, Request, build_opener
from pathlib import Path

from websockets.sync.client import connect

DATA = Path("/data")
LOG = logging.getLogger("update_window")
TEMPLATE = """{% set ns = namespace(system=[]) %}
{% for entity in integration_entities('hassio') if entity.startswith('update.') %}
  {% for domain, slug in device_attr(entity, 'identifiers') or [] if domain == 'hassio' %}
    {% set ns.system = ns.system + [[entity, slug]] %}
  {% else %}
    {% set ns.system = ns.system + [[entity, '']] %}
  {% endfor %}
{% endfor %}
{{ [now().isoformat(), ns.system,
integration_entities('hacs') | list, integration_entities('marketplace') | list,
integration_entities('backup') | list] | to_json }}"""
GROUPS = ("system", "community", "firmware", "other")
INSTALL = 1  # UpdateEntityFeature.INSTALL
SPECIFIC_VERSION = 2


def selection(opts, group):
    # Existing saved options may predate the Other group.
    if group == "other":
        return opts.get("other_entities", ["*"])
    return opts[group + "_entities"]


def validate(opts):
    ids = [opts["core_entity"]]
    for group in GROUPS:
        items = selection(opts, group)
        if not isinstance(items, list):
            raise ValueError(f"{group} must be a list")
        if group != "firmware" and items == ["*"]:
            continue
        ids.extend(items)
    excluded = opts["excluded_entities"]
    if not isinstance(excluded, list) or not all(re.fullmatch(r"update\.[a-z0-9_]+", x) for x in excluded):
        raise ValueError("Exclusions must be exact update entity IDs")
    if len(set(ids)) != len(ids) or not all(re.fullmatch(r"update\.[a-z0-9_]+", x) for x in ids):
        raise ValueError("Use unique update IDs. System, community and other accept a single *")
    for option in ("backup_sensor", "manager_sensor"):
        if not re.fullmatch(r"sensor\.[a-z0-9_]+", opts[option]):
            raise ValueError("Expected a sensor.* ID")
    if opts["core_policy"] not in ("patch", "stable", "disabled"):
        raise ValueError("Invalid Core policy")
    if opts.get("unknown_release", "observe") not in ("observe", "hold", "immediate"):
        raise ValueError("Invalid unknown release policy")
    devices = opts.get("mobile_notify", [])
    if not isinstance(devices, list) or not all(
            isinstance(x, str) and re.fullmatch(r"notify[.]mobile_app_[a-z0-9_]+", x) for x in devices):
        raise ValueError("Use notify.mobile_app_* actions for mobile notifications")
    if opts.get("notification_level", "progress") not in ("progress", "summary", "problems"):
        raise ValueError("Invalid notification level")
    return ids


def marketplace(*, accept=False):
    """Use the same Supervisor identity as update.install. Reads never give consent."""
    with connect("ws://supervisor/core/websocket", proxy=None, open_timeout=6,
                 close_timeout=2, compression=None) as ws:
        def receive():
            return json.loads(ws.recv(timeout=6))

        if receive().get("type") != "auth_required":
            raise RuntimeError("Unexpected Core handshake")
        ws.send(json.dumps({"type": "auth", "access_token": os.environ["SUPERVISOR_TOKEN"]}))
        if receive().get("type") != "auth_ok":
            raise RuntimeError("Core WebSocket authorization failed")

        def call(number, action):
            ws.send(json.dumps({"id": number, "type": action}))
            response = receive()
            if response.get("id") != number or response.get("type") != "result":
                raise RuntimeError("Unexpected Marketplace response")
            if response.get("success") is not True:
                if action == "marketplace/info" and response.get("error", {}).get("code") in (
                        "unknown_command", "not_loaded"):
                    return None
                raise RuntimeError("Marketplace command failed")
            return response.get("result")

        info = call(1, "marketplace/info")
        if info is None:
            return None
        if accept and info.get("warning_accepted") is False:
            call(2, "marketplace/warning/accept")
            info = call(3, "marketplace/info")
        if not isinstance(info, dict) or type(info.get("warning_accepted")) is not bool:
            raise RuntimeError("Missing Marketplace warning status")
        return info["warning_accepted"]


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
            # Never log arbitrary error bodies, which may contain secrets.
            hint = ""
            if path == "services/update/install":
                try:
                    message = json.loads(res.read(8192)).get("message", "")
                    if isinstance(message, str) and "open the marketplace and read the warning" in message.lower():
                        hint = ". Marketplace warning not accepted. Open Update Window's Web UI."
                except (ValueError, AttributeError, OSError):
                    pass
            raise RuntimeError(f"{path} returned HTTP {res.status}{hint}")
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
    offered = [entity for entity in market if entity.startswith("update.")
               and states.get(entity, {}).get("state") == "on"]
    if offered:
        try:
            accepted = marketplace()
        except Exception as exc:
            LOG.warning("Marketplace check unavailable (%s)", type(exc).__name__)
            accepted = None
        for entity in offered:
            states[entity]["marketplace_accepted"] = accepted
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
        if not slug:
            return "unresolved"
        if slug.endswith("_update_window") or slug == "update_window":
            return "self"
        if slug == "core":
            return "core"
        if entity == opts["core_entity"]:
            return "unresolved"  # Misconfigured Core ID
        return "system"
    # Missing Supervisor metadata must never turn Core or this app into Other.
    if entity in (opts["core_entity"], "update.home_assistant_core_update", "update.update_window_update"):
        return "unresolved"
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


def auto_accept(opts):
    # Older saved configurations may omit the new default.
    return opts.get("auto_accept_marketplace_warning", True) is True


def marketplace_hold(row, opts, journal, now):
    accepted = row.get("marketplace_accepted", True)
    if accepted is None:
        return "Marketplace check unavailable"
    if accepted is False:
        if not auto_accept(opts):
            return "Marketplace warning required. Open Update Window Web UI"
        if now.timestamp() < journal.get("marketplace_retry_after", 0):
            return "Marketplace approval could not be verified. Retrying later"
    return ""


# The release time belongs to the offered version, never to the entity state.
REPOS = {"core": "home-assistant/core", "OS": "home-assistant/operating-system",
         "supervisor": "home-assistant/supervisor"}
RELEASE_URL = re.compile(
    r"https://github[.]com/([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)/releases/tag/"
    r"([a-zA-Z0-9][a-zA-Z0-9_.+-]*)/?(?:[?#].*)?")
_release_cache = {}
_release_lock = Lock()


def publication_time(value):
    """Only trust absolute timestamps, never a date or an ambiguous local time."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo and dt.year >= 1970:
            return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def github_release(slug, attrs):
    version = str(attrs["latest_version"])
    if slug in REPOS:
        if re.fullmatch(r"[0-9]+(?:[.][0-9]+)+", version):
            return REPOS[slug], version
        return None
    match = RELEASE_URL.fullmatch(str(attrs.get("release_url")))
    if match and match[2].removeprefix("v") == version.removeprefix("v"):
        return match.groups()
    return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github_published(repo, tag, deadline):
    """Read public metadata without following redirects or sending HA credentials."""
    key = repo, tag
    with _release_lock:
        now = time.monotonic()
        expires, stamp = _release_cache.get(key, (0, None))
        if now < expires:
            return stamp
        if now >= deadline:
            return None
        # Reserve the lookup across concurrent panel reviews and scheduler ticks.
        _release_cache[key] = (now + 1800, None)
    req = Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                  headers={"User-Agent": "HA-Update-Window", "Accept": "application/vnd.github+json"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=4) as response:
            release = json.loads(response.read(2_000_000))
        if not isinstance(release, dict) or release.get("draft") or release.get("tag_name") != tag:
            return None
        stamp = publication_time(release.get("published_at"))
        if stamp is not None:
            with _release_lock:
                _release_cache[key] = (now + 86400, stamp)
        return stamp
    except (OSError, HTTPException, ValueError):
        return None


def release_clock(attrs, slug, first, now, lookup_deadline):
    for field in ("latest_version_published_at", "release_datetime", "release_date", "published_at"):
        stamp = publication_time(attrs.get(field))
        if stamp is not None:
            return stamp, field
    if first.get("published") is not None:
        return first["published"], first["source"]
    if lookup_deadline and (key := github_release(slug, attrs)):
        stamp = github_published(*key, lookup_deadline)
        if stamp is not None:
            return stamp, "GitHub"
    return min(first.get("since", now), now), "observation"


def plan(snap, opts, journal, *, skip_delay=False):
    now, states, system, community, backup = snap
    previous = journal.get("seen", {})
    deadline = time.monotonic() + 4 if opts["delay_hours"] and not skip_delay else None
    seen, ready, report = {}, [], []
    blocked = False
    for entity in sorted(set(validate(opts)) | {x for x in states if x.startswith("update.")}):
        row = states.get(entity, {})
        a = row.get("attributes", {})
        group = classify(entity, a, system, community, opts)
        old, new = a.get("installed_version"), a.get("latest_version")
        choices = selection(opts, group) if group in GROUPS else []
        selected = group == "core" or entity in choices or choices == ["*"]
        status = row.get("state", "missing")
        if busy(a):
            status, blocked = "in progress", True
        elif status == "on":
            if entity in opts["excluded_entities"]:
                status = "excluded"
            elif group == "self":
                status = "managed separately by Supervisor"
            elif group == "unresolved":
                status = "check Supervisor identifiers and configured Core ID"
            elif not selected:
                status = "not selected or wrong group"
            elif not ((a.get("supported_features") or 0) & INSTALL):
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
                if first.get("target") != target:
                    first = {}
                since, source = release_clock(a, system.get(entity), first, now.timestamp(), deadline)
                due = since + opts["delay_hours"] * 3600
                if source == "observation" and opts["delay_hours"]:
                    policy = opts.get("unknown_release", "observe")
                    if policy == "hold":
                        due = None
                    elif policy == "immediate":
                        due = since
                seen[entity] = dict(target=target, since=since, source=source, due=due,
                                    published=since if source != "observation" else None)
                if hold := marketplace_hold(row, opts, journal, now):
                    status = hold
                elif skip_delay or (due is not None and now.timestamp() >= due):
                    ready.append((since, entity, group, old, new))
                    status = "eligible"
                else:
                    status = "waiting for release timestamp" if due is None else "waiting for delay"
        detail = ""
        if entity in seen and deadline and seen[entity]["due"] is not None:
            until = datetime.fromtimestamp(seen[entity]["due"], timezone.utc)
            detail = f" delay ends {until.isoformat()} ({seen[entity]['source']})"
        report.append(f"{group} {entity} {old} -> {new} [{status}]{detail}")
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
    # Let the Core upgrade load all eligible community changes in one startup.
    last_community = max((i for i, row in enumerate(ready) if row[2] == "community"), default=-1)
    if last_community > 0:
        prefix = ready[:last_community + 1]
        ready[:last_community + 1] = sorted(prefix, key=lambda row: row[2] == "core")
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


def notification_text(value):
    # Home Assistant renders Markdown. Keep provider text on one line.
    value = " ".join(str(value).split())[:100]
    return value.translate(str.maketrans({"<": "‹", ">": "›", "[": "(", "]": ")",
                                         "*": "∗", "`": "’", "!": "！"}))


def notify(opts, title, message, *, topic="status", push=False):
    if opts["preview"]:
        return
    level = opts.get("notification_level", "progress")
    if topic in ("status", "backup_progress") and (
            level == "problems" or (level == "summary" and not push)):
        return
    title = f"Update Window · {title}"
    LOG.info("%s — %s", title, message)
    try:
        request("services/persistent_notification/create",
                {"title": title, "message": message, "notification_id": "update_window_" + topic},
                timeout=5)
    except Exception as exc:
        LOG.warning("Home Assistant notification unavailable (%s)", type(exc).__name__)
    if not push:
        return
    for service in dict.fromkeys(opts.get("mobile_notify", [])):
        try:
            request("services/notify/" + service.removeprefix("notify."),
                    {"title": title, "message": message.replace("**", "")[:850]}, timeout=5)
        except Exception as exc:
            LOG.warning("Mobile notification unavailable (%s)", type(exc).__name__)


def alert(opts, journal, topic, title, message):
    # Keep problems visible independently of the rolling batch summary.
    alerts = journal.setdefault("alerts", {})
    if alerts.get(topic) == title:
        return
    notify(opts, title, message, topic=topic, push=topic not in alerts)
    alerts[topic] = title


def resolve(journal, topic):
    if topic not in journal.get("alerts", {}):
        return
    try:
        request("services/persistent_notification/dismiss",
                {"notification_id": "update_window_" + topic}, timeout=5)
        del journal["alerts"][topic]
    except Exception as exc:
        LOG.warning("Could not clear %s alert (%s)", topic, type(exc).__name__)


def summary(opts, batch, title, detail="", *, final=False):
    lines = []
    if batch:
        kind = "Manual" if "skip" in batch else "Scheduled"
        count = f"{batch['confirmed']} of {batch['total']} confirmed ({percent(batch)}%)"
        lines.append(f"**{kind} run · {count}**")
        changes = batch.get("changes", [])
        if changes:
            lines.append("\n".join("- " + item for item in changes[-12:]))
            if len(changes) > 12:
                lines.append(f"{len(changes) - 12} earlier changes are in the app log.")
        if batch.get("core_loaded"):
            lines.append("The Core upgrade loaded the community updates.")
        if batch.get("check_reboot"):
            lines.append("Check Settings → System for a pending host reboot.")
        if batch.get("manual_restart"):
            lines.append("Restart Core if needed to load community changes.")
    if detail:
        lines.insert(1, detail)
    notify(opts, title, "\n\n".join(lines), push=final)


def manual_open(now, journal):
    run = journal.get("manual")
    return bool(run and run["start"] <= now.timestamp() < run["end"])


def percent(run):
    # Round down so an unconfirmed update never displays as a finished queue.
    return run["confirmed"] * 100 // run["total"]


def finish_run(journal, message):
    run = journal.pop("manual", None)
    if run:
        journal["last_run"] = f"{message} {run['confirmed']} of {run['total']} confirmed ({percent(run)}%)."
    else:
        journal["last_run"] = message
    LOG.info("%s", journal["last_run"])


def targets(ready):
    # Freeze entity, group and both versions. Never substitute a newer release.
    return [list(row[1:]) for row in ready]


def start_run(snap, opts, journal, command):
    if journal.get("manual") or journal.get("pending") or waiting_for_core(journal) or opts["preview"] is not False:
        LOG.warning("Manual request rejected while busy or in preview")
        return False
    if time.monotonic() >= command["expires"]:
        finish_run(journal, "Review expired. Test the queue again.")
        return False
    ready, _, reason, fresh = plan(snap, opts, journal, skip_delay=command["skip"])
    if reason or not ready or targets(ready) != command["targets"]:
        finish_run(journal, "Run not started. " + (reason or "Updates changed. Review again."))
        return False
    if not fresh and journal.get("backup_day", "") >= snap[0].date().isoformat():
        finish_run(journal, "Run not started. Check today's backup and try again.")
        return False
    start = snap[0].timestamp()
    journal.pop("scheduled", None)
    journal["manual"] = dict(start=start, end=start + opts["window_hours"] * 3600,
                             skip=command["skip"], remaining=targets(ready),
                             total=len(ready), confirmed=0)
    save(journal)
    LOG.info("Manual workflow started for %d updates, skip delay: %s", len(ready), command["skip"])
    return True


# Core exposes its lifecycle state in /api/config. The optional Uptime
# integration gives its start time. Without it, use the oldest in-memory
# state change across the entire instance as a conservative fallback.
STARTUP_TEMPLATE = """{% set up = integration_entities('uptime') | select('match', '^sensor[.]') | list %}
{% if up and has_value(up[0]) %}
  {{ ['uptime', as_timestamp(states(up[0]), none)] | to_json }}
{% else %}
  {% set oldest = states | map(attribute='last_changed') | min %}
  {{ ['states', as_timestamp(oldest, none) if oldest is defined else none,
      states | count, states | map(attribute='domain') | unique | list | count] | to_json }}
{% endif %}"""


def core_ready(config):
    return (config.get("state") == "RUNNING" and not config.get("safe_mode")
            and not config.get("recovery_mode"))


def core_restarted(after):
    """Return None while Core isn't healthy enough to make a decision."""
    config = request("config")
    if not core_ready(config):
        return None
    source, timestamp, *counts = request("template", {"template": STARTUP_TEMPLATE})
    if source not in ("uptime", "states") or type(timestamp) not in (int, float):
        return None
    if source == "states" and (len(counts) != 2 or counts[0] < 5 or counts[1] < 3):
        return None
    return timestamp > after


def waiting_for_core(journal):
    return "requested" in journal.get("restart", {}) or bool(
        journal.get("pending", {}).get("restart_uncertain"))


def restart_batch(snap, opts, journal, blocked):
    """Durably record a single request. A dropped connection never replays it."""
    restart = journal["restart"]
    now = snap[0]
    sent = "requested" in restart
    if not sent and (blocked or not (manual_open(now, journal) or in_window(now, opts))):
        return False
    result = core_restarted(restart.get("requested", restart["since"]))
    if result is True:
        LOG.info("Core is running after the integration updates")
        del journal["restart"]
        return True
    if sent:
        if now.timestamp() - restart["requested"] >= 600 and not restart.get("warned"):
            restart["warned"] = True
            save(journal)
            alert(opts, journal, "restart", "Core startup unconfirmed",
                  "No fresh startup detected after 10 minutes. Check Settings → System → Logs → "
                  "Home Assistant Core. Restart Core if needed. The queue resumes automatically.")
        return False
    if result is None:
        LOG.warning("Waiting for Core health and startup information before restarting")
        return False
    restart["requested"] = now.timestamp()
    save(journal)
    LOG.info("Requesting one Core restart after the update queue")
    try:
        request("services/homeassistant/restart", {}, timeout=120)
    except Exception as exc:
        LOG.info("Restart response interrupted (%s). Checking Core startup automatically.",
                 type(exc).__name__)
    return False


def reconcile(snap, opts, journal, ready):
    pending = journal["pending"]
    entity = pending["entity"]
    attrs = snap[1].get(entity, {}).get("attributes", {})
    confirmed = (snap[1].get(entity, {}).get("state") in ("on", "off")
                 and attrs.get("installed_version") == pending["new"] and not busy(attrs))
    if confirmed or opts["acknowledge"] > pending["ack"]:
        if confirmed and pending["group"] == "community":
            if pending.get("restart_uncertain"):
                # 0.3.x persisted this before calling restart. Never send it twice.
                journal["restart"] = dict(since=pending["start"], requested=pending["start"])
            elif opts["restart_after_community"] and entity not in opts["excluded_entities"]:
                journal["restart"] = dict(since=pending["start"])
        batch = journal.get("manual") or journal.get("scheduled")
        if confirmed and pending["group"] == "core" and journal.get("restart"):
            config = request("config")
            if not core_ready(config) or config.get("version") != pending["new"]:
                return
            # This Core upgrade already loaded the preceding integration updates.
            del journal["restart"]
            if batch:
                batch["core_loaded"] = True
        name = pending.get("name", entity)
        version = notification_text(pending["new"])
        change = f"{name} · {notification_text(pending.get('old', '?'))} → {version}"
        if confirmed and batch:
            batch.setdefault("changes", []).append(change)
            if pending.get("os"):
                batch["check_reboot"] = True
            if pending["group"] == "community" and not opts["restart_after_community"]:
                batch["manual_restart"] = True
        del journal["pending"]
        if scheduled := journal.get("scheduled"):
            if confirmed:
                scheduled["confirmed"] += 1
                if ready:
                    scheduled["remaining"] = targets(ready)
                    scheduled["total"] = scheduled["confirmed"] + len(ready)
            else:
                journal.pop("scheduled")
        if run := journal.get("manual"):
            if not confirmed:
                finish_run(journal, "Run stopped after manual acknowledgement.")
            else:
                run["confirmed"] += 1
                if not run["remaining"] and not journal.get("restart"):
                    finish_run(journal, "Run complete.")
        save(journal)
        resolve(journal, "install")
        if not confirmed:
            summary(opts, batch, "Manually acknowledged",
                    f"{name} · {version} was not verified. Check the installed version.", final=True)
        elif not batch:
            notify(opts, "Update confirmed", change)
        elif batch["confirmed"] == batch["total"] and not journal.get("restart"):
            summary(opts, batch, "Updates complete", final=True)
        elif journal.get("restart") and not batch["remaining"]:
            summary(opts, batch, "Core restart pending",
                    "Waiting for Core to load the changes. Verification is automatic.")
        else:
            summary(opts, batch, "Updates in progress", "Checking the remaining updates.")
    elif not pending.get("warned") and snap[0].timestamp() - pending["start"] >= 1800:
        alert(opts, journal, "install", "Update still unconfirmed",
              f"{pending.get('name', entity)} · {notification_text(pending['new'])} "
              "has been pending for at least 30 minutes. Check Settings → System → Updates "
              "and the device. The queue resumes when the version is confirmed.")
        pending["warned"] = True
        save(journal)


def recoverable(pending):
    # 0.3.0 did not store the failure reason. Require manual log verification.
    return (pending.get("group") == "community" and not pending.get("restart_uncertain")
            and (not pending.get("preflight") or "Marketplace warning not accepted" in pending.get("issue", "")))


def clear_rejection(snap, journal, command, opts):
    """Release only a user-verified refusal, including a 0.3.0 journal entry."""
    pending = journal.get("pending", {})
    entity = pending.get("entity")
    row = snap[1].get(entity, {})
    attrs = row.get("attributes", {})
    if (not recoverable(pending)
            or pending.get("start") != command["start"] or entity != command["entity"]
            or row.get("marketplace_accepted") is None or row.get("state") != "on"
            or (row["marketplace_accepted"] is not True and not auto_accept(opts))
            or busy(attrs) or not attrs.get("installed_version")
            or attrs["installed_version"] == pending["new"]):
        LOG.warning("Could not clear rejection. Verify Marketplace, progress and version.")
        return
    attempts = journal.get("attempts", {})
    if attempts.get(entity, [None, None])[1] == pending["new"]:
        del attempts[entity]
    del journal["pending"]
    journal.pop("scheduled", None)
    finish_run(journal, f"Cleared rejected request for {entity}. Review the queue to run again.")
    save(journal)
    resolve(journal, "install")
    notify(opts, "Request cleared", journal["last_run"])


def scheduled_progress(journal, now, opts, ready, blocker):
    """Display only. Scheduled updates still follow the latest eligible offers."""
    batch = journal.get("scheduled")
    if not batch or journal.get("pending"):
        return
    if not ready and not journal.get("restart"):
        if batch["confirmed"] == batch["total"]:
            journal["last_run"] = (f"Scheduled updates complete. {batch['confirmed']} of "
                                   f"{batch['total']} confirmed (100%).")
        else:
            summary(opts, batch, "Scheduled run ended", "No further updates are eligible.", final=True)
        journal.pop("scheduled")
    elif not in_window(now, opts) and not waiting_for_core(journal):
        summary(opts, batch, "Maintenance window closed",
                "Remaining work will be checked in the next window.", final=True)
        journal.pop("scheduled")
    else:
        batch["status"] = blocker or ("Checking updates." if ready else "Checking Core startup.")
        batch["remaining"] = targets(ready)
        if ready:
            batch["total"] = batch["confirmed"] + len(ready)


def tick(opts, journal, previous_report=None, command=None):
    if command == "stop":
        if stopped := journal.get("manual"):
            finish_run(journal, "Manual queue stopped. Any install in progress can finish.")
            save(journal)
            summary(opts, stopped, "Manual run stopped", "An active install can still finish.", final=True)
        return []
    snap = snapshot()
    if command and command.get("action") == "clear_rejection":
        if not opts["preview"]:
            clear_rejection(snap, journal, command, opts)
        return []
    now = snap[0]
    day = now.date().isoformat()
    if command and not start_run(snap, opts, journal, command):
        return []
    if journal.get("manual") and (opts["preview"] or not manual_open(now, journal)):
        expired = journal["manual"]
        finish_run(journal, "Manual window closed.")
        save(journal)
        summary(opts, expired, "Manual window closed", "Review remaining updates in the Web UI.", final=True)
        return []
    run = journal.get("manual")
    ready, report, reason, fresh = plan(snap, opts, journal, skip_delay=bool(run and run["skip"]))
    if run:
        ready = [row for row in ready if list(row[1:]) in run["remaining"]]
        report.append(f"Manual run: {run['confirmed']} of {run['total']} confirmed")
    blocker = reason
    if waiting_for_core(journal):
        reason = "waiting for Core to finish restarting"
    elif journal.get("pending"):
        reason = "awaiting confirmation for " + journal["pending"]["entity"]
    elif not fresh and not reason:
        report.append("Backup needed before installing")
    if reason:
        report.append("Paused: " + reason)
    if ready and not run and not in_window(now, opts):
        report.append("Outside maintenance window")
    if report != previous_report:
        LOG.info("%s, maintenance starts at %02d:00 local for %d hour(s)\n%s",
                 "Preview" if opts["preview"] else "Live", opts["start_hour"], opts["window_hours"], "\n".join(report))
    if opts["preview"] is not False:
        return report
    if fresh:
        resolve(journal, "backup_progress")
        resolve(journal, "backup")
    if "marketplace" in journal.get("alerts", {}) and any(
            row.get("marketplace_accepted") is True for row in snap[1].values()):
        resolve(journal, "marketplace")
    processed = bool(journal.get("pending"))
    if processed:
        reconcile(snap, opts, journal, ready)
        if journal.get("pending"):
            return report
        run = journal.get("manual")
    waiting = waiting_for_core(journal)
    if journal.get("restart") and not waiting and not opts["restart_after_community"]:
        del journal["restart"]
        if run and not run["remaining"]:
            finish_run(journal, "Run complete.")
            run = None
        save(journal)
    if not run:
        scheduled_progress(journal, now, opts, ready, blocker)
    if run and not ready and not waiting:
        # Keep the reviewed queue through temporary unavailability.
        if any(snap[1].get(item[0], {}).get("state") in (None, "unknown", "unavailable")
               for item in run["remaining"]):
            run["status"] = "Waiting for update entities to return."
            return report
    if journal.get("restart") and (waiting or not ready):
        if run and not waiting:
            run["status"] = blocker or "Checking whether Core needs a restart."
        batch = run or journal.get("scheduled")
        if not restart_batch(snap, opts, journal, blocker):
            return report
        if run and not run["remaining"]:
            finish_run(journal, "Run complete.")
        if not run:
            scheduled_progress(journal, now, opts, ready, blocker)
        save(journal)
        resolve(journal, "restart")
        complete = batch and batch["confirmed"] == batch["total"]
        summary(opts, batch, "Updates complete" if complete else "Core restart verified",
                "Core restarted and is running normally.", final=bool(complete))
        return report
    if processed:
        return report
    if run and not reason and not ready:
        finish_run(journal, "No approved versions remain eligible.")
        save(journal)
        summary(opts, run, "Run ended", "No remaining reviewed versions are eligible.", final=True)
        return report
    if run:
        run["status"] = reason or ("Checking updates." if fresh else "Waiting for a successful backup.")
    if reason or not ready or (not run and not in_window(now, opts)):
        return report
    if not fresh:
        if journal.get("backup_day", "") < day:
            journal["backup_day"] = day
            save(journal)
            if opts.get("notification_level", "progress") == "progress":
                notify(opts, "Waiting for backup",
                       f"{len(ready)} queued. Installation waits for a successful automatic backup.",
                       topic="backup_progress")
                journal.setdefault("alerts", {})["backup_progress"] = "Waiting for backup"
            try:
                request("services/backup/create_automatic", {}, timeout=1800)
            except Exception:
                resolve(journal, "backup_progress")
                alert(opts, journal, "backup", "Backup unconfirmed",
                      "The backup request failed or timed out. Check Settings → System → Backups. "
                      "Updates wait for a successful backup.")
                raise
        return report

    # Read again before committing. Never carry a stale selection through a backup.
    candidate = ready[0]
    _, entity, group, old, new = candidate

    def preflight():
        check = snapshot()
        offers, _, block, recent = plan(check, opts, journal, skip_delay=bool(run and run["skip"]))
        allowed = manual_open(check[0], journal) if run else in_window(check[0], opts)
        if block or not recent or candidate not in offers or not allowed or check[0].date() != now.date():
            return None
        return check

    check = preflight()
    if not check:
        return report
    # Authorization changes account state. Do this only for an actual install,
    # after selection, time, backup and concurrency checks have passed.
    if check[1][entity].get("marketplace_accepted") is False:
        if group != "community" or not auto_accept(opts):
            return report
        LOG.info("Requesting automatic Marketplace approval before %s", entity)
        try:
            verified = marketplace(accept=True) is True
        except Exception as exc:
            LOG.warning("Marketplace approval failed (%s)", type(exc).__name__)
            verified = False
        if not verified:
            journal["marketplace_retry_after"] = check[0].timestamp() + 900
            save(journal)
            alert(opts, journal, "marketplace", "Marketplace approval pending",
                  "Approval could not be verified. Marketplace updates are held for 15 minutes. "
                  "Review the warning in Settings → Marketplace. Other updates can continue.")
            return report
        journal.pop("marketplace_retry_after", None)
        check = preflight()
        if not check or check[1][entity].get("marketplace_accepted") is not True:
            return report
    journal["attempts"] = {key: item for key, item in journal.get("attempts", {}).items()
                           if item[0] == day}
    journal["attempts"][entity] = [day, new]
    if run:
        run["remaining"].remove(list(candidate[1:]))
        run["status"] = f"Waiting for {entity} to report {new}."
    else:
        window = (now - timedelta(hours=opts["start_hour"])).date().isoformat()
        batch = journal.get("scheduled", {})
        if batch.get("window") != window:
            batch = dict(window=window, confirmed=0)
        batch.update(total=batch["confirmed"] + len(ready), remaining=targets(ready[1:]))
        journal["scheduled"] = batch
    attrs = check[1][entity]["attributes"]
    name = notification_text(attrs.get("friendly_name") or attrs.get("title") or entity)
    journal["pending"] = dict(entity=entity, group=group, name=name, old=old, new=new,
                              os=check[2].get(entity) == "OS", preflight=True,
                              start=check[0].timestamp(), ack=opts["acknowledge"])
    save(journal)  # Write before the POST. A restart or timeout must never cause a replay.
    LOG.info("Requesting %s %s -> %s", entity, old, new)
    try:
        payload = {"entity_id": entity}
        if group == "core" and check[1][entity]["attributes"]["supported_features"] & SPECIFIC_VERSION:
            payload["version"] = new
        request("services/update/install", payload, timeout=7200)
    except Exception as exc:
        detail = str(exc) if type(exc) is RuntimeError and str(exc).startswith(
            "services/update/install returned HTTP ") else type(exc).__name__
        journal["pending"]["issue"] = detail
        save(journal)
        hint = ("Review Marketplace approval in Update Window → Open Web UI."
                if "Marketplace warning" in detail else
                "Check Settings → System → Updates and Core logs before retrying.")
        alert(opts, journal, "install", "Update paused",
              f"{name} · {notification_text(old)} → {notification_text(new)}\n\n"
              f"Install unconfirmed ({detail}). {hint} The queue resumes on confirmation.")
        raise
    return report


def load_journal():
    path = DATA / "journal.json"
    return json.loads(path.read_text()) if path.exists() else {}


def install_progress(entity):
    """Read one live update even while the scheduler is blocked on update.install."""
    try:
        row = request("states/" + entity, timeout=2)
        if not row or row.get("state") not in ("on", "off"):
            return False, None
        attrs = row.get("attributes", {})
        active = attrs.get("in_progress")
        # Older integrations put the percentage in in_progress, including zero.
        value = attrs.get("update_percentage") if active is True else active
        if type(value) in (int, float) and 0 <= value <= 100:
            return True, value
        return active is True, None
    except Exception:
        # A reboot or an unavailable entity must not break the rest of the panel.
        return False, None


class Panel:
    """Readers see atomic journal snapshots. Only the scheduler performs actions."""

    def __init__(self, opts):
        self.opts = opts
        self.commands = Queue(maxsize=1)
        self.lock = Lock()
        self.offers = {}
        self.csrf = secrets.token_urlsafe(32)
        self.processing = False

    def status(self, *, live=False):
        journal = load_journal()
        pending = journal.get("pending", {})
        run = journal.get("manual")
        batch = run or journal.get("scheduled")
        active, progress = False, None
        if live and pending and not waiting_for_core(journal):
            active, progress = install_progress(pending["entity"])
        return dict(run=run, pending=pending.get("entity"), last=journal.get("last_run"),
                    scheduled=journal.get("scheduled"), percent=percent(batch) if batch else None,
                    installing=active, install_percent=progress,
                    restarting=waiting_for_core(journal), restart_due=bool(journal.get("restart")),
                    restart_delayed=bool(journal.get("restart", {}).get("warned")),
                    issue=pending.get("issue"),
                    pending_start=pending.get("start"), recoverable=recoverable(pending),
                    target=pending.get("new"),
                    busy=self.processing or not self.commands.empty() or waiting_for_core(journal),
                    token=self.csrf,
                    preview=self.opts["preview"], auto_accept=auto_accept(self.opts),
                    delay=self.opts["delay_hours"],
                    hours=self.opts["window_hours"], restart=self.opts["restart_after_community"])

    def review(self, skip):
        snap = snapshot()
        journal = load_journal()
        ready, _, reason, fresh = plan(snap, self.opts, journal, skip_delay=skip)
        if journal.get("manual") or journal.get("pending") or waiting_for_core(journal):
            reason = "An update, restart or manual run is already active."
        if not reason and not fresh and journal.get("backup_day", "") >= snap[0].date().isoformat():
            reason = "Check today's backup before starting another run."
        held = sum(bool(marketplace_hold(snap[1][entity], self.opts, journal, snap[0]))
                   for entity in journal["seen"])
        needs_approval = any(snap[1][item[1]].get("marketplace_accepted") is False
                             for item in ready)
        delayed = len(journal["seen"]) - len(ready) - held
        offer = None
        if ready and not reason and self.opts["preview"] is False:
            with self.lock:
                now = time.monotonic()
                self.offers = {k: v for k, v in self.offers.items() if v[0] > now}
                if len(self.offers) >= 32:
                    self.offers.pop(next(iter(self.offers)))
                offer = secrets.token_urlsafe(24)
                self.offers[offer] = (now + 300, dict(skip=skip, targets=targets(ready)))
        timing = []
        if not skip and self.opts["delay_hours"]:
            for entity, item in journal["seen"].items():
                timing.append(dict(entity=entity, version=item["target"][2],
                                   published=item["published"], due=item["due"]))
        return dict(targets=targets(ready), reason=reason, fresh=fresh, delayed=delayed, timing=timing,
                    held=held, needs_approval=needs_approval, offer=offer)

    def submit(self, body):
        with self.lock:
            if not isinstance(body, dict) or body.get("token") != self.csrf:
                return False
            if body.get("action") == "clear_rejection":
                state = self.status()
                if (body.get("confirmed") is not True or state["preview"] or state["busy"]
                        or not state["recoverable"] or state["restarting"]
                        or state["pending_start"] != body.get("start")
                        or state["pending"] != body.get("entity")):
                    return False
                command = dict(action="clear_rejection", start=state["pending_start"],
                               entity=state["pending"])
            elif body.get("action") == "stop":
                if not load_journal().get("manual"):
                    return False
                command = "stop"
            else:
                key = body.get("offer")
                if body.get("action") != "run" or not isinstance(key, str):
                    return False
                expires, command = self.offers.pop(key, (0, None))
                if not command or expires <= time.monotonic() or self.processing:
                    return False
                command["expires"] = expires
                state = self.status()
                if state["preview"] or state["run"] or state["pending"] or state["restarting"]:
                    return False
            try:
                self.commands.put_nowait(command)
            except Full:
                return False
            self.offers.clear()
            return True


class Ingress(ThreadingHTTPServer):
    def verify_request(self, request, client_address):
        return client_address[0] == "172.30.32.2"


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="application/json"):
        payload = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            return self.reply(200, Path(__file__).with_name("panel.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/marketplace":
            try:
                return self.reply(200, {"accepted": marketplace()})
            except Exception:
                return self.reply(503, {"error": "Marketplace status unavailable. Reopen this page to retry."})
        if self.path == "/status":
            return self.reply(200, self.server.panel.status(live=True))
        if self.path in ("/review", "/review?skip=1"):
            try:
                result = self.server.panel.review(self.path.endswith("=1"))
            except Exception as exc:
                LOG.warning("Review failed: %s", exc)
                return self.reply(503, {"error": "Could not read Home Assistant. Try again shortly."})
            return self.reply(200, result)
        self.reply(404, {})

    def do_POST(self):
        if self.path != "/command" or self.headers.get("Content-Type") != "application/json":
            return self.reply(400, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError
            body = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError):
            return self.reply(400, {})
        if isinstance(body, dict) and body.get("action") == "accept_marketplace":
            if (self.server.panel.opts["preview"] or body.get("token") != self.server.panel.csrf
                    or body.get("confirmed") is not True):
                return self.reply(403, {"error": "Explicit Marketplace confirmation required."})
            try:
                accepted = marketplace(accept=True)
            except Exception:
                accepted = False
            if accepted is not True:
                return self.reply(503, {"error": "Approval could not be verified. Reopen this page to retry."})
            return self.reply(200, {"accepted": True})
        if not self.server.panel.submit(body):
            return self.reply(409, {"error": "Review expired or another run is active. Check again."})
        self.reply(202, {"accepted": True})


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    opts = json.loads((DATA / "options.json").read_text())
    validate(opts)
    journal = load_journal()
    panel = Panel(opts)
    server = Ingress(("0.0.0.0", 8099), Handler)
    server.panel = panel
    Thread(target=server.serve_forever, daemon=True).start()
    previous = command = None
    while True:
        before = json.dumps(journal)
        try:
            previous = tick(opts, journal, previous, command)
        except Exception as exc:
            if waiting_for_core(journal):
                LOG.info("Waiting for Core to return (%s)", type(exc).__name__)
            else:
                LOG.error("Check failed: %s (%s)", type(exc).__name__, exc)
            if command and not journal.get("manual"):
                finish_run(journal, "Run could not start. Check the app log.")
        if before != json.dumps(journal):
            save(journal)
        panel.processing = False
        # Check promptly while a queue drains, including after a Core restart.
        active = journal.get("pending") or (
            previous and "Outside maintenance window" not in previous
            and any("[eligible]" in line for line in previous))
        interval = 30 if active and not opts["preview"] else 300
        if journal.get("manual") or (waiting_for_core(journal) and not opts["preview"]):
            interval = 10
        try:
            command = panel.commands.get(timeout=interval)
            panel.processing = True
        except Empty:
            command = None


if __name__ == "__main__":
    main()
