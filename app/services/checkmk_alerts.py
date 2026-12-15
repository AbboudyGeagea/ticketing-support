"""Checkmk alerts -> tickets (POST /api/v1/alerts/checkmk).

The Checkmk notification script posts one JSON object per notification:

    {
      "source": "checkmk",
      "location": "Beirut office",
      "severity": "CRITICAL",
      "notification_type": "PROBLEM",
      "host": "ELIEGEB-N-8",
      "ip": "10.10.11.236",
      "service": "Filesystem C:/",
      "previous_state": "WARN",
      "message": "Used: 92.1% - 428 GiB of 487 GiB (warn/crit at 80.00%/90.00% used)",
      "time": "2026-12-14T13:05:10+02:00"
    }

parse_alert() is the only place that knows the payload's field names: when the
script sends different data, change it there.

Behaviour:
- PROBLEM: opens a ticket, or, while a ticket for the same host + service is
  still open, adds the alert to it and raises its priority if the alert is
  more severe. "service" is empty for a host alert (DOWN/UNREACHABLE).
- Anything else (RECOVERY, ACKNOWLEDGEMENT, DOWNTIME..., FLAPPING...): adds a
  note to the open ticket, or is ignored when there is none.
- Tickets are never closed or resolved from here: an agent closes them.

Hospital and product come from the monitored_servers mapping (hostname + IP,
see app/services/monitored_servers.py). A server that is not mapped is listed
there as unmapped, and its ticket goes to the hospital named by "location" or
CHECKMK_DEFAULT_HOSPITAL.
"""
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from flask import current_app
from sqlalchemy import func

from app.extensions import db
from app.models.hospital import Hospital
from app.models.monitored_server import MonitoredServer
from app.models.ticket import (
    PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_MEDIUM, PRIORITY_URGENT,
    Ticket, TicketHistory, TicketMessage,
)
from app.services import monitored_servers

log = logging.getLogger(__name__)

SOURCE = "checkmk"
SENDER_NAME = "Checkmk"
CLOSED_STATUSES = ("resolved", "closed")

# Checkmk state (long or short form) -> ticket priority.
SEVERITY_PRIORITY = {
    "CRITICAL": PRIORITY_HIGH, "CRIT": PRIORITY_HIGH,
    "DOWN": PRIORITY_HIGH, "UNREACHABLE": PRIORITY_HIGH, "UNREACH": PRIORITY_HIGH,
    "WARNING": PRIORITY_MEDIUM, "WARN": PRIORITY_MEDIUM,
    "UNKNOWN": PRIORITY_MEDIUM, "UNKN": PRIORITY_MEDIUM,
}
_PRIORITY_RANK = {PRIORITY_LOW: 0, PRIORITY_MEDIUM: 1, PRIORITY_HIGH: 2, PRIORITY_URGENT: 3}


class AlertError(ValueError):
    """The payload cannot be turned into an alert; .code is returned to the caller."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Alert:
    notification_type: str   # PROBLEM, RECOVERY, ACKNOWLEDGEMENT, ...
    severity: str            # CRITICAL, WARNING, OK, DOWN, ...
    host: str
    service: str             # "" for a host alert
    ip: str
    location: str
    previous_state: str
    message: str
    time: str                # as sent; shown in the ticket, not parsed

    @property
    def key(self) -> str:
        """Identifies the monitored object, so repeat alerts reach the same ticket.
        The IP is part of it: cloned servers at different clients share a hostname."""
        return f"{self.host.lower()}|{self.ip}|{self.service.lower()}"[:255]

    @property
    def is_problem(self) -> bool:
        return self.notification_type == "PROBLEM"


def _text(body: dict, field: str, length: int) -> str:
    value = body.get(field)
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)):
        raise AlertError(f"bad_{field}")
    return str(value).strip()[:length]


def parse_alert(body) -> Alert:
    if not isinstance(body, dict):
        raise AlertError("bad_request")
    alert = Alert(
        notification_type=_text(body, "notification_type", 50).upper(),
        severity=_text(body, "severity", 20).upper(),
        host=_text(body, "host", 200),
        service=_text(body, "service", 200),
        ip=_text(body, "ip", 64),
        location=_text(body, "location", 200),
        previous_state=_text(body, "previous_state", 20).upper(),
        message=_text(body, "message", 10000),
        time=_text(body, "time", 50),
    )
    if not alert.host:
        raise AlertError("missing_host")
    if not alert.notification_type:
        raise AlertError("missing_notification_type")
    return alert


def _find_hospital(location: str):
    """Hospital whose name matches the alert's location (case-insensitive), else
    the CHECKMK_DEFAULT_HOSPITAL one."""
    for name in (location, current_app.config.get("CHECKMK_DEFAULT_HOSPITAL", "")):
        name = (name or "").strip()
        if not name:
            continue
        hospital = (Hospital.query
                    .filter(func.lower(Hospital.name) == name.lower(), Hospital.active.is_(True))
                    .first())
        if hospital:
            return hospital
    return None


def _open_ticket(alert: Alert):
    return (Ticket.query
            .filter(Ticket.source == SOURCE, Ticket.alert_key == alert.key,
                    Ticket.status.notin_(CLOSED_STATUSES))
            .order_by(Ticket.id.desc())
            .first())


def _subject(alert: Alert) -> str:
    what = alert.service or "Host"
    return f"[Checkmk] {alert.host} - {what}"[:500]


def _body(alert: Alert) -> str:
    state = alert.severity or "?"
    if alert.previous_state:
        state += f" (was {alert.previous_state})"
    host = alert.host + (f" ({alert.ip})" if alert.ip else "")
    lines = [f"{alert.notification_type}: {state}"]
    if alert.service:
        lines.append(f"Service: {alert.service}")
    lines.append(f"Host: {host}")
    if alert.location:
        lines.append(f"Location: {alert.location}")
    if alert.time:
        lines.append(f"Time: {alert.time}")
    if alert.message:
        lines += ["", alert.message]
    return "\n".join(lines)


def _add_message(ticket: Ticket, alert: Alert) -> None:
    db.session.add(TicketMessage(
        ticket_id=ticket.id,
        sender_name=SENDER_NAME,
        body=_body(alert),
        is_internal=False,
    ))
    ticket.updated_at = datetime.utcnow()


def _raise_priority(ticket: Ticket, priority: str | None) -> None:
    """Escalate only: never lower a priority an agent (or an earlier alert) set."""
    if not priority or _PRIORITY_RANK.get(priority, 0) <= _PRIORITY_RANK.get(ticket.priority, 0):
        return
    db.session.add(TicketHistory(ticket_id=ticket.id, action="priority_change",
                                 old_value=ticket.priority, new_value=priority))
    ticket.priority = priority


def _create_ticket(alert: Alert, hospital_id: int, server: MonitoredServer | None) -> Ticket:
    ticket = Ticket(
        ref=uuid.uuid4().hex[:20],  # temporary unique value until the id is known
        hospital_id=hospital_id,
        product_id=server.product_id if server else None,
        rustdesk_peer_id=server.rustdesk_id if server else None,
        subject=_subject(alert),
        status="new",
        priority=SEVERITY_PRIORITY.get(alert.severity, PRIORITY_MEDIUM),
        source=SOURCE,
        alert_key=alert.key,
    )
    db.session.add(ticket)
    db.session.flush()
    ticket.ref = f"{ticket.id:04d}"
    _add_message(ticket, alert)

    try:
        from app.services.auto_assign import apply_auto_assignment
        apply_auto_assignment(ticket)
    except Exception:
        log.exception("Auto-assignment failed for %s", ticket.ref)
    try:
        from app.services.sla_service import apply_sla
        apply_sla(ticket)
    except Exception:
        log.exception("SLA apply failed for %s", ticket.ref)
    return ticket


def handle_alert(alert: Alert) -> tuple[str, Ticket | None]:
    """Apply one alert. Returns (result, ticket), result being created, updated,
    noted or ignored. Commits."""
    ticket = _open_ticket(alert)
    server = monitored_servers.find_mapped(alert.host, alert.ip)
    if server is not None:
        alert.location = ""   # one fixed text for all of Checkmk; the mapping knows the hospital
    monitored_servers.touch(server or monitored_servers.register_unmapped(alert.host, alert.ip))

    if not alert.is_problem:
        if ticket is None:
            db.session.commit()
            return "ignored", None
        _add_message(ticket, alert)
        db.session.commit()
        return "noted", ticket

    if ticket is not None:
        _add_message(ticket, alert)
        _raise_priority(ticket, SEVERITY_PRIORITY.get(alert.severity))
        db.session.commit()
        return "updated", ticket

    if server is not None:
        hospital_id = server.hospital_id
    else:
        hospital = _find_hospital(alert.location)
        if hospital is None:
            db.session.commit()  # keep the server listed as unmapped
            raise AlertError("unknown_location")
        hospital_id = hospital.id
    ticket = _create_ticket(alert, hospital_id, server)
    db.session.commit()

    try:
        from app.services.email_outbound import notify_agents_new_ticket
        notify_agents_new_ticket(ticket)
    except Exception:
        log.exception("New-ticket notification failed for %s", ticket.ref)
    return "created", ticket
