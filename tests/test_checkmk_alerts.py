"""POST /api/v1/alerts/checkmk and the hostname + IP -> hospital/product mapping."""
import os
import tempfile

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["UPLOAD_FOLDER"] = os.path.join(tempfile.gettempdir(), "ticketing-test-uploads")

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.hospital import Hospital  # noqa: E402
from app.models.monitored_server import MonitoredServer  # noqa: E402
from app.models.product import Product  # noqa: E402
from app.models.ticket import Ticket  # noqa: E402
from app.models.user import User  # noqa: E402

CSV = """hostname,ip,hospital,product,description,rustdesk_id
pfpacs,10.1.0.1,PF,VUE PACS,PF PACS,111
PFPACS,10.2.0.1,wakim,vue pacs,Wakim PACS,
,10.2.0.9,Wakim,,Test station,
"""


@pytest.fixture
def app():
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, CHECKMK_ALLOWED_IPS="127.0.0.1",
                      CHECKMK_TOKEN="", CHECKMK_DEFAULT_HOSPITAL="", CHECKMK_VISIBLE_TO_CUSTOMERS=False)
    limiter.enabled = False
    with app.app_context():
        db.create_all()
        db.session.add_all([Hospital(name=n, active=True) for n in ("PF", "Wakim", "Office")])
        db.session.add(Product(name="VUE PACS", active=True))
        db.session.commit()
        yield app
        db.session.remove()
        db.drop_all()
    limiter.enabled = True


@pytest.fixture
def load(app, tmp_path):
    def _load(text=CSV, *args):
        path = tmp_path / "servers.csv"
        path.write_text(text, encoding="utf-8")
        return app.test_cli_runner().invoke(args=["import-monitored-servers", str(path), *args])
    return _load


def send(app, host="pfpacs", ip="10.1.0.1", **over):
    body = {"location": "", "severity": "CRITICAL", "notification_type": "PROBLEM", "host": host,
            "ip": ip, "service": "Filesystem C:/", "previous_state": "OK", "message": "Used: 92%", **over}
    return app.test_client().post("/api/v1/alerts/checkmk", json=body)


def ticket(response):
    return Ticket.query.filter_by(ref=response.json["ticket"]).one()


def login(app, role, **kw):
    user = User(name=role, email=f"{role}@example.com", role=role, active=True, **kw)
    user.set_password("Passw0rd!")
    db.session.add(user)
    db.session.commit()
    client = app.test_client()
    client.post("/auth/login", data={"email": user.email, "password": "Passw0rd!"})
    return client


def test_cloned_hostname_goes_to_each_hospital(app, load):
    assert "3 created, 0 updated" in load().output
    pf, wakim = ticket(send(app)), ticket(send(app, ip="10.2.0.1"))
    assert pf.id != wakim.id
    assert (pf.hospital.name, pf.product.name, pf.rustdesk_peer_id) == ("PF", "VUE PACS", "111")
    assert wakim.hospital.name == "Wakim"


def test_location_is_shown_only_for_an_unmapped_server(app, load):
    load()
    assert "Location" not in ticket(send(app, location="Office")).messages.first().body
    assert "Location: Office" in ticket(send(app, ip="10.9.9.9", location="Office")).messages.first().body


def test_recovery_only_notes_the_right_clone(app, load):
    load()
    pf, wakim = ticket(send(app)), ticket(send(app, ip="10.2.0.1"))
    r = send(app, ip="10.2.0.1", notification_type="RECOVERY", severity="OK")
    assert r.json == {"result": "noted", "ticket": wakim.ref}
    assert (pf.messages.count(), wakim.messages.count(), wakim.status) == (1, 2, "new")


def test_ip_alone_matches_when_the_name_differs(app, load):
    load()
    assert ticket(send(app, host="Wakim-Test", ip="10.2.0.9")).hospital.name == "Wakim"
    assert MonitoredServer.query.count() == 3


def test_unmapped_server_is_listed_then_mapping_moves_its_ticket(app):
    assert send(app).status_code == 422
    assert MonitoredServer.query.one().hospital_id is None
    app.config["CHECKMK_DEFAULT_HOSPITAL"] = "Office"
    t = ticket(send(app))
    assert t.hospital.name == "Office"

    client = login(app, "admin")
    server = MonitoredServer.query.one()
    assert "Not mapped" in client.get("/admin/monitored-servers").text
    pf = Hospital.query.filter_by(name="PF").one()
    r = client.post(f"/admin/monitored-servers/{server.id}/edit", follow_redirects=True, data={
        "hostname": "pfpacs", "ip": "10.1.0.1", "hospital_id": pf.id, "product_id": Product.query.one().id})
    assert "1 open ticket(s) moved" in r.text
    db.session.refresh(t)
    assert (t.hospital.name, t.product.name) == ("PF", "VUE PACS")


def test_admin_rejects_duplicate_and_bad_ip(app, load):
    load()
    client = login(app, "admin")
    data = {"hostname": "PFPACS", "ip": "10.1.0.1", "hospital_id": 0, "product_id": 0}
    assert "already in the list" in client.post("/admin/monitored-servers/new", data=data).text
    client.post("/admin/monitored-servers/new", data={**data, "ip": "nope"})
    assert MonitoredServer.query.count() == 3


def test_import_is_all_or_nothing_and_repeatable(app, load):
    r = load(CSV + "x,10.9.0.1,Nowhere,VUE PACS,,\n")
    assert r.exit_code and "no hospital named 'Nowhere'" in r.output
    assert "DRY RUN" in load(CSV, "--dry-run").output
    assert MonitoredServer.query.count() == 0
    load()
    assert "0 created, 3 updated" in load().output
    assert MonitoredServer.query.count() == 3


def test_import_can_create_products(app, load):
    text = CSV + "pfeis,10.1.0.2,PF,EIS,,\npfeis2,10.1.0.3,PF,eis,,\n"
    assert "no product named 'EIS'" in load(text).output
    assert "New products: EIS" in load(text, "--create-products", "--dry-run").output
    assert Product.query.count() == 1
    load(text, "--create-products")
    assert Product.query.count() == 2
    assert ticket(send(app, host="pfeis2", ip="10.1.0.3")).product.name == "EIS"


def test_customers_see_checkmk_tickets_only_when_enabled(app, load):
    from app.services.email_outbound import _get_hospital_department_users
    load()
    t = ticket(send(app))
    client = login(app, "customer", hospital_id=t.hospital_id, products=[t.product])
    assert t.ref not in client.get("/portal/tickets").text
    assert client.get(f"/portal/tickets/{t.ref}").status_code in (403, 404)
    assert _get_hospital_department_users(t) == []
    app.config["CHECKMK_VISIBLE_TO_CUSTOMERS"] = True
    assert t.ref in client.get("/portal/tickets").text
    assert len(_get_hospital_department_users(t)) == 1


def test_unknown_sender_is_refused(app):
    app.config["CHECKMK_ALLOWED_IPS"] = "10.0.0.1"
    assert send(app).status_code == 403
