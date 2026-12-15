"""flask pm-auto: PM checkups filled from Checkmk."""
import base64
import io
import os
import tempfile
from datetime import date, timedelta
from types import SimpleNamespace

import openpyxl
import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["UPLOAD_FOLDER"] = os.path.join(tempfile.gettempdir(), "ticketing-test-uploads")

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.hospital import Hospital  # noqa: E402
from app.models.monitored_server import MonitoredServer  # noqa: E402
from app.models.pm import PMCheck, PMCheckField, PMCheckup  # noqa: E402
from app.models.product import Product  # noqa: E402
from app.models.shared_installation import SharedInstallation  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import checkmk_api, email_outbound, pm_service  # noqa: E402


def service(name, state=0, output="OK", perf="", host="pfpacs", ip="10.1.0.1", host_state=0, staleness=0.5):
    return {"extensions": {"host_name": host, "host_address": ip, "host_state": host_state, "description": name,
                           "state": state, "staleness": staleness, "plugin_output": output, "perf_data": perf}}


def disk(drive, used, **kw):  # perf text as Checkmk 2.5 sends it; its own 1% limits make every disk CRIT
    return service(f"Filesystem {drive}:/", 2, f"Used: {used}%",
                   f"fs_used=1;2;3;0;4 fs_used_percent={used};1;1;0;100", **kw)


@pytest.fixture
def env(monkeypatch):
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, CHECKMK_API_URL="https://cmk/site/check_mk/api/1.0",
                      CHECKMK_API_USER="u", CHECKMK_API_SECRET="s", PM_INTERVAL_DAYS=40)
    limiter.enabled = False
    pm_service.clear_alert_cache()
    state = SimpleNamespace(app=app, services=[], sent=[], requests=[], error=None)

    def post(url, **kw):
        if "graph.microsoft" in url:
            state.sent.append(kw["json"]["message"])
            return SimpleNamespace(status_code=202, text="")
        state.requests.append((url, kw))
        if state.error:
            raise checkmk_api.requests.ConnectionError(state.error)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"value": state.services})

    monkeypatch.setattr(checkmk_api.requests, "post", post)
    monkeypatch.setattr(email_outbound, "_get_token", lambda eff: ("t", None))
    monkeypatch.setattr("app.services.email_settings.get_effective_config", lambda *a: {"mailbox": "m@x.y"})
    with app.app_context():
        db.create_all()
        pacs = Product(name="VUE PACS", active=True)
        pf = Hospital(name="PF", active=True, products=[pacs])
        storage = PMCheck(name="Free storage", sort_order=1, products=[pacs], checkmk_services="^Filesystem ")
        storage.fields.append(PMCheckField(label="Lowest free space", field_type="percent", direction="below",
                                           attention_threshold=20, alert_threshold=10))
        db.session.add_all([pacs, pf, storage,
                            PMCheck(name="Services", sort_order=2, products=[pacs],
                                    checkmk_services="^Service (?!Summary$)"),
                            PMCheck(name="DB backup", sort_order=3, products=[pacs]),
                            User(name="Agent", email="agent@x.y", role="agent", active=True, password_hash="x"),
                            User(name="Client", email="client@x.y", role="customer", active=True, password_hash="x")])
        db.session.flush()
        db.session.add(MonitoredServer(hostname="pfpacs", ip="10.1.0.1", hospital_id=pf.id, product_id=pacs.id))
        db.session.commit()
        state.pf, state.pacs = pf, pacs
        state.run = lambda *args: app.test_cli_runner().invoke(args=["pm-auto", *args])
        yield state
        db.session.remove()
        db.drop_all()
    limiter.enabled = True
    pm_service.clear_alert_cache()


def backup(state=0, output="last good backup 5 h ago", **kw):
    """Also makes "DB backup" automatic, so that no check is left for an agent."""
    PMCheck.query.filter_by(name="DB backup").one().checkmk_services = "^RMAN backup$"
    db.session.commit()
    return service("RMAN backup", state, output, **kw)


def results(checkup=None):
    checkup = checkup or PMCheckup.query.one()
    return {r.check_name: r for r in checkup.results}


def test_due_pm_is_filled_submitted_and_mailed_to_agents_only(env):
    env.services = [disk("C", 34.03), disk("D", 85), service("Service VuePACS"), service("Service Summary", 2),
                    backup()]
    out = env.run()
    assert out.exit_code == 0, out.output
    checkup = PMCheckup.query.one()
    assert (checkup.status, checkup.performed_by, checkup.performer_name) == ("submitted", None, "Checkmk (automatic)")
    r = results(checkup)
    assert (r["Free storage"].status, r["Free storage"].readings[0].display) == ("attention", "15%")
    assert "Filesystem C:/: 66% free" in r["Free storage"].comment
    assert (r["Services"].status, r["Services"].comment) == ("normal", "1 service(s) OK")
    assert (r["DB backup"].status, r["DB backup"].comment) == ("normal", "1 service(s) OK")

    (mail,) = env.sent
    assert [x["emailAddress"]["address"] for x in mail["toRecipients"]] == ["agent@x.y"]
    assert mail["subject"].startswith("[PM Report] PF")
    assert "to check manually" not in mail["body"]["content"]
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(mail["attachments"][0]["contentBytes"])))
    assert "Checkmk (automatic)" in book.active["A2"].value

    assert "0 hospital(s) due" in env.run().output
    assert PMCheckup.query.count() == 1 and len(env.sent) == 1


def login(env):
    admin = User(name="Admin", email="admin@x.y", role="admin", active=True)
    admin.set_password("Passw0rd!")
    db.session.add(admin)
    db.session.commit()
    client = env.app.test_client()
    client.post("/auth/login", data={"email": "admin@x.y", "password": "Passw0rd!"})
    return client


def test_manual_checks_are_left_for_an_agent_who_submits_the_pm(env):
    env.services = [disk("C", 95), service("Service VuePACS")]
    assert "draft, 1 check(s) left for an agent" in env.run().output
    checkup = PMCheckup.query.one()
    r = results(checkup)
    assert (checkup.status, r["Free storage"].status, r["DB backup"].status) == ("draft", "alert", None)
    (mail,) = env.sent
    assert "1 check(s) to complete, 1 alert(s)" in mail["subject"] and "attachments" not in mail
    assert "To do" in mail["body"]["content"] and "Excel" not in mail["body"]["content"]
    assert "open draft" in env.run().output and len(env.sent) == 1   # the next day: no second PM or email

    client = login(env)
    form = {f"status_{x.id}": x.status or "" for x in checkup.results} | {"action": "submit"}
    form |= {f"reading_{rd.id}": rd.value for x in checkup.results for rd in x.readings}
    client.post(f"/pm/{checkup.id}", data=form)
    db.session.refresh(checkup)
    assert checkup.status == "draft"
    client.post(f"/pm/{checkup.id}", data={**form, f"status_{r['DB backup'].id}": "normal"})
    db.session.refresh(checkup)
    assert (checkup.status, checkup.performer_name) == ("submitted", "Admin")


def test_failed_backup_is_an_alert(env):
    env.services = [disk("C", 10), service("Service VuePACS"), backup(2, "last RMAN run failed: ORA-19502")]
    env.run()
    assert results()["DB backup"].status == "alert" and "ORA-19502" in results()["DB backup"].comment


def test_problems_are_never_reported_normal(env):
    env.services = [disk("C", 95), service("Service VuePACS", 2, "stopped"), backup()]
    env.run()
    assert (results()["Free storage"].status, results()["Services"].status) == ("alert", "alert")
    assert "1 alert" not in env.sent[0]["subject"] and "2 alert(s)" in env.sent[0]["subject"]


def test_old_data_or_host_down_needs_attention(env):
    env.services = [disk("C", 10, host_state=1), service("Service VuePACS", staleness=9)]
    env.run()
    r = results()
    assert (r["Free storage"].status, r["Services"].status) == ("attention", "attention")
    assert "no current data" in r["Services"].comment and not r["Free storage"].readings[0].value


def test_mapped_server_missing_from_checkmk_needs_attention(env):
    db.session.add(MonitoredServer(hostname="pfpacs2", ip="10.1.0.2", hospital_id=env.pf.id, product_id=env.pacs.id))
    env.services = [disk("C", 10), service("Service VuePACS")]
    env.run()
    assert results()["Free storage"].status == "attention"
    assert "pfpacs2 (10.1.0.2): not in Checkmk" in results()["Free storage"].comment


def test_clone_at_another_client_is_not_used(env):
    env.services = [disk("C", 10, ip="10.2.0.1")]
    assert "none of its PM servers are in Checkmk" in env.run().output
    assert PMCheckup.query.count() == 0 and env.sent == []


def test_open_draft_is_left_alone(env):
    env.services = [disk("C", 10)]
    pm_service.create_checkup(env.pf, date.today(), User.query.filter_by(role="agent").one())
    assert "open draft" in env.run().output
    assert PMCheckup.query.one().status == "draft"


def test_dry_run_saves_and_sends_nothing(env):
    env.services = [disk("C", 34)]
    out = env.run("--dry-run").output
    assert "VUE PACS / Free storage: Normal [Lowest free space: 66%]" in out
    assert PMCheckup.query.count() == 0 and env.sent == []


def test_force_runs_before_the_due_date(env):
    env.services = [disk("C", 34), service("Service VuePACS"), backup()]
    env.run()
    assert "0 hospital(s)" in env.run("--hospital", "pf").output
    assert "submitted" in env.run("--hospital", "pf", "--force").output
    assert env.run("--force").exit_code != 0


def test_due_again_after_the_interval(env):
    env.services = [disk("C", 34), service("Service VuePACS"), backup()]
    env.run()
    PMCheckup.query.one().check_date = pm_service.local_today() - timedelta(days=40)
    db.session.commit()
    assert "submitted" in env.run().output


def test_checkmk_down_warns_agents_and_creates_nothing(env):
    env.error = "refused"
    assert env.run().exit_code != 0
    assert PMCheckup.query.count() == 0
    assert env.sent[0]["subject"] == "[PM] Automatic checkups could not run"


def test_shared_installation_uses_the_linked_hospitals_servers(env):
    sjh = Hospital(name="SJH", active=True, products=[env.pacs])
    db.session.add_all([sjh, SharedInstallation(name="s", product_id=env.pacs.id, hospitals=[env.pf, sjh])])
    db.session.commit()
    env.services = [disk("C", 34), service("Service VuePACS"), backup()]
    assert "SJH: submitted" in env.run().output


def test_pages_show_automatic_checkups_and_pattern_is_validated(env):
    env.services = [disk("C", 34), service("Service VuePACS"), backup()]
    env.run()
    client = login(env)
    checkup_id = PMCheckup.query.one().id
    for path in ("/pm/", f"/pm/{checkup_id}", f"/pm/{checkup_id}/print"):
        assert "Checkmk (automatic)" in client.get(path).text, path
    assert client.get(f"/pm/{checkup_id}/export.xlsx").status_code == 200
    check = PMCheck.query.filter_by(name="DB backup").one()
    form = {"name": "DB backup", "active": "on", "product_ids": env.pacs.id}
    r = client.post(f"/pm/admin/checks/{check.id}/edit", data={**form, "checkmk_services": "(("})
    assert "not a valid pattern" in r.text
    client.post(f"/pm/admin/checks/{check.id}/edit", data={**form, "checkmk_services": "^DB backup"})
    db.session.refresh(check)
    assert check.checkmk_services == "^DB backup"
