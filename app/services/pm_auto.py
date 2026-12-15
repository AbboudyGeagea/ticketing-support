"""Automatic PM checkups filled from Checkmk (`flask pm-auto`, run daily by cron).

For every hospital whose PM is due, a checkup is created, filled and e-mailed to the
agents. Each PM check names the Checkmk services it is judged by
(PMCheck.checkmk_services, a regular expression edited in Admin > PM Checks).
Checks that Checkmk cannot answer are left without a status: the checkup then stays a
draft, and an agent completes and submits it. With none left, it is submitted at once.

A check is never reported Normal without evidence:
- no Checkmk services configured or found: left for an agent;
- a mapped server that has no data for the check, or only old data: at least
  Needs attention;
- a hospital with none of its PM servers in Checkmk is left for a manual PM.
"""
import logging
import re
from types import SimpleNamespace

from app.extensions import db
from app.models.monitored_server import MonitoredServer
from app.models.pm import (
    DIRECTION_BELOW, FIELD_PERCENT, PM_ALERT, PM_ATTENTION, PM_NORMAL,
)
from app.models.shared_installation import SharedInstallation
from app.services import checkmk_api, pm_service

log = logging.getLogger(__name__)

_RANK = {PM_NORMAL: 0, PM_ATTENTION: 1, PM_ALERT: 2}
_STATE_STATUS = {0: PM_NORMAL, 1: PM_ATTENTION, 2: PM_ALERT, 3: PM_ATTENTION}
USED_PERCENT = "fs_used_percent"


def _worst(statuses):
    return max(statuses, key=_RANK.__getitem__)


def _servers(hospital, product):
    """Mapped servers of this product, including those of hospitals that share the installation."""
    hospital_ids = {hospital.id}
    for inst in SharedInstallation.query.filter(
            SharedInstallation.product_id == product.id,
            SharedInstallation.hospitals.any(id=hospital.id)):
        hospital_ids.update(h.id for h in inst.hospitals)
    return (MonitoredServer.query
            .filter(MonitoredServer.hospital_id.in_(hospital_ids),
                    MonitoredServer.product_id == product.id)
            .order_by(MonitoredServer.ip).all())


def _host_for(server, hosts):
    same_ip = [h for h in hosts if h.address == server.ip]
    for host in same_ip:
        if host.name.lower() == server.hostname:
            return host
    return same_ip[0] if len(same_ip) == 1 else None


def _label(server):
    return f"{server.hostname or server.description or 'server'} ({server.ip})"


def _threshold_status(field, value):
    def hit(limit):
        if limit is None:
            return False
        return value < limit if field.direction == DIRECTION_BELOW else value >= limit
    return PM_ALERT if hit(field.alert_threshold) else PM_ATTENTION if hit(field.attention_threshold) else PM_NORMAL


def evaluate(check, servers):
    """Judge one check over [(MonitoredServer, Host or None)].
    Returns (status, comment, {field id: reading}); status None = an agent must check it."""
    if not check.checkmk_services:
        return None, None, {}
    pattern = re.compile(check.checkmk_services, re.IGNORECASE)
    # Free-space style field: filled from the fullest disk, judged by the PM's own thresholds.
    free_field = next((f for f in check.fields
                       if f.field_type == FIELD_PERCENT and f.direction == DIRECTION_BELOW), None)

    statuses, lines, healthy, lowest, missing = [], [], 0, None, []
    for server, host in servers:
        services = [s for s in host.services if pattern.search(s.name)] if host else []
        if not services:
            missing.append(f"{_label(server)}: {'no matching service' if host else 'not in Checkmk'}")
            continue
        for service in sorted(services, key=lambda s: s.name):
            where = f"{_label(server)} {service.name}"
            if service.stale:
                statuses.append(PM_ATTENTION)
                lines.append(f"{where}: no current data")
            elif free_field and USED_PERCENT in service.metrics:
                free = round(100 - service.metrics[USED_PERCENT], 1)
                lowest = free if lowest is None else min(lowest, free)
                statuses.append(_threshold_status(free_field, free))
                lines.append(f"{where}: {free:g}% free")
            else:
                status = _STATE_STATUS.get(service.state, PM_ATTENTION)
                statuses.append(status)
                if status == PM_NORMAL:
                    healthy += 1
                else:
                    lines.append(f"{where}: {service.output[:200]}")
    if not statuses:
        return None, "Not found in Checkmk, check it manually.\n" + "\n".join(missing), {}
    if missing:
        statuses.append(PM_ATTENTION)
    if healthy:
        lines.append(f"{healthy} service(s) OK")
    readings = {free_field.id: f"{lowest:g}"} if lowest is not None else {}
    return _worst(statuses), "\n".join(lines + missing), readings


def _fill(checkup, hosts_by_product):
    for result in checkup.results:
        check = db.session.get(pm_service.PMCheck, result.check_id)
        result.status, result.comment, readings = evaluate(check, hosts_by_product[result.product_id])
        for reading in result.readings:
            reading.value = readings.get(reading.field_id)
    checkup.notes = "Storage, services and backups were read automatically from Checkmk where available."


def run(today, only=None, force=False, dry_run=False):
    """Returns [SimpleNamespace(hospital, outcome, checkup_id, lines)] for the hospitals
    that are due (or for `only`, a Hospital; `force` ignores the due date)."""
    rows, _ = pm_service.overview(today)
    rows = [r for r in pm_service.by_urgency(rows)
            if (only is None or r.hospital.id == only.id)
            and (force or r.days_left is None or r.days_left <= 0)]
    if not rows:
        return []
    hosts = checkmk_api.fetch_hosts()
    out = []
    for hospital, draft in [(r.hospital, r.draft) for r in rows]:
        done = SimpleNamespace(hospital=hospital.name, outcome="", checkup_id=None, lines=[])
        out.append(done)
        if draft:
            done.outcome = "skipped: an agent has an open draft"
            continue
        by_product = {p.id: [(s, _host_for(s, hosts)) for s in _servers(hospital, p)]
                      for p, _ in pm_service.hospital_plan(hospital)}
        if not any(host for servers in by_product.values() for _, host in servers):
            done.outcome = "skipped: none of its PM servers are in Checkmk"
            continue
        try:
            checkup = pm_service.create_checkup(hospital, today, None, commit=False)
            db.session.flush()
            _fill(checkup, by_product)
            done.lines = [
                f"{product.name} / {r.check_name}: {r.status_label}"
                + "".join(f" [{rd.label}: {rd.display}]" for rd in r.readings if rd.value)
                + (f" - {r.comment}" if r.comment else "").replace("\n", "; ")
                for product, results in pm_service.grouped_results(checkup) for r in results]
            if dry_run:
                db.session.rollback()
                done.outcome = "dry run"
                continue
            to_do = len(pm_service.missing_statuses(checkup))
            if to_do:
                db.session.commit()
                pm_service.clear_alert_cache()
            else:
                pm_service.submit_checkup(checkup, notify=False)
        except Exception:
            db.session.rollback()
            log.exception("Automatic PM failed for %s", done.hospital)
            done.outcome = "failed: see the log"
            continue
        done.outcome = f"draft, {to_do} check(s) left for an agent" if to_do else "submitted"
        done.checkup_id = checkup.id
        try:
            from app.services.email_outbound import notify_agents_pm_report
            notify_agents_pm_report(checkup)
        except Exception:
            log.exception("PM report email failed for checkup %s", checkup.id)
    return out
