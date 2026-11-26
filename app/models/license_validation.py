"""Licensed-installer validation: the audit log of every decision, and the
revocation list that turns a validly signed license into a "rej".

Only license and machine identity are stored - the protocol never carries
patient data."""
from datetime import datetime

from app.extensions import db


class LicenseValidationLog(db.Model):
    __tablename__ = "license_validation_logs"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    client_ip = db.Column(db.String(45))
    decision = db.Column(db.String(3), nullable=False)  # "ack" / "rej"
    reason_code = db.Column(db.String(40))
    license_format = db.Column(db.Integer)
    license_type = db.Column(db.String(20))
    license_hostname = db.Column(db.String(255))
    license_mac = db.Column(db.String(64))
    machine_hostname = db.Column(db.String(255))
    license_sha256 = db.Column(db.String(64))
    signature = db.Column(db.String(128), index=True)


class RevokedLicense(db.Model):
    """A license is identified by its Ed25519 signature: deterministic, so the
    same machine + type + expiry always has the same one, and unique to it."""
    __tablename__ = "revoked_licenses"

    id = db.Column(db.Integer, primary_key=True)
    signature = db.Column(db.String(128), unique=True, nullable=False)
    hostname = db.Column(db.String(255))
    mac = db.Column(db.String(64))
    note = db.Column(db.String(500))
    revoked_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
