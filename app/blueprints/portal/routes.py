import logging
import os
import uuid
from datetime import datetime
from flask import render_template, redirect, url_for, flash, request, abort, current_app, send_from_directory
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from app.blueprints.portal import bp
from app.blueprints.portal.forms import NewTicketForm, ReplyForm
from app.models.ticket import Ticket, TicketMessage, TicketHistory, TicketCollaborator
from app.models.product import Product
from app.models.user import User
from app.extensions import db
from app.services.email_outbound import notify_agents_new_ticket
from functools import wraps

logger = logging.getLogger(__name__)


def customer_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_customer:
            abort(403)
        return f(*args, **kwargs)
    return decorated


def _visible_tickets(user):
    """Return a base Query of tickets the portal user is allowed to see.

    Rules:
    - User always sees tickets they created themselves.
    - If the user has a known department, they see every ticket classified to
      that same department (across SharedInstallation-linked hospitals, same
      as the product rule below) — product no longer matters for that ticket.
    - Any ticket with no department classification yet still falls back to
      the product rule: user sees it if they're assigned that product.
      - If a SharedInstallation links the user's hospital to other hospitals
        for a given product, tickets from all those hospitals are included.
      - Hospitals with no shared installation: only the user's own hospital.
    - A user with no known department gets the product rule applied with no
      department restriction at all — i.e. today's exact behavior.
    """
    from app.models.shared_installation import SharedInstallation

    user_product_ids = [p.id for p in user.products]
    installations = []
    if user_product_ids:
        # Single query for all relevant SharedInstallations instead of one per product
        installations = (
            SharedInstallation.query
            .filter(SharedInstallation.product_id.in_(user_product_ids))
            .filter(SharedInstallation.hospitals.any(id=user.hospital_id))
            .all()
        )
    install_map = {inst.product_id: [h.id for h in inst.hospitals] for inst in installations}

    conditions = [Ticket.created_by == user.id]

    if user.department_id:
        reachable_hospital_ids = {user.hospital_id}
        for hosp_ids in install_map.values():
            reachable_hospital_ids.update(hosp_ids)
        conditions.append(db.and_(
            Ticket.hospital_id.in_(reachable_hospital_ids),
            Ticket.department_id == user.department_id,
        ))

    for pid in user_product_ids:
        hosp_ids = install_map.get(pid, [user.hospital_id])
        product_condition = db.and_(Ticket.product_id == pid, Ticket.hospital_id.in_(hosp_ids))
        if user.department_id:
            # User IS classified: product fallback only fills the gap where the
            # TICKET has no department classification yet — a ticket with a
            # known, different department must not leak through here.
            product_condition = db.and_(product_condition, Ticket.department_id.is_(None))
        conditions.append(product_condition)

    query = Ticket.query.filter(db.or_(*conditions), Ticket.phi_flagged == False)  # noqa: E712
    if not current_app.config["CHECKMK_VISIBLE_TO_CUSTOMERS"]:
        query = query.filter(Ticket.source.is_distinct_from("checkmk"))
    return query


def _apply_search(query, term):
    """Filter a ticket query by a free-text term from the portal search box.

    Matches the ticket ref (customers usually type it as "42" or "#42" rather
    than the stored "0042"), the subject, and the body of any message the
    customer can actually read — internal agent notes are never searchable.
    """
    like = f"%{term}%"
    ref_like = f"%{term.lstrip('#').strip()}%"
    public_msg_ids = db.session.query(TicketMessage.ticket_id).filter(
        TicketMessage.is_internal == False,  # noqa: E712
        TicketMessage.body.ilike(like),
    )
    return query.filter(db.or_(
        Ticket.ref.ilike(ref_like),
        Ticket.subject.ilike(like),
        Ticket.id.in_(public_msg_ids),
    ))


def _make_ref(ticket_id):
    return f"{ticket_id:04d}"


@bp.route("/")
@login_required
@customer_required
def dashboard():
    base = _visible_tickets(current_user)
    open_count = base.filter(Ticket.status.notin_(["closed"])).count()
    closed_count = base.filter_by(status="closed").count()
    recent = base.order_by(Ticket.updated_at.desc()).limit(5).all()
    return render_template("portal/dashboard.html", open_count=open_count,
                           closed_count=closed_count, recent=recent)


@bp.route("/tickets")
@login_required
@customer_required
def tickets():
    page = request.args.get("page", 1, type=int)
    status_filter = request.args.get("status", "")
    search = request.args.get("q", "").strip()
    query = _visible_tickets(current_user)
    if status_filter:
        query = query.filter(Ticket.status == status_filter)
    if search:
        query = _apply_search(query, search)
    tickets_page = (
        query
        .options(joinedload(Ticket.product), joinedload(Ticket.department),
                joinedload(Ticket.creator).joinedload(User.department))
        .order_by(Ticket.updated_at.desc())
        .paginate(page=page, per_page=20)
    )
    return render_template("portal/tickets.html", tickets=tickets_page,
                           status_filter=status_filter, q=search)


@bp.route("/tickets/new", methods=["GET", "POST"])
@login_required
@customer_required
def ticket_new():
    from app.models.ticket_template import TicketTemplate
    form = NewTicketForm()
    # Only show products assigned to this user (not all hospital products)
    products = sorted([p for p in current_user.products if p.active], key=lambda p: p.name)
    form.product_id.choices = [(0, "— Select product —")] + [(p.id, p.name) for p in products]
    ticket_templates = TicketTemplate.query.filter_by(is_active=True).order_by(
        TicketTemplate.category, TicketTemplate.name
    ).all()

    # Pre-fill from template if ?template_id= provided
    tmpl_id = request.args.get("template_id", type=int)
    if tmpl_id and request.method == "GET":
        tmpl = TicketTemplate.query.get(tmpl_id)
        if tmpl and tmpl.is_active:
            form.subject.data = tmpl.subject
            form.body.data = tmpl.body
            form.priority.data = tmpl.default_priority
            if tmpl.product_id:
                form.product_id.data = tmpl.product_id

    # Pre-fill subject/body when opening a new ticket referencing a closed one
    related_ref = request.args.get("related_ref", "") or request.form.get("related_ref", "")
    related_ticket = None
    if related_ref:
        related = _visible_tickets(current_user).filter(Ticket.ref == related_ref).first()
        if related:
            related_ticket = related
            if request.method == "GET":
                form.subject.data = f"Re: {related.subject}"
                form.body.data = f"Follow-up to ticket #{related.ref}: {related.subject}\n\n"

    if form.validate_on_submit():
        valid_product_ids = {p.id for p in current_user.products}
        if form.product_id.data not in valid_product_ids:
            form.product_id.errors = ["Please select a valid product."]
            return render_template("portal/ticket_new.html", form=form, ticket_templates=ticket_templates, related_ticket=related_ticket)
        ticket = Ticket(
            ref=uuid.uuid4().hex[:20],  # temp unique value; sliced to fit VARCHAR(20)
            hospital_id=current_user.hospital_id,
            product_id=form.product_id.data,
            department_id=current_user.department_id,
            created_by=current_user.id,
            subject=form.subject.data,
            type=form.type.data,
            priority=form.priority.data,
            status="new",
            source="portal",
            related_ticket_id=related_ticket.id if related_ticket else None,
        )
        db.session.add(ticket)
        db.session.flush()  # get ID before commit
        ticket.ref = _make_ref(ticket.id)
        ticket.rustdesk_peer_id = form.rustdesk_peer_id.data.strip() if form.rustdesk_peer_id.data else None
        if not ticket.rustdesk_peer_id:
            from app.models.hospital import HospitalCredential
            default_cred = HospitalCredential.query.filter_by(
                hospital_id=ticket.hospital_id, product_id=ticket.product_id,
            ).filter(
                HospitalCredential.category.in_(["rustdesk", "remote_desktop"]),
                HospitalCredential.rustdesk_id.isnot(None),
            ).first()
            if default_cred:
                ticket.rustdesk_peer_id = default_cred.rustdesk_id

        msg = TicketMessage(
            ticket_id=ticket.id,
            sender_id=current_user.id,
            sender_name=current_user.name,
            sender_email=current_user.email,
            body=form.body.data,
        )
        db.session.add(msg)

        from app.services.file_service import save_ticket_attachments
        failed = save_ticket_attachments(request.files.getlist("attachment"), ticket.id, None, current_user.id)
        if failed:
            flash(f"Could not save: {', '.join(failed)} — ticket submitted without "
                  f"{'it' if len(failed) == 1 else 'them'}.", "warning")

        try:
            from app.services.auto_assign import apply_auto_assignment
            apply_auto_assignment(ticket)
        except Exception:
            logger.exception("auto_assign failed for portal ticket %s", ticket.ref)

        try:
            from app.services.sla_service import apply_sla
            apply_sla(ticket)
        except Exception:
            logger.exception("sla_apply failed for portal ticket %s", ticket.ref)

        db.session.commit()

        try:
            notify_agents_new_ticket(ticket)
        except Exception:
            logger.exception("notify failed for portal ticket %s", ticket.ref)

        try:
            from app.services.email_outbound import notify_customer_ticket_created
            notify_customer_ticket_created(ticket)
        except Exception:
            logger.exception("customer confirm notify failed for portal ticket %s", ticket.ref)

        flash(f"Ticket {ticket.ref} submitted successfully.", "success")
        return redirect(url_for("portal.ticket_detail", ref=ticket.ref))

    return render_template("portal/ticket_new.html", form=form, ticket_templates=ticket_templates, related_ticket=related_ticket)


@bp.route("/tickets/<ref>")
@login_required
@customer_required
def ticket_detail(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    messages = ticket.messages.filter_by(is_internal=False).all()

    # Batch-load attachments to avoid N+1
    from app.models.attachment import TicketAttachment
    msg_ids = [m.id for m in messages]
    msg_attachments: dict[int, list] = {}
    if msg_ids:
        for att in TicketAttachment.query.filter(TicketAttachment.message_id.in_(msg_ids)).all():
            msg_attachments.setdefault(att.message_id, []).append(att)

    reply_form = ReplyForm()
    collaborators = TicketCollaborator.query.filter_by(ticket_id=ticket.id).all()
    return render_template(
        "portal/ticket_detail.html",
        ticket=ticket,
        messages=messages,
        msg_attachments=msg_attachments,
        reply_form=reply_form,
        collaborators=collaborators,
    )


@bp.route("/tickets/<ref>/reply", methods=["POST"])
@login_required
@customer_required
def ticket_reply(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    form = ReplyForm()
    if form.validate_on_submit():
        msg = TicketMessage(
            ticket_id=ticket.id,
            sender_id=current_user.id,
            sender_name=current_user.name,
            sender_email=current_user.email,
            body=form.body.data,
            is_internal=False,
        )
        db.session.add(msg)
        db.session.flush()  # get msg.id

        from app.services.file_service import save_ticket_attachments
        failed = save_ticket_attachments(request.files.getlist("attachment"), ticket.id, msg.id, current_user.id)
        if failed:
            flash(f"Could not save: {', '.join(failed)} — reply submitted without "
                  f"{'it' if len(failed) == 1 else 'them'}.", "warning")

        if ticket.status in ("resolved", "awaiting_info"):
            old_status = ticket.status
            ticket.status = "in_progress"
            entry = TicketHistory(
                ticket_id=ticket.id,
                changed_by=current_user.id,
                action="status_change",
                old_value=old_status,
                new_value="in_progress",
            )
            db.session.add(entry)
            try:
                from app.services.webhook_service import fire_ticket_status_changed
                fire_ticket_status_changed(ticket, old_status, "in_progress", current_user.id)
            except Exception:
                logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
        ticket.updated_at = datetime.utcnow()
        db.session.commit()

        try:
            from app.services.email_outbound import notify_collaborators_new_message
            notify_collaborators_new_message(ticket, msg)
        except Exception:
            logger.exception("collab notify failed for portal reply on %s", ticket.ref)

        try:
            from app.services.email_outbound import notify_assigned_agent_new_message
            notify_assigned_agent_new_message(ticket, msg)
        except Exception:
            logger.exception("agent notify failed for portal reply on %s", ticket.ref)

        flash("Reply sent.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/tickets/<ref>/confirm")
def ticket_confirm(ref):
    """Handle resolved confirmation link from email. No login required."""
    from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadSignature
    from datetime import datetime as dt
    token = request.args.get("token", "")
    action = request.args.get("action", "")  # "close" or "reopen"

    try:
        s = URLSafeTimedSerializer(current_app.config["SECRET_KEY"])
        ticket_ref = s.loads(token, salt="ticket-confirm", max_age=7 * 24 * 3600)
    except (SignatureExpired, BadSignature):
        flash("This confirmation link has expired or is invalid.", "danger")
        return redirect(url_for("auth.login"))

    ticket = Ticket.query.filter_by(ref=ticket_ref).first_or_404()

    if action == "close" and ticket.status == "resolved":
        old = ticket.status
        ticket.status = "closed"
        ticket.closed_at = dt.utcnow()
        ticket.updated_at = dt.utcnow()
        db.session.add(TicketHistory(ticket_id=ticket.id, changed_by=None,
                                     action="status_change", old_value=old, new_value="closed"))
        db.session.commit()
        try:
            from app.services.webhook_service import fire_ticket_status_changed
            fire_ticket_status_changed(ticket, old, "closed")
        except Exception:
            logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
        flash("Thank you — your ticket has been closed.", "success")
    elif action == "reopen" and ticket.status in ("resolved", "closed"):
        old = ticket.status
        ticket.status = "in_progress"
        ticket.closed_at = None
        ticket.close_requested = False
        ticket.updated_at = dt.utcnow()
        db.session.add(TicketHistory(ticket_id=ticket.id, changed_by=None,
                                     action="status_change", old_value=old, new_value="in_progress"))
        db.session.commit()
        try:
            from app.services.webhook_service import fire_ticket_status_changed
            fire_ticket_status_changed(ticket, old, "in_progress")
        except Exception:
            logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
        try:
            from app.services.email_outbound import notify_agent_ticket_reopened
            notify_agent_ticket_reopened(ticket)
        except Exception:
            logger.exception("notify_agent_ticket_reopened failed for %s", ticket.ref)
        flash("Your ticket has been reopened. Our team will follow up shortly.", "info")
    else:
        flash("Nothing to do — ticket is already in this state.", "info")

    # Redirect to login (customer may not be logged in)
    return redirect(url_for("auth.login"))


@bp.route("/tickets/<ref>/request-close", methods=["POST"])
@login_required
@customer_required
def ticket_request_close(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    if ticket.status == "closed":
        flash("This ticket is already closed.", "info")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    if ticket.close_requested:
        flash("A closure request is already pending.", "info")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    ticket.close_requested = True
    ticket.updated_at = datetime.utcnow()
    db.session.add(TicketHistory(ticket_id=ticket.id, changed_by=current_user.id,
                                  action="close_requested", old_value=None, new_value="requested"))
    db.session.commit()
    try:
        from app.services.email_outbound import notify_agent_close_request
        notify_agent_close_request(ticket)
    except Exception:
        logger.exception("close request notify failed for %s", ticket.ref)
    flash("Your closure request has been sent to the support team.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/tickets/<ref>/accept-solution", methods=["POST"])
@login_required
@customer_required
def accept_solution(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    if ticket.status != "resolved":
        flash("This ticket is not in a resolved state.", "info")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    old = ticket.status
    ticket.status = "closed"
    ticket.closed_at = datetime.utcnow()
    ticket.updated_at = datetime.utcnow()
    db.session.add(TicketHistory(ticket_id=ticket.id, changed_by=current_user.id,
                                  action="status_change", old_value=old, new_value="closed"))
    db.session.commit()
    try:
        from app.services.webhook_service import fire_ticket_status_changed
        fire_ticket_status_changed(ticket, old, "closed", current_user.id)
    except Exception:
        logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
    try:
        from app.services.email_outbound import notify_agents_solution_accepted
        notify_agents_solution_accepted(ticket, current_user)
    except Exception:
        logger.exception("notify_agents_solution_accepted failed for %s", ticket.ref)
    flash("Thank you for confirming this solution. Your ticket is now closed.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/tickets/<ref>/reject-solution", methods=["POST"])
@login_required
@customer_required
def reject_solution(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    if ticket.status != "resolved":
        flash("This ticket is not in a resolved state.", "info")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    old = ticket.status
    ticket.status = "in_progress"
    ticket.updated_at = datetime.utcnow()
    db.session.add(TicketHistory(ticket_id=ticket.id, changed_by=current_user.id,
                                  action="status_change", old_value=old, new_value="in_progress"))
    db.session.commit()
    try:
        from app.services.webhook_service import fire_ticket_status_changed
        fire_ticket_status_changed(ticket, old, "in_progress", current_user.id)
    except Exception:
        logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
    try:
        from app.services.email_outbound import notify_agents_solution_rejected
        notify_agents_solution_rejected(ticket, current_user)
    except Exception:
        logger.exception("notify_agents_solution_rejected failed for %s", ticket.ref)
    flash("We'll continue working on your issue. Thank you for letting us know.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/profile", methods=["GET", "POST"])
@login_required
@customer_required
def profile():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        new_password_confirm = request.form.get("new_password_confirm", "")
        if name:
            current_user.name = name
        current_user.email_notifications_enabled = "email_notifications_enabled" in request.form
        if current_password and new_password:
            if new_password != new_password_confirm:
                flash("New passwords do not match.", "danger")
                return redirect(url_for("portal.profile"))
            if not current_user.check_password(current_password):
                flash("Current password is incorrect.", "danger")
                return redirect(url_for("portal.profile"))
            if len(new_password) < 8:
                flash("New password must be at least 8 characters.", "danger")
                return redirect(url_for("portal.profile"))
            current_user.set_password(new_password)
        db.session.commit()
        flash("Profile updated.", "success")
        return redirect(url_for("portal.profile"))
    return render_template("portal/profile.html")


# ── Knowledge Base ────────────────────────────────────────────────────────────

@bp.route("/kb")
@login_required
@customer_required
def kb_list():
    from app.models.kb_article import KBArticle
    from app.models.kb_folder import KBFolder
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    folder_id = request.args.get("folder", type=int)
    visible = KBArticle.customer_visible_clause()
    query = KBArticle.query.options(joinedload(KBArticle.folder)).filter(visible)
    if q:
        query = query.filter(
            db.or_(KBArticle.title.ilike(f"%{q}%"), KBArticle.body.ilike(f"%{q}%"))
        )
    if category:
        query = query.filter_by(category=category)
    if folder_id:
        query = query.filter(KBArticle.folder_id == folder_id)
    articles = query.order_by(KBArticle.category, KBArticle.title).all()
    categories = db.session.query(KBArticle.category).filter(
        visible, KBArticle.category.isnot(None)
    ).distinct().order_by(KBArticle.category).all()
    categories = [c[0] for c in categories]
    # Only customer-facing folders that actually hold something visible — internal folder
    # names never reach the portal.
    folders = KBFolder.query.filter(
        KBFolder.is_customer_facing.is_(True),
        KBFolder.articles.any(KBArticle.is_published_agent.is_(True)),
    ).order_by(KBFolder.name).all()
    return render_template("portal/kb.html", articles=articles, q=q, category=category,
                           categories=categories, folders=folders, folder_id=folder_id)


@bp.route("/kb/<int:article_id>")
@login_required
@customer_required
def kb_article(article_id):
    from app.models.kb_article import KBArticle
    article = KBArticle.query.get_or_404(article_id)
    if not article.is_customer_visible:
        abort(404)
    article.views += 1
    db.session.commit()
    return render_template("portal/kb_article.html", article=article)


def _kb_attachment_or_404(article_id, att_id):
    from app.models.kb_article import KBArticle
    from app.models.kb_article_attachment import KBArticleAttachment
    article = KBArticle.query.get_or_404(article_id)
    if not article.is_customer_visible:
        abort(404)
    att = KBArticleAttachment.query.filter_by(id=att_id, kb_article_id=article_id).first_or_404()
    return article, att


@bp.route("/kb/<int:article_id>/attachments/<int:att_id>/download")
@login_required
@customer_required
def kb_attachment_download(article_id, att_id):
    """?inline=1 serves it for viewing (used by the viewer) instead of as a download."""
    from app.services.file_service import send_kb_attachment
    _, att = _kb_attachment_or_404(article_id, att_id)
    return send_kb_attachment(att, inline=request.args.get("inline") == "1")


@bp.route("/kb/<int:article_id>/attachments/<int:att_id>/view")
@login_required
@customer_required
def kb_attachment_view(article_id, att_id):
    article, att = _kb_attachment_or_404(article_id, att_id)
    return render_template(
        "kb_pdf_viewer.html", att=att,
        pdf_url=url_for("portal.kb_attachment_download", article_id=article.id, att_id=att.id, inline=1),
        download_url=url_for("portal.kb_attachment_download", article_id=article.id, att_id=att.id),
        back_url=url_for("portal.kb_article", article_id=article.id),
    )


@bp.route("/tickets/<ref>/collaborators/add", methods=["POST"])
@login_required
@customer_required
def ticket_add_collaborator(ref):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    email = request.form.get("email", "").strip().lower()
    name = request.form.get("name", "").strip()
    if not email:
        flash("Email is required.", "danger")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    if TicketCollaborator.query.filter_by(ticket_id=ticket.id, email=email).first():
        flash(f"{email} is already a collaborator.", "warning")
        return redirect(url_for("portal.ticket_detail", ref=ref))
    collab = TicketCollaborator(
        ticket_id=ticket.id,
        email=email,
        name=name or None,
        added_by=current_user.id,
    )
    db.session.add(collab)
    db.session.commit()
    try:
        from app.services.email_outbound import notify_collaborator_added
        notify_collaborator_added(ticket, collab)
    except Exception:
        logger.exception("Failed to notify collaborator %s on ticket %s", email, ref)
    flash(f"{email} added as a collaborator.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/tickets/<ref>/collaborators/<int:collab_id>/remove", methods=["POST"])
@login_required
@customer_required
def ticket_remove_collaborator(ref, collab_id):
    ticket = _visible_tickets(current_user).filter(Ticket.ref == ref).first_or_404()
    collab = TicketCollaborator.query.filter_by(id=collab_id, ticket_id=ticket.id).first_or_404()
    db.session.delete(collab)
    db.session.commit()
    flash("Collaborator removed.", "success")
    return redirect(url_for("portal.ticket_detail", ref=ref))


@bp.route("/collab/<token>")
def collab_view(token):
    collab = TicketCollaborator.query.filter_by(token=token).first_or_404()
    ticket = collab.ticket
    # Vendor collabs can see their own (internal) messages; customer collabs see only public ones
    from app.models.ticket import TicketMessage as _TM
    messages = ticket.messages.filter(
        db.or_(
            _TM.is_internal == False,
            _TM.sender_email == collab.email,
        )
    ).all()
    from app.models.attachment import TicketAttachment
    msg_ids = [m.id for m in messages]
    msg_attachments = {}
    if msg_ids:
        for att in TicketAttachment.query.filter(TicketAttachment.message_id.in_(msg_ids)).all():
            msg_attachments.setdefault(att.message_id, []).append(att)
    collaborators = TicketCollaborator.query.filter_by(ticket_id=ticket.id).all()
    return render_template(
        "portal/collab_ticket.html",
        ticket=ticket,
        collab=collab,
        messages=messages,
        msg_attachments=msg_attachments,
        collaborators=collaborators,
    )


@bp.route("/collab/<token>/reply", methods=["POST"])
def collab_reply(token):
    collab = TicketCollaborator.query.filter_by(token=token).first_or_404()
    ticket = collab.ticket
    body = request.form.get("body", "").strip()
    if not body:
        flash("Message cannot be empty.", "danger")
        return redirect(url_for("portal.collab_view", token=token))
    if ticket.status == "closed":
        flash("This ticket is closed.", "danger")
        return redirect(url_for("portal.collab_view", token=token))
    is_vendor = (collab.collab_type == "vendor")
    msg = TicketMessage(
        ticket_id=ticket.id,
        sender_id=None,
        sender_name=collab.name or collab.email,
        sender_email=collab.email,
        body=body,
        is_internal=is_vendor,
    )
    db.session.add(msg)
    if not is_vendor and ticket.status in ("resolved", "awaiting_info"):
        old_status = ticket.status
        ticket.status = "in_progress"
        db.session.add(TicketHistory(
            ticket_id=ticket.id,
            changed_by=None,
            action="status_change",
            old_value=old_status,
            new_value="in_progress",
        ))
        try:
            from app.services.webhook_service import fire_ticket_status_changed
            fire_ticket_status_changed(ticket, old_status, "in_progress")
        except Exception:
            logger.exception("fire_ticket_status_changed webhook failed for %s", ticket.ref)
    ticket.updated_at = datetime.utcnow()
    db.session.commit()

    try:
        from app.services.email_outbound import notify_collaborators_new_message
        notify_collaborators_new_message(ticket, msg)
    except Exception:
        logger.exception("collab notify failed on collab reply for %s", ticket.ref)

    # Notify assigned agent of any collaborator message (customer or vendor)
    try:
        from app.services.email_outbound import notify_assigned_agent_new_message
        notify_assigned_agent_new_message(ticket, msg)
    except Exception:
        logger.exception("agent notify failed on collab reply for %s", ticket.ref)

    # Notify ticket creator when a customer collaborator posts (vendor replies are internal)
    if not is_vendor:
        try:
            from app.services.email_outbound import notify_customer_reply
            notify_customer_reply(ticket, msg)
        except Exception:
            logger.exception("customer notify failed on customer collab reply for %s", ticket.ref)

    flash("Reply sent.", "success")
    return redirect(url_for("portal.collab_view", token=token))


@bp.route("/attachments/<int:att_id>/download")
@login_required
@customer_required
def download_attachment(att_id):
    from app.models.attachment import TicketAttachment
    att = TicketAttachment.query.get_or_404(att_id)
    _visible_tickets(current_user).filter(Ticket.id == att.ticket_id).first_or_404()
    upload_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], str(att.ticket_id))
    return send_from_directory(upload_dir, att.filename, as_attachment=True, download_name=att.original_name)
