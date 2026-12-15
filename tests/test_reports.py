"""Reports: tickets opened by Checkmk never count in the KPIs."""
import os
import tempfile
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["UPLOAD_FOLDER"] = os.path.join(tempfile.gettempdir(), "ticketing-test-uploads")

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.csat_feedback import CSATFeedback  # noqa: E402
from app.models.hospital import Hospital  # noqa: E402
from app.models.product import Product  # noqa: E402
from app.models.task import Task, TimeEntry  # noqa: E402
from app.models.ticket import Ticket, TicketHistory, TicketMessage  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.report_service import DateRange, Filters, ReportBuilder  # noqa: E402

NOW = datetime(2026, 12, 15, 12)
SOURCES = ("portal", "email", "agent", None, "checkmk")


@pytest.fixture
def ctx():
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    limiter.enabled = False
    with app.app_context():
        db.create_all()
        pacs = Product(name="VUE PACS", active=True)
        hospital = Hospital(name="PF", active=True, products=[pacs])
        agent = User(name="Agent", email="agent@x.y", role="agent", active=True, password_hash="x")
        db.session.add_all([pacs, hospital, agent])
        db.session.flush()
        yield app, hospital, pacs, agent
        db.session.remove()
        db.drop_all()
    limiter.enabled = True


def add_ticket(ctx, n, source, status):
    """One ticket with a description, an agent reply, a survey and 10 minutes of task time."""
    _, hospital, pacs, agent = ctx
    opened = NOW - timedelta(hours=10)
    t = Ticket(ref=f"T-{n}", subject="Viewer", hospital_id=hospital.id, product_id=pacs.id, created_by=agent.id,
               assigned_to=agent.id, status=status, priority="high", source=source, created_at=opened)
    db.session.add(t)
    db.session.flush()
    t.source = source  # the column default would replace None
    task = Task(ticket_id=t.id, created_by=agent.id, assigned_to=agent.id, title="x")
    db.session.add_all([
        TicketMessage(ticket_id=t.id, sender_id=None, body="It is down", created_at=opened),
        TicketMessage(ticket_id=t.id, sender_id=agent.id, body="Looking", created_at=opened + timedelta(hours=1)),
        CSATFeedback(ticket_id=t.id, token=f"tok{n}", rating=4, sent_at=NOW, submitted_at=NOW),
        task,
    ])
    db.session.flush()
    db.session.add(TimeEntry(task_id=task.id, logged_by=agent.id, minutes=10, logged_at=NOW))
    if status == "resolved":
        db.session.add(TicketHistory(ticket_id=t.id, changed_by=agent.id, action="status_change",
                                     old_value="assigned", new_value="resolved", created_at=NOW))
    if status == "closed":
        t.closed_at = NOW
    return t


def builder(ctx, **filters):
    day = date(2026, 12, 15)
    return ReportBuilder(DateRange(day, day, "custom"), Filters(**filters), ZoneInfo("UTC"), NOW + timedelta(hours=1))


def test_checkmk_tickets_are_left_out_of_every_dataset(ctx):
    n = 0
    for source in SOURCES:
        for status in ("assigned", "resolved", "closed"):
            n += 1
            add_ticket(ctx, n, source, status)
    agent = ctx[3]
    db.session.add(Task(created_by=agent.id, assigned_to=agent.id, title="no ticket",
                        time_entries=[TimeEntry(logged_by=agent.id, minutes=5, logged_at=NOW)]))
    db.session.commit()
    assert Ticket.query.filter(Ticket.source.is_(None)).count() == 3

    for rb in (builder(ctx), builder(ctx, agent_id=agent.id)):
        assert len(rb.created) == 12
        assert "checkmk" not in {t.source for t in rb.created}
        assert None in {t.source for t in rb.created}
        assert (len(rb.closed_in_range), len(rb.resolved), len(rb.resolution_events)) == (4, 8, 4)
        assert (len(rb.backlog), len(rb.awaiting_confirmation)) == (4, 4)
        assert (len(rb.csat), rb.csat_sent, len(rb.first_responses)) == (12, 12, 12)
        assert len(rb.period_messages) == 24
        assert rb.minutes_logged == {agent.id: 125}


def test_reports_page_and_exports_open(ctx):
    app, _, _, agent = ctx
    add_ticket(ctx, 1, "portal", "resolved")
    add_ticket(ctx, 2, "checkmk", "resolved")
    db.session.commit()
    client = app.test_client()
    with client.session_transaction() as s:
        s["_user_id"], s["_fresh"] = str(agent.id), True
    page = client.get("/reports/?start=2026-12-15&end=2026-12-15")
    assert page.status_code == 200
    assert b"Checkmk tickets not counted" in page.data
    for kind in ("tickets", "resolutions"):
        export = client.get(f"/reports/export/{kind}.csv?start=2026-12-15&end=2026-12-15")
        assert export.status_code == 200
        assert b"T-1" in export.data and b"T-2" not in export.data
    assert client.get("/reports/export/agents.csv?start=2026-12-15&end=2026-12-15").status_code == 200
