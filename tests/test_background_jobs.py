"""Limits that keep the background jobs safe to start after a long outage, and auto-close."""
import os
import tempfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["UPLOAD_FOLDER"] = os.path.join(tempfile.gettempdir(), "ticketing-test-uploads")

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.hospital import Hospital  # noqa: E402
from app.models.ticket import Ticket, TicketHistory  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import email_inbound, email_outbound  # noqa: E402
from app.tasks import reminder_tasks  # noqa: E402


@pytest.fixture
def env(monkeypatch):
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    limiter.enabled = False
    sent = []
    monkeypatch.setattr(email_outbound, "_send", lambda to, subject, **kw: sent.append((to, subject)))
    with app.app_context():
        db.create_all()
        hospital = Hospital(name="PF", active=True)
        user = User(name="Client", email="client@x.y", role="customer", active=True, hospital=hospital)
        user.set_password("Passw0rd!")
        db.session.add_all([hospital, user])
        db.session.commit()

        def ticket(ref, status, age, **kw):
            when = datetime.utcnow() - age
            t = Ticket(ref=ref, subject=ref, status=status, hospital_id=hospital.id, created_by=user.id, **kw)
            t.updated_at = when
            if status == "closed":
                t.closed_at = when
            db.session.add(t)
            db.session.flush()
            if status == "resolved":
                db.session.add(TicketHistory(ticket_id=t.id, action="status_change", new_value="resolved",
                                             created_at=when))
            db.session.commit()
            return t
        yield SimpleNamespace(app=app, ticket=ticket, sent=sent)
        db.session.remove()
        db.drop_all()
    limiter.enabled = True


def test_resolved_tickets_close_after_three_days_without_an_answer(env):
    old = env.ticket("0001", "resolved", timedelta(days=3, minutes=5))
    new = env.ticket("0002", "resolved", timedelta(days=2, hours=23))
    assert reminder_tasks.auto_close_resolved_tickets() == 1
    assert (old.status, new.status) == ("closed", "resolved")
    assert env.sent == [(["client@x.y"], "[0001] 0001")]


def test_an_internal_update_does_not_delay_the_close(env):
    t = env.ticket("0001", "resolved", timedelta(days=4))
    t.updated_at = datetime.utcnow()
    db.session.commit()
    assert reminder_tasks.auto_close_resolved_tickets() == 1


def test_customer_reply_keeps_the_ticket_open(env):
    t = env.ticket("0001", "resolved", timedelta(days=4))
    client = env.app.test_client()
    client.post("/auth/login", data={"email": "client@x.y", "password": "Passw0rd!"})
    client.post("/portal/tickets/0001/reply", data={"body": "Still broken"})
    db.session.refresh(t)
    assert t.status == "in_progress"
    assert reminder_tasks.auto_close_resolved_tickets() == 0


def test_surveys_skip_long_closed_tickets(env):
    env.ticket("0001", "closed", timedelta(hours=2))
    recent = env.ticket("0002", "closed", timedelta(days=2))
    env.ticket("0003", "closed", timedelta(days=30))
    reminder_tasks.send_csat_surveys()
    assert [s for _, s in env.sent] == ["[0002] 0002"] and recent.csat_sent


def test_email_poll_ignores_old_unread_mail(env, monkeypatch):
    urls = []
    monkeypatch.setattr(email_inbound, "_get_token", lambda *a: "t")
    monkeypatch.setattr("app.services.email_settings.get_effective_config", lambda *a: dict.fromkeys(
        ("tenant_id", "client_id", "client_secret", "mailbox"), "x"))
    monkeypatch.setattr(email_inbound.requests, "get", lambda url, **kw: urls.append(url) or SimpleNamespace(
        ok=True, json=lambda: {"value": []}))
    email_inbound.fetch_and_process(env.app)
    since = urls[0].split("receivedDateTime ge ")[1].split(" ")[0]
    age = datetime.utcnow() - datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ")
    assert timedelta(days=2, hours=23) < age < timedelta(days=3, hours=1)
