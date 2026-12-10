"""Bring a fresh database up to date and fill it with fictional demo data.

Used by docker-compose.demo.yml on every start; it does nothing once the demo
data is in. All hospitals, people and tickets are made up.

NEVER run this against a real database: it deletes all hospitals and resets
user 1's password. It refuses to run unless DEMO_SEED_ALLOWED=yes, which only
docker-compose.demo.yml sets. Deliberately NOT named seed_*.py, because
scripts/update.sh auto-runs every scripts/seed_*.py on production.

Logins (password for every account: Demo@2026):
    admin@demo.com      admin
    agent@demo.com      agent (Maya Khoury)
    agent1@demo.com     agent (Karim Saad)
    agent2@demo.com     agent (Lina Farah)
    viewer1@demo.com    viewer (Joseph Rizk)
    user1@demo.com      customer, Cedar Valley Medical Center (Nadia Haddad)
    user2@demo.com      customer, Al Noor General Hospital (Ahmed Al-Balushi)
"""
import os
import random
import sys
import uuid
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask_migrate import upgrade  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402

PASSWORD = "Demo@2026"
ADMIN_EMAIL = "admin@demo.com"
# Revision just before b2c3d4e5f6a1, which seeds project templates with
# created_by=1 and so needs user 1 to exist on a fresh database.
PRE_TEMPLATE_REVISION = "c3d4e5f6a7b8"

rng = random.Random(2026)
NOW = datetime.utcnow().replace(microsecond=0)


def ago(days=0, hours=0, minutes=0):
    return NOW - timedelta(days=days, hours=hours, minutes=minutes)


# ── Schema ────────────────────────────────────────────────────────────────────

def migrate():
    if "alembic_version" not in inspect(db.engine).get_table_names():
        print("[demo] fresh database: migrating to", PRE_TEMPLATE_REVISION)
        upgrade(revision=PRE_TEMPLATE_REVISION)
        db.session.execute(
            text("INSERT INTO users (id, email, name, password_hash, role, active, created_at, is_available) "
                 "VALUES (1, :e, 'Demo Admin', :p, 'admin', true, now(), true)"),
            {"e": ADMIN_EMAIL, "p": generate_password_hash(PASSWORD)},
        )
        db.session.execute(text("SELECT setval('users_id_seq', 1)"))
        db.session.commit()
    print("[demo] migrating to head")
    upgrade()


# ── Reference data ────────────────────────────────────────────────────────────

# Migrations seed real customer hospitals and vendor product names; the demo
# replaces them with fictional / generic ones.
PRODUCT_RENAMES = {
    "VUE PACS": "PACS",
    "VUE RIS": "RIS",
    "Vue Motion": "Web Viewer",
    "My VUE": "Patient Portal",
    "CD Direct": "RayBurn CD/DVD",
    "Pyxis": "Medication Dispensing",
}

HOSPITALS = {
    "cedar": ("Cedar Valley Medical Center", "cedarvalley.demo", "Achrafieh, Beirut, Lebanon", "+961 1 555 010",
              ["PACS", "RIS", "Web Viewer", "RayBurn CD/DVD", "RAYD"]),
    "elias": ("St. Elias University Hospital", "stelias.demo", "Tripoli, Lebanon", "+961 6 555 020",
              ["PACS", "Web Viewer", "Patient Portal", "RayBurn CD/DVD", "HIS"]),
    "north": ("Northgate Specialty Clinic", "northgate.demo", "Jounieh, Lebanon", "+961 9 555 030",
              ["PACS", "RayBurn CD/DVD"]),
    "alnoor": ("Al Noor General Hospital", "alnoor.demo", "Muscat, Oman", "+968 24 555 040",
               ["PACS", "RIS", "CVIS", "RAYD", "EMR"]),
    "gulf": ("Gulf Coast Imaging Center", "gulfcoast.demo", "Salmiya, Kuwait", "+965 2 555 050",
             ["PACS", "RIS", "Web Viewer", "RAYD"]),
}

AGENTS = {
    "maya": ("Maya Khoury", "agent@demo.com", "agent", "Senior Support Engineer"),
    "karim": ("Karim Saad", "agent1@demo.com", "agent", "PACS Specialist"),
    "lina": ("Lina Farah", "agent2@demo.com", "agent", "Application Specialist"),
    "omar": ("Omar Nassar", "omar.nassar@demo.com", "agent", "Field Engineer"),
    "joseph": ("Joseph Rizk", "viewer1@demo.com", "viewer", "Service Manager"),
}

# The 4th field is the full email when it contains "@", else the local part
# at the hospital's domain.
CUSTOMERS = {
    "nadia": ("cedar", "Nadia Haddad", "user1@demo.com", "IT Manager"),
    "samir": ("cedar", "Dr. Samir Aoun", "samir.aoun", "Head of Radiology"),
    "rita": ("elias", "Rita Mansour", "rita.mansour", "PACS Administrator"),
    "georges": ("elias", "Georges Khalil", "georges.khalil", "IT Support"),
    "hala": ("north", "Hala Daher", "hala.daher", "Clinic Administrator"),
    "ahmed": ("alnoor", "Ahmed Al-Balushi", "user2@demo.com", "IT Director"),
    "fatma": ("alnoor", "Fatma Al-Harthy", "fatma.alharthy", "Radiology Supervisor"),
    "yousef": ("gulf", "Yousef Al-Mutairi", "yousef.almutairi", "Operations Manager"),
    "mariam": ("gulf", "Mariam Hassan", "mariam.hassan", "RIS Coordinator"),
}

SLA = {"urgent": (1, 8), "high": (4, 24), "medium": (8, 72), "low": (24, 120)}


def reset_reference_data():
    for stmt in (
        "DELETE FROM shared_installation_hospitals",
        "DELETE FROM shared_installations",
        "DELETE FROM pm_hospital_settings",
        "DELETE FROM hospital_departments",
        "DELETE FROM hospital_products",
        "DELETE FROM hospitals",
    ):
        db.session.execute(text(stmt))
    for old, new in PRODUCT_RENAMES.items():
        db.session.execute(text("UPDATE products SET name = :n WHERE name = :o"), {"n": new, "o": old})
    db.session.flush()


# ── Builders ──────────────────────────────────────────────────────────────────

def make_people():
    from app.models.hospital import Hospital
    from app.models.product import Product
    from app.models.user import User
    from app.models.sla_policy import SLAPolicy

    products = {p.name: p for p in Product.query.all()}
    for name in ("PACS", "RIS", "Web Viewer", "Patient Portal", "RayBurn CD/DVD", "CVIS", "RAYD", "HIS", "EMR"):
        if name not in products:
            products[name] = Product(name=name, active=True)
            db.session.add(products[name])

    hospitals = {}
    for key, (name, domain, address, phone, prods) in HOSPITALS.items():
        h = Hospital(name=name, email_domain=domain, address=address, phone=phone, active=True,
                     created_at=ago(days=rng.randint(200, 400)))
        h.products = [products[p] for p in prods]
        db.session.add(h)
        hospitals[key] = h

    admin = db.session.get(User, 1)
    admin.name, admin.job_title, admin.last_login = "Demo Admin", "Support Desk Administrator", ago(hours=2)
    admin.set_password(PASSWORD)

    pw_hash = generate_password_hash(PASSWORD)
    agents = {"admin": admin}
    for key, (name, email, role, title) in AGENTS.items():
        u = User(name=name, email=email, role=role, job_title=title, active=True, is_available=True,
                 password_hash=pw_hash, created_at=ago(days=300), last_login=ago(hours=rng.randint(1, 30)))
        db.session.add(u)
        agents[key] = u

    customers = {}
    for key, (hkey, name, local, title) in CUSTOMERS.items():
        h = hospitals[hkey]
        email = local if "@" in local else f"{local}@{HOSPITALS[hkey][1]}"
        u = User(name=name, email=email, role="customer", job_title=title,
                 hospital=h, active=True, password_hash=pw_hash, created_at=ago(days=rng.randint(120, 280)),
                 last_login=ago(days=rng.randint(0, 6), hours=rng.randint(0, 20)))
        u.products = list(h.products)
        db.session.add(u)
        customers[key] = u

    for prio, (resp, res) in SLA.items():
        if not SLAPolicy.query.filter_by(priority=prio).first():
            db.session.add(SLAPolicy(priority=prio, response_hours=resp, resolve_hours=res, is_active=True))

    db.session.flush()
    return products, hospitals, agents, customers


# Hand-written recent tickets that tell a story in the demo. Each message is
# (who, hours after the ticket was opened, body, internal?) where who is
# "c" (the ticket's customer) or an agent key.
STORY_TICKETS = [
    dict(h="cedar", c="nadia", p="PACS", subject="Images from ER CT scanner not arriving in PACS",
         type="problem", prio="urgent", status="in_progress", age_h=5, agent="karim", src="portal",
         msgs=[
             ("c", 0, "Since 7am the CT2 scanner in the ER is sending studies but they don't show up in PACS. "
                      "MRI and X-ray are fine. Radiologists are waiting on 6 trauma cases.", False),
             ("karim", 0.6, "Thanks Nadia, I'm connected remotely. The DICOM association from CT2 (AE CT2_ER) is "
                            "being rejected: the modality's IP seems to have changed after this morning's network "
                            "maintenance. Can you confirm with your network team?", False),
             ("karim", 0.7, "CT2_ER now comes from 10.20.5.47, it was .45. Will update the AE table once confirmed.", True),
             ("c", 1.5, "Confirmed, the network team re-addressed the ER VLAN. New IP is 10.20.5.47.", False),
             ("karim", 1.9, "AE configuration updated and the queued studies resent: all 6 trauma cases are now in "
                            "the worklist. I'll keep the ticket open for an hour to monitor.", False),
         ]),
    dict(h="elias", c="georges", p="HIS", subject="HL7 ADT messages delayed by ~20 minutes",
         type="problem", prio="urgent", status="escalated", age_h=14, agent="maya", src="email",
         escalation_number="VND-48211",
         msgs=[
             ("c", 0, "Admissions entered in the HIS take about 20 minutes to appear in PACS/RIS. Patients are "
                      "arriving at radiology before their orders exist.", False),
             ("maya", 2.5, "Hi Georges, the interface engine queue has 1,400 messages backed up on the ADT channel. "
                           "I've restarted the channel and it is draining, but the root cause looks like the HIS "
                           "sender. Escalating to the HIS vendor.", False),
             ("maya", 2.6, "Escalated to vendor L2, case VND-48211. Sender is retrying every message 3x on ACK timeout.", True),
             ("c", 6, "Delay is down to 5 minutes but still not real-time.", False),
         ]),
    dict(h="alnoor", c="fatma", p="RIS", subject="Modality worklist not updating on MRI console",
         type="problem", prio="high", status="assigned", age_h=20, agent="lina", src="portal",
         msgs=[
             ("c", 0, "The MRI 1.5T console shows yesterday's worklist. New orders from RIS don't appear, so "
                      "technologists are typing patient details by hand.", False),
             ("lina", 1.2, "Hello Fatma, I'm looking into it now. Could you tell me the exact time of the last "
                           "order that did appear on the console?", False),
         ]),
    dict(h="alnoor", c="ahmed", p="PACS", subject="Archive storage at 91%",
         type="problem", prio="high", status="in_progress", age_h=36, agent="karim", src="portal",
         msgs=[
             ("c", 0, "Our monitoring shows the PACS archive volume at 91%. We'd like a plan before it fills up.", False),
             ("karim", 1.5, "Hi Ahmed, at current growth (~38 GB/day) you have roughly 3 weeks. Short term I can "
                            "move studies older than 5 years to the near-line tier; long term we should add a "
                            "disk shelf. Sending a quote separately.", False),
             ("karim", 2, "One disk in the RAID set also reports predictive failure. Created a task for Omar to replace it.", True),
             ("c", 8, "Please go ahead with the near-line migration this weekend.", False),
         ]),
    dict(h="gulf", c="yousef", p="RAYD", subject="Add turnaround-time report by referring physician",
         type="change_request", prio="medium", status="in_progress", age_h=6 * 24, agent="maya", src="portal",
         msgs=[
             ("c", 0, "Management wants report turnaround time broken down by referring physician, monthly.", False),
             ("maya", 3, "Good idea Yousef. I'll build it as a new RAYD dashboard tab with export to Excel. "
                         "Do you want the TAT measured from exam completion or from order time?", False),
             ("c", 20, "From exam completion to report signed, please.", False),
             ("maya", 26, "Noted. First version will be on your test dashboard by Thursday.", False),
         ]),
    dict(h="elias", c="rita", p="Patient Portal", subject="Patients cannot log in after password reset",
         type="problem", prio="high", status="escalated", age_h=2 * 24, agent="maya", src="portal",
         escalation_number="VND-48190",
         msgs=[
             ("c", 0, "Several patients report that the reset link works but the new password is rejected.", False),
             ("maya", 2, "Reproduced on our side with a test patient. It only affects passwords containing '&'. "
                         "Escalated to the vendor; workaround: ask patients to avoid special characters for now.", False),
         ]),
    dict(h="north", c="hala", p="RayBurn CD/DVD", subject="CD robot stuck with 'printer ribbon low' error",
         type="problem", prio="medium", status="awaiting_info", age_h=3 * 24, agent="omar", src="portal",
         msgs=[
             ("c", 0, "The CD burner stopped and shows 'ribbon low' but we replaced the ribbon yesterday.", False),
             ("omar", 4, "Hi Hala, could you send a photo of the ribbon cartridge and the robot's display? Some "
                         "third-party ribbons are not detected by the sensor.", False),
         ]),
    dict(h="gulf", c="mariam", p="Web Viewer", subject="Viewer slow when opening mammography studies",
         type="problem", prio="medium", status="awaiting_info", age_h=5 * 24, agent="karim", src="email",
         msgs=[
             ("c", 0, "Mammo studies take 40+ seconds to open in the web viewer from the breast clinic.", False),
             ("karim", 5, "Thanks Mariam. Server-side load times are under 3 s, so it may be the clinic's network "
                          "link. Can you run the speed test from the clinic PC and share the result?", False),
         ]),
    dict(h="gulf", c="yousef", p="PACS", subject="Connect new ultrasound machine to PACS",
         type="change_request", prio="medium", status="assigned", age_h=2 * 24, agent="omar", src="portal",
         msgs=[
             ("c", 0, "We installed a new ultrasound unit in room 4. Please connect it to PACS and the worklist.", False),
             ("omar", 3, "Sure. Please share the unit's AE title, IP and port; I'll schedule the configuration "
                         "with your biomed team.", False),
         ]),
    dict(h="cedar", c="samir", p="RIS", subject="Add new referring physicians to RIS",
         type="change_request", prio="low", status="new", age_h=2, agent=None, src="portal",
         msgs=[("c", 0, "Please add the 4 new cardiologists from the attached list as referring physicians.", False)]),
    dict(h="alnoor", c="fatma", p="CVIS", subject="Echo measurements missing from structured report",
         type="problem", prio="medium", status="new", age_h=7, agent=None, src="email",
         msgs=[("c", 0, "LVEF and wall thickness values are no longer pulled into the echo report template.", False)]),
    dict(h="cedar", c="nadia", p="Web Viewer", subject="How do we share a study link with an external physician?",
         type="question", prio="low", status="resolved", age_h=4 * 24, agent="lina", src="portal",
         msgs=[
             ("c", 0, "A referring doctor outside the hospital wants to see a CT. What's the right way to share it?", False),
             ("lina", 2, "Open the study in the web viewer, choose Share → External link, set an expiry (we "
                         "recommend 7 days) and send the link + PIN separately. Step-by-step guide is in the "
                         "Knowledge Base under 'Sharing studies externally'.", False),
             ("c", 5, "Perfect, that worked. Thanks!", False),
         ]),
    dict(h="alnoor", c="ahmed", p="RAYD", subject="Dashboard shows zero exams for yesterday",
         type="problem", prio="high", status="closed", age_h=9 * 24, agent="maya", src="portal", csat=(5, "Fixed within the hour, great job."),
         msgs=[
             ("c", 0, "The RAYD dashboard shows 0 exams for yesterday on every modality.", False),
             ("maya", 0.8, "The nightly ETL failed because the RIS database password was rotated. Updated the "
                           "connection and re-ran the import; yesterday's 412 exams are now visible.", False),
             ("c", 1.5, "Confirmed, numbers look right. Thank you.", False),
         ]),
    dict(h="north", c="hala", p="PACS", subject="Two user accounts for locum radiologists",
         type="change_request", prio="low", status="closed", age_h=8 * 24, agent="lina", src="portal", csat=(5, "Quick as always, thank you!"),
         msgs=[
             ("c", 0, "Dr. Karam and Dr. Itani start next Monday for two weeks. Please create PACS accounts.", False),
             ("lina", 3, "Both accounts created with radiologist role, expiring automatically in 14 days. "
                         "Credentials were sent to their emails.", False),
         ]),
]

# Older tickets, generated, so the dashboards have 90 days of history.
HISTORY_SUBJECTS = {
    "PACS": [("Study stuck in 'unverified' state", "problem"), ("Prior studies not showing for patient", "problem"),
             ("Duplicate patient records after merge", "problem"), ("Radiologist cannot see key images", "problem"),
             ("Request: new hanging protocol for chest CT", "change_request"), ("How to export a study to USB?", "question"),
             ("Slow image loading on reading workstation 3", "problem"), ("Add new modality: portable X-ray", "change_request")],
    "RIS": [("Report not sent to referring physician", "problem"), ("Cannot cancel an exam order", "problem"),
            ("New exam code for cardiac MRI", "change_request"), ("How to reprint a patient label?", "question")],
    "Web Viewer": [("Web viewer login loop on Chrome", "problem"), ("Measurement tool missing", "problem"),
                   ("Can the viewer show DICOM SR?", "question")],
    "Patient Portal": [("Patient sees another visit's report", "problem"), ("Change portal logo and colors", "change_request")],
    "RayBurn CD/DVD": [("Burned CDs don't autorun on Windows 11", "problem"), ("Add hospital logo on CD label", "change_request"),
                       ("Burn queue not processing", "problem")],
    "CVIS": [("Cath lab hemodynamics not imported", "problem"), ("New template for stress echo", "change_request")],
    "RAYD": [("Export of monthly KPI report fails", "problem"), ("Add CT dose metrics to dashboard", "change_request"),
             ("What does 'TAT outlier' mean?", "question")],
    "HIS": [("Orders not reaching RIS", "problem"), ("Patient demographics update not syncing", "problem")],
    "EMR": [("Radiology results tab empty in EMR", "problem"), ("Link to images from EMR not working", "problem")],
}
OPENERS = [
    "Hello team, we noticed this today. Could you please check?",
    "This is affecting the morning shift. Please advise.",
    "Several users reported this since yesterday.",
    "Not urgent, but we'd like it sorted this week.",
]
AGENT_REPLIES = [
    "Thanks for reporting this. I'm connected remotely and looking at the logs now.",
    "I've reproduced the issue on our side and applied a fix. Could you confirm it works for you?",
    "Done: configuration updated. Let us know if anything else comes up.",
    "Root cause was a stale cache on the application server; it has been cleared and monitoring is in place.",
]
CUSTOMER_THANKS = ["Works now, thank you!", "Confirmed fixed.", "Thanks for the quick help.", "All good on our side."]
CSAT_COMMENTS = {5: ["Excellent support.", "Very fast response.", None, None],
                 4: ["Good, took a bit longer than expected.", None, None],
                 3: ["Resolved, but needed several follow-ups."], 2: ["Took too long."], 1: ["Issue came back twice."]}


def make_tickets(products, hospitals, agents, customers):
    from app.models.ticket import Ticket, TicketMessage, TicketHistory
    from app.models.csat_feedback import CSATFeedback

    tickets_by_subject = {}

    def build(spec, created):
        h = hospitals[spec["h"]]
        cust = customers[spec["c"]]
        agent = agents.get(spec["agent"]) if spec.get("agent") else None
        resp_h, res_h = SLA[spec["prio"]]
        t = Ticket(ref=uuid.uuid4().hex[:12], hospital=h, product=products[spec["p"]], creator=cust,
                   assignee=agent, subject=spec["subject"], status=spec["status"], priority=spec["prio"],
                   type=spec["type"], source=spec.get("src", "portal"), created_at=created,
                   sla_response_due=created + timedelta(hours=resp_h),
                   sla_resolve_due=created + timedelta(hours=res_h),
                   escalation_number=spec.get("escalation_number"))
        db.session.add(t)
        db.session.flush()
        t.ref = f"{t.id:04d}"

        last = created
        for who, hrs, body, internal in spec["msgs"]:
            at = created + timedelta(hours=hrs)
            sender = cust if who == "c" else agents[who]
            db.session.add(TicketMessage(ticket=t, sender=sender, sender_name=sender.name, sender_email=sender.email,
                                         body=body, is_internal=internal, created_at=at))
            if who != "c" and not internal and t.first_response_at is None:
                t.first_response_at = at
            last = max(last, at)

        hist = []
        if agent:
            hist.append((created + timedelta(minutes=rng.randint(5, 40)), "assigned", "none", agent.name))
            hist.append((created + timedelta(minutes=rng.randint(41, 50)), "status_change", "new", "assigned"))
        if spec["status"] in ("in_progress", "escalated", "awaiting_info", "resolved", "closed") and t.first_response_at:
            hist.append((t.first_response_at, "status_change", "assigned", "in_progress"))
        if spec["status"] in ("escalated", "awaiting_info"):
            hist.append((last, "status_change", "in_progress", spec["status"]))
        if spec["status"] in ("resolved", "closed"):
            done_at = last + timedelta(minutes=rng.randint(10, 90))
            t.closed_at = done_at
            hist.append((done_at, "status_change", "in_progress", spec["status"]))
            last = done_at
        for at, action, old, new in hist:
            db.session.add(TicketHistory(ticket=t, changed_by=agent.id if agent else None, action=action,
                                         old_value=old, new_value=new, created_at=at))
        t.updated_at = last

        due = t.sla_response_due if t.first_response_at is None else t.sla_resolve_due
        late_response = t.first_response_at and t.first_response_at > t.sla_response_due
        late_resolve = (t.closed_at or NOW) > t.sla_resolve_due
        t.sla_breached = bool(late_response or late_resolve or (t.closed_at is None and NOW > due))

        if spec.get("csat") and t.closed_at:
            rating, comment = spec["csat"]
            t.csat_sent = True
            db.session.add(CSATFeedback(ticket=t, token=uuid.uuid4().hex, rating=rating, comment=comment,
                                        sent_at=t.closed_at, submitted_at=t.closed_at + timedelta(hours=rng.randint(1, 30))))
        tickets_by_subject[t.subject] = t
        return t

    # Generated history first, so older tickets get lower numbers.
    hist_specs = []
    cust_by_hosp = {}
    for ck, (hk, *_rest) in CUSTOMERS.items():
        cust_by_hosp.setdefault(hk, []).append(ck)
    agent_keys = ["maya", "karim", "lina", "omar"]
    for _ in range(58):
        hk = rng.choice(list(HOSPITALS))
        prod = rng.choice([p for p in HOSPITALS[hk][4] if p in HISTORY_SUBJECTS])
        subject, ttype = rng.choice(HISTORY_SUBJECTS[prod])
        prio = rng.choices(["low", "medium", "high", "urgent"], weights=[25, 45, 22, 8])[0]
        age_days = rng.uniform(10, 90)
        resp_h = SLA[prio][0]
        first = rng.uniform(0.15, 1.4) * resp_h            # ~10% answered after the SLA
        fix = first + rng.uniform(0.2, 1.1) * SLA[prio][1]  # ~10% resolved after the SLA
        agent = rng.choice(agent_keys)
        msgs = [("c", 0, rng.choice(OPENERS), False),
                (agent, first, rng.choice(AGENT_REPLIES[:2]), False)]
        if rng.random() < 0.3:
            msgs.append((agent, first + 0.2, "Checked server logs; see attached notes in the task.", True))
        msgs.append((agent, fix * 0.9, rng.choice(AGENT_REPLIES[2:]), False))
        msgs.append(("c", fix * 0.95, rng.choice(CUSTOMER_THANKS), False))
        csat = None
        status = rng.choices(["closed", "resolved"], weights=[80, 20])[0]
        if status == "closed" and rng.random() < 0.7:
            rating = rng.choices([5, 4, 3, 2, 1], weights=[52, 30, 11, 5, 2])[0]
            csat = (rating, rng.choice(CSAT_COMMENTS[rating]))
        hist_specs.append(dict(h=hk, c=rng.choice(cust_by_hosp[hk]), p=prod, subject=subject, type=ttype,
                               prio=prio, status=status, agent=agent, src=rng.choice(["portal"] * 3 + ["email"]),
                               msgs=msgs, csat=csat, _created=ago(days=age_days)))
    for spec in sorted(hist_specs, key=lambda s: s["_created"]):
        build(spec, spec["_created"].replace(hour=rng.randint(5, 15), minute=rng.randint(0, 59)))

    for spec in sorted(STORY_TICKETS, key=lambda s: -s["age_h"]):
        build(spec, ago(hours=spec["age_h"]))

    db.session.flush()
    return tickets_by_subject


def make_tasks(hospitals, products, agents, tickets):
    from app.models.task import Sprint, Task, TaskChecklist, TimeEntry

    admin = agents["admin"]
    s_prev = Sprint(name="Sprint 23", goal="Close PM visits for Q4 and clear the RayBurn backlog",
                    start_date=ago(days=23), end_date=ago(days=10), status="completed", created_by=admin.id)
    s_cur = Sprint(name="Sprint 24", goal="Al Noor storage fix, PACS v12 runbook, Gulf Coast TAT report",
                   start_date=ago(days=9), end_date=NOW + timedelta(days=5), status="active", created_by=admin.id)
    db.session.add_all([s_prev, s_cur])

    specs = [
        ("Replace failing RAID disk on Al Noor archive server", "omar", "in_progress", "high", 40, 2, 180,
         s_cur, "alnoor", "PACS", "Archive storage at 91%",
         ["Order replacement disk", "Schedule maintenance window", "Hot-swap disk", "Verify RAID rebuild"], 2),
        ("Prepare PACS v12 upgrade runbook", "karim", "in_progress", "high", 60, 4, 480, s_cur, "cedar", "PACS", None,
         ["Backup & rollback plan", "Database migration steps", "Modality re-test checklist", "Sign-off by customer"], 2),
        ("Build TAT-by-referrer report", "maya", "in_progress", "medium", 50, 3, 360, s_cur, "gulf", "RAYD",
         "Add turnaround-time report by referring physician", ["SQL query", "Dashboard tab", "Excel export"], 1),
        ("Quarterly preventive maintenance: St. Elias", "omar", "todo", "medium", 0, 6, 240, s_cur, "elias", "PACS",
         None, ["Disk & RAID health", "Backup restore test", "OS patches", "Customer report"], 0),
        ("Update CD robot firmware at Northgate", "omar", "todo", "low", 0, 8, 60, s_cur, "north", "RayBurn CD/DVD",
         "CD robot stuck with 'printer ribbon low' error", [], 0),
        ("Review HL7 interface queue alert thresholds", "maya", "todo", "high", 0, -1, 90, s_cur, "elias", "HIS",
         "HL7 ADT messages delayed by ~20 minutes", [], 0),
        ("Write KB article: sharing studies externally", "lina", "done", "low", 100, -3, 60, s_cur, "cedar",
         "Web Viewer", "How do we share a study link with an external physician?", [], 0),
        ("Create locum radiologist accounts", "lina", "done", "low", 100, -8, 30, s_prev, "north", "PACS",
         "Two user accounts for locum radiologists", [], 0),
        ("Renew SSL certificate on Cedar Valley web viewer", "karim", "todo", "medium", 0, 12, 45, None, "cedar",
         "Web Viewer", None, [], 0),
        ("Monthly backup restore test", "omar", "done", "medium", 100, -12, 120, s_prev, "alnoor", "PACS", None,
         ["Restore last full backup to test VM", "Open 5 random studies", "Record results"], 3),
    ]
    tasks = []
    for (title, who, status, prio, progress, deadline_days, est, sprint, hk, prod, ticket_subject,
         checklist, checked) in specs:
        t = Task(title=title, description=f"{title}.", status=status, priority=prio, progress=progress,
                 estimated_minutes=est, deadline=(NOW + timedelta(days=deadline_days)).replace(hour=14, minute=0),
                 sprint=sprint, hospital=hospitals[hk], product=products[prod], created_by=agents["admin"].id,
                 assigned_to=agents[who].id, ticket=tickets.get(ticket_subject),
                 created_at=ago(days=rng.randint(4, 14)),
                 recurrence="monthly" if title.startswith("Monthly") else "none")
        if title.startswith("Prepare PACS"):
            t.assigned_to_2 = agents["omar"].id
        db.session.add(t)
        for i, item in enumerate(checklist):
            db.session.add(TaskChecklist(task=t, text=item, is_done=i < checked or status == "done"))
        tasks.append((t, who))
    db.session.flush()

    notes = ["Remote session", "On-site visit", "Analysis", "Configuration", "Testing with customer", "Documentation"]
    for t, who in tasks:
        if t.status == "todo":
            continue
        for _ in range(rng.randint(1, 4)):
            db.session.add(TimeEntry(task=t, logged_by=agents[who].id, minutes=rng.choice([15, 30, 45, 60, 90, 120]),
                                     note=rng.choice(notes), logged_at=ago(days=rng.uniform(0, 12))))


def make_projects(hospitals, agents, customers):
    from app.models.project import Project, ProjectMilestone, ProjectTask, ProjectRequirement, ProjectComment

    d = lambda days: (NOW + timedelta(days=days)).date()  # noqa: E731
    admin = agents["admin"]

    p1 = Project(hospital=hospitals["cedar"], name="PACS v12 Upgrade", status="active",
                 description="Upgrade PACS from v11.4 to v12 including database migration, new reading "
                             "workstations and modality re-validation.",
                 start_date=d(-30), end_date=d(45), is_customer_visible=True, is_gantt_visible=True,
                 created_by=admin.id, created_at=ago(days=32))
    db.session.add(p1)
    for name, due, status in [("Kick-off & site survey", -25, "completed"), ("Test environment ready", -5, "completed"),
                              ("User acceptance testing", 20, "pending"), ("Go-live", 40, "pending")]:
        db.session.add(ProjectMilestone(project=p1, name=name, due_date=d(due), status=status))
    for title, who, status, prio, due in [
        ("Site survey and current-state documentation", "karim", "done", "medium", -24),
        ("Provision test server", "omar", "done", "high", -10),
        ("Migrate test database", "karim", "done", "high", -6),
        ("Re-validate modalities on test", "omar", "in_progress", "high", 8),
        ("Train super-users", "lina", "todo", "medium", 18),
        ("Production cut-over", "karim", "todo", "urgent", 40),
    ]:
        db.session.add(ProjectTask(project=p1, title=title, assigned_to=agents[who].id, status=status,
                                   priority=prio, due_date=d(due), created_at=ago(days=30)))
    db.session.add_all([
        ProjectRequirement(project=p1, title="Provide a VM for the test server (8 vCPU / 32 GB RAM / 500 GB)",
                           req_type="provide", status="approved", assigned_to_id=customers["nadia"].id,
                           assigned_agent_id=agents["karim"].id, response_text="VM ready: pacs-test-01, 10.20.1.80",
                           due_date=d(-12), created_at=ago(days=28)),
        ProjectRequirement(project=p1, title="Confirm the list of modalities to re-validate",
                           req_type="question", status="submitted", assigned_to_id=customers["samir"].id,
                           assigned_agent_id=agents["omar"].id,
                           response_text="CT1, CT2_ER, MR1, CR1-3, US1-4, MG1. Skip the old fluoroscopy room.",
                           due_date=d(2), created_at=ago(days=10)),
        ProjectRequirement(project=p1, title="Approve go-live downtime window (Saturday 22:00 - Sunday 04:00)",
                           req_type="approve", status="pending", assigned_to_id=customers["samir"].id,
                           assigned_agent_id=agents["karim"].id, due_date=d(14), created_at=ago(days=3)),
    ])
    for who, days, body in [
        (agents["karim"], 24, "Site survey done. 14 modalities, 6 reading stations, 2 of them need a GPU upgrade."),
        (customers["nadia"], 11, "Test VM is ready, credentials shared by phone."),
        (agents["karim"], 5, "Test database migrated in 3h40. Studies open correctly, starting modality tests next week."),
    ]:
        db.session.add(ProjectComment(project=p1, author_id=who.id, body=body, created_at=ago(days=days)))

    p2 = Project(hospital=hospitals["alnoor"], name="RAYD Analytics Rollout", status="planning",
                 description="Deploy RAYD dashboards for radiology KPIs: volumes, TAT, utilization and CT dose.",
                 start_date=d(7), end_date=d(60), created_by=admin.id, created_at=ago(days=6))
    db.session.add(p2)
    for name, due in [("Data source access", 14), ("Dashboards configured", 40), ("Management review", 55)]:
        db.session.add(ProjectMilestone(project=p2, name=name, due_date=d(due), status="pending"))
    for title, who, due in [("Get read-only RIS database account", "maya", 12), ("Map exam codes to modalities", "maya", 25),
                            ("Configure KPI dashboards", "maya", 38), ("Training session for managers", "lina", 52)]:
        db.session.add(ProjectTask(project=p2, title=title, assigned_to=agents[who].id, status="todo",
                                   priority="medium", due_date=d(due)))
    db.session.add(ProjectRequirement(project=p2, title="Provide read-only access to the RIS reporting database",
                                      req_type="provide", status="pending", assigned_to_id=customers["ahmed"].id,
                                      assigned_agent_id=agents["maya"].id, due_date=d(12)))

    p3 = Project(hospital=hospitals["north"], name="RayBurn CD/DVD Deployment", status="completed",
                 description="Install and configure the RayBurn disc publishing robot with hospital branding.",
                 start_date=d(-75), end_date=d(-40), is_customer_visible=True, created_by=admin.id,
                 created_at=ago(days=80))
    db.session.add(p3)
    for name, due in [("Hardware installed", -60), ("Go-live", -42)]:
        db.session.add(ProjectMilestone(project=p3, name=name, due_date=d(due), status="completed"))
    for title, due in [("Install robot and drivers", -62), ("Design CD label with clinic logo", -55),
                       ("Connect to PACS as DICOM destination", -50), ("Train front-desk staff", -43)]:
        db.session.add(ProjectTask(project=p3, title=title, assigned_to=agents["omar"].id, status="done",
                                   priority="medium", due_date=d(due)))


def make_kb_and_canned(agents):
    from app.models.kb_folder import KBFolder
    from app.models.kb_article import KBArticle
    from app.models.canned_response import CannedResponse

    admin = agents["admin"]
    faq = KBFolder(name="Customer FAQs", is_customer_facing=True)
    runbooks = KBFolder(name="Internal Runbooks", is_customer_facing=False)
    db.session.add_all([faq, runbooks])

    articles = [
        (faq, "Sharing studies externally", "Web Viewer",
         "<p>You can share a study with a physician outside the hospital without giving them a PACS account.</p>"
         "<ol><li>Open the study in the Web Viewer.</li><li>Click <strong>Share → External link</strong>.</li>"
         "<li>Set an expiry date (7 days recommended).</li><li>Send the link by email and the PIN by SMS or phone.</li></ol>"
         "<p>Links can be revoked at any time from <em>My shared links</em>.</p>", "lina", 148),
        (faq, "Exporting a study to USB or CD", "PACS",
         "<p>Right-click the study in the worklist, choose <strong>Export</strong>, then pick USB or the RayBurn "
         "robot. The exported media includes a lightweight viewer that runs without installation.</p>", "karim", 96),
        (faq, "How to open a support ticket", "General",
         "<p>Log into the portal and click <strong>New Ticket</strong>. Pick the product, describe what happened "
         "and attach screenshots. You can also email the support mailbox; replies are added to the same ticket.</p>"
         "<p><strong>Urgent issues</strong> (system down, no images) should also be phoned in.</p>", "admin", 211),
        (runbooks, "PACS: modality not sending images", "PACS",
         "<ol><li>Check the DICOM association log for the modality's AE title.</li><li>Verify IP/port in the AE "
         "table (network changes are the #1 cause).</li><li>Run a C-ECHO from the PACS to the modality.</li>"
         "<li>Resend queued studies from the modality.</li></ol>", "karim", 57),
        (runbooks, "RAYD: nightly ETL failed", "RAYD",
         "<p>Check <code>etl.log</code> on the RAYD server. Most failures are expired database credentials on the "
         "RIS side: update the connection under Settings → Data sources and re-run the import for the missing day.</p>",
         "maya", 34),
    ]
    for folder, title, cat, body, who, views in articles:
        db.session.add(KBArticle(title=title, slug=title.lower().replace(":", "").replace(" ", "-"), body=body,
                                 category=cat, folder=folder, is_published_agent=True, views=views,
                                 created_by=agents[who].id, created_at=ago(days=rng.randint(15, 120))))

    for title, body in [
        ("Remote session request", "Hello,\n\nTo look into this we need a short remote session. Could you share a "
                                   "convenient time in the next hour and the RustDesk ID of the affected PC?\n\nThank you."),
        ("Need more information", "Hello,\n\nThank you for reaching out. Could you please send a screenshot of the "
                                  "error, the patient/study ID (no names) and the time it happened?\n\nBest regards."),
        ("Resolved: please confirm", "Hello,\n\nWe've applied a fix on our side. Could you confirm it works for you? "
                                     "If we don't hear back in 3 days the ticket will close automatically."),
        ("Escalated to vendor", "Hello,\n\nWe've escalated this to the vendor's engineering team and will keep you "
                                "updated as soon as we hear back."),
    ]:
        db.session.add(CannedResponse(title=title, body=body, is_shared=True, created_by=admin.id))


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    if os.environ.get("DEMO_SEED_ALLOWED") != "yes":
        sys.exit("[demo] refusing to run: DEMO_SEED_ALLOWED=yes is not set (demo stack only)")
    app = create_app()
    with app.app_context():
        migrate()
        from app.models.hospital import Hospital
        if Hospital.query.filter_by(name=HOSPITALS["cedar"][0]).first():
            print("[demo] demo data already present, nothing to do")
            return
        print("[demo] seeding demo data")
        reset_reference_data()
        products, hospitals, agents, customers = make_people()
        tickets = make_tickets(products, hospitals, agents, customers)
        make_tasks(hospitals, products, agents, tickets)
        make_projects(hospitals, agents, customers)
        make_kb_and_canned(agents)
        db.session.commit()
        from app.models.ticket import Ticket
        print(f"[demo] done: {Ticket.query.count()} tickets; password for every user: {PASSWORD}")


if __name__ == "__main__":
    main()
