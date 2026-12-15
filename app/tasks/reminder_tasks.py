import logging
from datetime import datetime
from app.celery_app import celery

logger = logging.getLogger(__name__)


@celery.task(name="app.tasks.reminder_tasks.send_task_reminders")
def send_task_reminders():
    from app.models.task import Task, TASK_DONE
    from app.extensions import db
    from app.services.email_outbound import send_task_reminder

    now = datetime.utcnow()
    due_tasks = Task.query.filter(
        Task.reminder_at <= now,
        Task.reminder_sent == False,
        Task.status != TASK_DONE,
    ).all()

    for task in due_tasks:
        try:
            send_task_reminder(task)
            task.reminder_sent = True
            db.session.commit()
            logger.info("Reminder sent for task %d", task.id)
        except Exception:
            logger.exception("Failed to send reminder for task %d", task.id)


CSAT_MAX_AGE_DAYS = 3  # after an outage, don't survey customers about long-closed tickets


@celery.task(name="app.tasks.reminder_tasks.send_csat_surveys")
def send_csat_surveys():
    from datetime import timedelta
    from app.models.ticket import Ticket
    from app.services.email_outbound import send_csat_survey

    now = datetime.utcnow()
    tickets = Ticket.query.filter(
        Ticket.status == "closed",
        Ticket.csat_sent == False,
        Ticket.closed_at <= now - timedelta(hours=24),
        Ticket.closed_at >= now - timedelta(days=CSAT_MAX_AGE_DAYS),
        Ticket.created_by.isnot(None),
    ).all()

    for ticket in tickets:
        try:
            send_csat_survey(ticket)
            logger.info("CSAT survey sent for ticket %s", ticket.ref)
        except Exception:
            logger.exception("Failed to send CSAT for ticket %s", ticket.ref)


@celery.task(name="app.tasks.reminder_tasks.check_sla_escalations")
def check_sla_escalations():
    """Mark tickets as SLA breached and notify assignees."""
    from app.models.ticket import Ticket
    from app.extensions import db

    now = datetime.utcnow()
    breached = Ticket.query.filter(
        Ticket.status.notin_(["closed", "resolved"]),
        Ticket.sla_breached == False,
        db.or_(
            db.and_(
                Ticket.sla_response_due.isnot(None),
                Ticket.sla_response_due < now,
                Ticket.first_response_at.is_(None),
            ),
            db.and_(
                Ticket.sla_resolve_due.isnot(None),
                Ticket.sla_resolve_due < now,
            ),
        ),
    ).all()

    for ticket in breached:
        ticket.sla_breached = True
        logger.info("SLA breached on ticket %s", ticket.ref)
        try:
            from app.services.email_outbound import notify_sla_breach
            notify_sla_breach(ticket)
        except Exception:
            pass

    if breached:
        db.session.commit()
        logger.info("Marked %d ticket(s) as SLA breached", len(breached))


AUTO_CLOSE_HOURS = 72


def auto_close_at(resolved_at):
    """When a ticket resolved at `resolved_at` (naive UTC) is auto-closed. 72h
    already carries a Friday resolution over the weekend to Monday."""
    from datetime import timedelta
    return resolved_at + timedelta(hours=AUTO_CLOSE_HOURS)


@celery.task(name="app.tasks.reminder_tasks.auto_close_resolved_tickets")
def auto_close_resolved_tickets():
    """Auto-close tickets the customer hasn't answered AUTO_CLOSE_HOURS after they
    were marked resolved, and tell the customer why."""
    from sqlalchemy import func
    from app.models.ticket import Ticket, TicketHistory
    from app.extensions import db

    resolved_tickets = Ticket.query.filter(Ticket.status == "resolved").all()
    if not resolved_tickets:
        return 0
    # Count from the moment it was (last) marked resolved, not from its last update:
    # an internal note or a reassignment must not push the auto-close back.
    resolved_at = dict(
        db.session.query(TicketHistory.ticket_id, func.max(TicketHistory.created_at))
        .filter(TicketHistory.ticket_id.in_([t.id for t in resolved_tickets]),
                TicketHistory.action == "status_change",
                TicketHistory.new_value == "resolved")
        .group_by(TicketHistory.ticket_id)
        .all()
    )
    now = datetime.utcnow()
    closed_count = 0

    for ticket in resolved_tickets:
        since = resolved_at.get(ticket.id) or ticket.updated_at
        if now >= auto_close_at(since):
            try:
                ticket.status = "closed"
                ticket.closed_at = now
                ticket.updated_at = now
                # Own action name so reports can tell "no answer, auto-closed" apart
                # from a customer accepting via the emailed link (also changed_by=None).
                db.session.add(TicketHistory(
                    ticket_id=ticket.id,
                    changed_by=None,
                    action="auto_close",
                    old_value="resolved",
                    new_value="closed",
                ))
                db.session.commit()
                closed_count += 1
                logger.info("Auto-closed ticket %s (resolved >%dh)", ticket.ref, AUTO_CLOSE_HOURS)

                try:
                    from app.services.email_outbound import notify_customer_auto_closed
                    notify_customer_auto_closed(ticket, since)
                except Exception:
                    logger.exception("notify_customer_auto_closed failed for %s", ticket.ref)
                try:
                    from app.services.webhook_service import fire_ticket_status_changed
                    fire_ticket_status_changed(ticket, "resolved", "closed")
                except Exception:
                    logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
            except Exception:
                logger.exception("Failed to auto-close ticket %s", ticket.ref)
                db.session.rollback()

    if closed_count > 0:
        logger.info("Auto-closed %d resolved ticket(s)", closed_count)
    return closed_count
