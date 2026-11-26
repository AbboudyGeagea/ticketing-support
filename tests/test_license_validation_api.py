"""POST /api/v1/licenses/validate - protocol 1 of the Licensed installer.

Licenses are signed with a throwaway key; the app is pointed at its public
half through LICENSE_PUBLIC_KEY. Runs on in-memory SQLite, no Redis.
"""
import hashlib
import json
import os
import secrets
import tempfile
from datetime import datetime, timedelta

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["UPLOAD_FOLDER"] = os.path.join(tempfile.gettempdir(), "ticketing-test-uploads")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.license_validation import LicenseValidationLog, RevokedLicense  # noqa: E402

URL = "/api/v1/licenses/validate"
PRIVATE_KEY = Ed25519PrivateKey.generate()
PUBLIC_HEX = PRIVATE_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


@pytest.fixture
def client():
    app = create_app()
    app.config.update(TESTING=True, LICENSE_PUBLIC_KEY=PUBLIC_HEX)
    limiter.enabled = False
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()
    limiter.enabled = True


def make_license(license_type="permanent_online", hostname="SITE-PC", mac="00:11:22:33:44:55",
                 expires=None, fmt=5, key=PRIVATE_KEY):
    if expires is None:
        expires = (datetime.now() + timedelta(days=10)).strftime("%Y%m%d") if license_type == "temporary" else ""
    if fmt == 4:
        payload = f"RAYBURN-LICENSE|4|{hostname}|{mac}|{expires}"
        data = {"format": 4, "hostname": hostname, "mac": mac, "expires": expires}
    else:
        payload = f"RAYBURN-LICENSE|5|{hostname}|{mac}|{expires}|{license_type}"
        data = {"format": 5, "hostname": hostname, "mac": mac, "expires": expires, "license_type": license_type}
    data["signature"] = key.sign(payload.encode("utf-8")).hex()
    return data


def request_body(license_data, hostname="SITE-PC", macs=("001122334455",)):
    raw = json.dumps(license_data, indent=2).encode("utf-8")
    return {
        "protocol": 1,
        "nonce": secrets.token_hex(32),
        "license_sha256": hashlib.sha256(raw).hexdigest(),
        "license": license_data,
        "machine": {"hostname": hostname, "macs": macs if isinstance(macs, str) else list(macs)},
    }


def post(client, body):
    return client.post(URL, data=json.dumps(body, separators=(",", ":")),
                       headers={"Content-Type": "application/json", "Accept": "application/json"})


def assert_bound(response, body, decision):
    assert response.status_code == 200
    assert response.mimetype == "application/json"  # the installer checks this exactly
    result = response.get_json()
    assert result["protocol"] == 1
    assert result["nonce"] == body["nonce"]
    assert result["license_sha256"] == body["license_sha256"]
    assert result["decision"] == decision
    return result


@pytest.mark.parametrize("license_type", ["permanent_online", "permanent_offline", "temporary"])
def test_valid_license_is_acked_and_logged(client, license_type):
    body = request_body(make_license(license_type))
    result = assert_bound(post(client, body), body, "ack")
    assert "reason_code" not in result
    row = LicenseValidationLog.query.one()
    assert (row.decision, row.license_type, row.license_hostname) == ("ack", license_type, "SITE-PC")
    assert row.license_sha256 == body["license_sha256"]


def test_format4_temporary_license_is_acked(client):
    body = request_body(make_license("temporary", fmt=4))
    assert_bound(post(client, body), body, "ack")


def test_hostname_and_mac_match_like_the_installer(client):
    body = request_body(make_license(), hostname="site-pc", macs=["AABBCCDDEEFF", "00-11-22-33-44-55"])
    assert_bound(post(client, body), body, "ack")


@pytest.mark.parametrize("mutate, reason", [
    (lambda d: d.update(license_type="permanent_offline"), "invalid_signature"),  # type is signed
    (lambda d: d.update(hostname="OTHER-PC"), "invalid_signature"),
    (lambda d: d.update(signature="00" * 64), "invalid_signature"),
    (lambda d: d.update(signature=" ".join([d["signature"][:2], d["signature"][2:]])), "invalid_signature"),
    (lambda d: d.update(format=6), "unsupported_format"),
    (lambda d: d.update(format=True), "unsupported_format"),
    (lambda d: d.pop("mac"), "malformed_license"),
    (lambda d: d.update(expires="20991231"), "malformed_license"),  # permanent with expiry
])
def test_tampered_license_is_rejected(client, mutate, reason):
    data = make_license()
    mutate(data)
    body = request_body(data)
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == reason


def test_wrong_signing_key_is_rejected(client):
    body = request_body(make_license(key=Ed25519PrivateKey.generate()))
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == "invalid_signature"


def test_expired_temporary_license_is_rejected(client):
    expired = (datetime.utcnow() - timedelta(days=3)).strftime("%Y%m%d")
    body = request_body(make_license("temporary", expires=expired))
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == "expired"


def test_temporary_license_on_its_last_day_is_acked(client):
    today = datetime.utcnow().strftime("%Y%m%d")
    body = request_body(make_license("temporary", expires=today))
    assert_bound(post(client, body), body, "ack")


@pytest.mark.parametrize("hostname, macs, reason", [
    ("OTHER-PC", ["001122334455"], "hostname_mismatch"),
    ("SITE-PC", ["aabbccddeeff"], "mac_mismatch"),
    ("SITE-PC", "001122334455", "malformed_machine"),
])
def test_machine_binding(client, hostname, macs, reason):
    body = request_body(make_license(), hostname=hostname, macs=macs)
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == reason


def test_revoked_license_is_rejected(client):
    data = make_license()
    db.session.add(RevokedLicense(signature=data["signature"].lower(), note="test"))
    db.session.commit()
    data["signature"] = data["signature"].upper()  # same license, other spelling
    body = request_body(data)
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == "revoked"


@pytest.mark.parametrize("mutate", [
    lambda b: b.update(protocol=2),
    lambda b: b.update(protocol=True),
    lambda b: b.update(nonce="ABC"),
    lambda b: b.update(nonce=b["nonce"].upper()),
    lambda b: b.pop("license_sha256"),
])
def test_unbindable_request_gets_400(client, mutate):
    body = request_body(make_license())
    mutate(body)
    response = post(client, body)
    assert response.status_code == 400
    assert LicenseValidationLog.query.count() == 0


def test_non_json_body_gets_400(client):
    assert client.post(URL, data="nope", content_type="text/plain").status_code == 400


def test_no_csrf_token_needed_and_get_not_allowed(client):
    client.application.config["WTF_CSRF_ENABLED"] = True
    body = request_body(make_license())
    assert_bound(post(client, body), body, "ack")
    assert client.get(URL).status_code == 405


def test_revoke_cli_by_file(client, tmp_path):
    data = make_license()
    path = tmp_path / "SITE-PC.lic"
    path.write_text(json.dumps(data), encoding="utf-8")
    runner = client.application.test_cli_runner()
    result = runner.invoke(args=["license-revoke", "--file", str(path), "--note", "contract ended"])
    assert result.exit_code == 0, result.output
    body = request_body(data)
    assert assert_bound(post(client, body), body, "rej")["reason_code"] == "revoked"
    result = runner.invoke(args=["license-unrevoke", "--signature", data["signature"]])
    assert result.exit_code == 0, result.output
    body = request_body(data)
    assert_bound(post(client, body), body, "ack")
