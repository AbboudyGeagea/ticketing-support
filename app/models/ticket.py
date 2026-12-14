import re
import uuid
from datetime import datetime
from urllib.parse import unquote
from app.extensions import db


STATUS_NEW = "new"
STATUS_ASSIGNED = "assigned"
STATUS_AWAITING_INFO = "awaiting_info"
STATUS_IN_PROGRESS = "in_progress"
STATUS_ESCALATED = "escalated"
STATUS_RESOLVED = "resolved"
STATUS_CLOSED = "closed"

PRIORITY_LOW = "low"
PRIORITY_MEDIUM = "medium"
PRIORITY_HIGH = "high"
PRIORITY_URGENT = "urgent"

TYPE_PROBLEM = "problem"
TYPE_QUESTION = "question"
TYPE_CHANGE = "change_request"

ALL_STATUSES = [
    STATUS_NEW, STATUS_ASSIGNED, STATUS_AWAITING_INFO,
    STATUS_IN_PROGRESS, STATUS_ESCALATED, STATUS_RESOLVED, STATUS_CLOSED,
]
ALL_PRIORITIES = [PRIORITY_LOW, PRIORITY_MEDIUM, PRIORITY_HIGH, PRIORITY_URGENT]
ALL_TYPES = [TYPE_PROBLEM, TYPE_QUESTION, TYPE_CHANGE]

STATUS_LABELS = {
    STATUS_NEW: "New",
    STATUS_ASSIGNED: "Assigned",
    STATUS_AWAITING_INFO: "Awaiting Info",
    STATUS_IN_PROGRESS: "In Progress",
    STATUS_ESCALATED: "Escalated",
    STATUS_RESOLVED: "Resolved",
    STATUS_CLOSED: "Closed",
}
PRIORITY_LABELS = {
    PRIORITY_LOW: "Low",
    PRIORITY_MEDIUM: "Medium",
    PRIORITY_HIGH: "High",
    PRIORITY_URGENT: "Urgent",
}
TYPE_LABELS = {
    TYPE_PROBLEM: "Report a Problem",
    TYPE_QUESTION: "Ask a Question",
    TYPE_CHANGE: "Request a Change",
}


# Statuses are admin-managed (Admin → Ticket Statuses, table ticket_statuses).
# ALL_STATUSES / STATUS_LABELS above are only the built-in defaults; code that
# validates or labels a ticket status must use these helpers so custom
# statuses (e.g. "pending") work too.

def valid_status_slugs() -> set:
    from app.models.ticket_status import TicketStatus
    return set(ALL_STATUSES) | {slug for (slug,) in db.session.query(TicketStatus.slug).all()}


def ticket_status_labels() -> dict:
    from app.models.ticket_status import TicketStatus
    return {**STATUS_LABELS, **{s.slug: s.label for s in TicketStatus.query.all()}}


def status_label_for(slug):
    from app.models.ticket_status import TicketStatus
    row = db.session.get(TicketStatus, slug) if slug else None
    if row:
        return row.label
    return STATUS_LABELS.get(slug, (slug or "").replace("_", " ").title())


def find_ticket_by_ref_or_link(value):
    """Ticket for a pasted ticket number ("0042", "42", "#0042") or a ticket link
    (".../tickets/0042" — agent or portal URL). None if nothing matches."""
    value = (value or "").strip()
    if not value:
        return None
    m = re.search(r"/tickets/([^/?#\s]+)", value)
    ref = unquote(m.group(1)) if m else value.lstrip("#").strip()
    candidates = [ref, ref.upper()]
    if ref.isdigit():
        candidates.append(f"{int(ref):04d}")
    for candidate in dict.fromkeys(candidates):
        ticket = Ticket.query.filter_by(ref=candidate).first()
        if ticket:
            return ticket
    return None


class Ticket(db.Model):
    __tablename__ = "tickets"

    id = db.Column(db.Integer, primary_key=True)
    ref = db.Column(db.String(20), unique=True, nullable=False, index=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey("hospitals.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=True)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=True, index=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    assigned_to = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    subject = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=STATUS_NEW)
    priority = db.Column(db.String(20), nullable=False, default=PRIORITY_MEDIUM)
    type = db.Column(db.String(20), nullable=False, default=TYPE_PROBLEM)
    source = db.Column(db.String(20), default="portal")  # portal | email | agent | checkmk
    email_thread_id = db.Column(db.String(500))  # Graph API conversationId
    alert_key = db.Column(db.String(255), nullable=True, index=True)  # monitoring: "host|service"
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    closed_at = db.Column(db.DateTime)
    rustdesk_peer_id = db.Column(db.String(100), nullable=True)
    escalation_url = db.Column(db.String(1000), nullable=True)
    escalation_number = db.Column(db.String(100), nullable=True)
    csat_sent = db.Column(db.Boolean, default=False)
    close_requested = db.Column(db.Boolean, default=False)
    first_response_at = db.Column(db.DateTime, nullable=True)
    sla_response_due = db.Column(db.DateTime, nullable=True)
    sla_resolve_due = db.Column(db.DateTime, nullable=True)
    sla_breached = db.Column(db.Boolean, default=False)
    phi_flagged = db.Column(db.Boolean, default=False, nullable=False, index=True)
    phi_flagged_at = db.Column(db.DateTime, nullable=True)
    phi_flagged_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    related_ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), nullable=True)

    hospital = db.relationship("Hospital", back_populates="tickets")
    product = db.relationship("Product", back_populates="tickets")
    department = db.relationship("Department", foreign_keys=[department_id])
    creator = db.relationship("User", foreign_keys=[created_by], back_populates="created_tickets")
    assignee = db.relationship("User", foreign_keys=[assigned_to], back_populates="assigned_tickets")
    phi_flagger = db.relationship("User", foreign_keys=[phi_flagged_by])
    related_ticket = db.relationship("Ticket", remote_side=[id], foreign_keys=[related_ticket_id])
    messages = db.relationship("TicketMessage", back_populates="ticket", order_by="TicketMessage.created_at", lazy="dynamic")
    history = db.relationship("TicketHistory", back_populates="ticket", order_by="TicketHistory.created_at", lazy="dynamic")
    tasks = db.relationship("Task", back_populates="ticket", lazy="dynamic")
    attachments = db.relationship("TicketAttachment", back_populates="ticket")
    csat = db.relationship("CSATFeedback", foreign_keys="CSATFeedback.ticket_id", uselist=False)
    collaborators = db.relationship("TicketCollaborator", back_populates="ticket",
                                    cascade="all, delete-orphan", lazy="dynamic")

    @property
    def status_label(self):
        return status_label_for(self.status)

    @property
    def priority_label(self):
        return PRIORITY_LABELS.get(self.priority, self.priority)

    @property
    def type_label(self):
        return TYPE_LABELS.get(self.type, self.type)

    @property
    def sla_status(self):
        """Returns 'ok', 'at_risk', 'breached', or None if no SLA set."""
        from datetime import datetime as _dt
        if self.status in ("closed", "resolved"):
            return None
        if self.sla_breached:
            return "breached"
        now = _dt.utcnow()
        due = self.sla_response_due if not self.first_response_at else self.sla_resolve_due
        if not due:
            return None
        remaining = (due - now).total_seconds() / 3600
        if remaining < 0:
            return "breached"
        if remaining < 1:
            return "at_risk"
        return "ok"

    def __repr__(self):
        return f"<Ticket {self.ref}>"


class TicketMessage(db.Model):
    __tablename__ = "ticket_messages"

    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    sender_name = db.Column(db.String(200))
    sender_email = db.Column(db.String(200))
    body = db.Column(db.Text, nullable=False)
    is_internal = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    ticket = db.relationship("Ticket", back_populates="messages")
    sender = db.relationship("User", foreign_keys=[sender_id])
    attachments = db.relationship("TicketAttachment", back_populates="message")


class TicketCollaborator(db.Model):
    __tablename__ = "ticket_collaborators"

    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), nullable=False)
    email = db.Column(db.String(200), nullable=False)
    name = db.Column(db.String(200))
    token = db.Column(db.String(64), unique=True, nullable=False,
                      default=lambda: uuid.uuid4().hex)
    collab_type = db.Column(db.String(20), nullable=False, default="customer")  # customer | vendor
    added_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    added_at = db.Column(db.DateTime, default=datetime.utcnow)

    ticket = db.relationship("Ticket", back_populates="collaborators")
    adder = db.relationship("User", foreign_keys=[added_by])

    __table_args__ = (
        db.UniqueConstraint("ticket_id", "email", name="uq_collab_ticket_email"),
    )


class TicketHistory(db.Model):
    __tablename__ = "ticket_history"

    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), nullable=False)
    changed_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    action = db.Column(db.String(50), nullable=False)
    old_value = db.Column(db.String(200))
    new_value = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    ticket = db.relationship("Ticket", back_populates="history")
    agent = db.relationship("User", foreign_keys=[changed_by])
