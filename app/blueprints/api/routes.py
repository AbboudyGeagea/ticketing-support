"""Machine-to-machine JSON API under /api/v1. No session, no CSRF (the
blueprint is exempted in create_app); each endpoint authenticates its own way.

POST /api/v1/licenses/validate - the Licensed installer's online license check
(protocol 1, see app/services/license_validation.py). Published to customers
as https://support.intermedic.com:8080/api/v1/licenses/validate: nginx's
port-8080 server exposes only this path.

POST /api/v1/alerts/checkmk - Checkmk notifications become tickets (see
app/services/checkmk_alerts.py). Accepted only from CHECKMK_ALLOWED_IPS, and
with "Authorization: Bearer <CHECKMK_TOKEN>" when that token is set.
"""
import hmac
import ipaddress
import logging

from flask import current_app, jsonify, request
from sqlalchemy.exc import SQLAlchemyError

from app.blueprints.api import bp
from app.extensions import db, limiter
from app.models.license_validation import LicenseValidationLog, RevokedLicense
from app.services import checkmk_alerts
from app.services import license_validation as lv

log = logging.getLogger(__name__)

# The installer caps a license at 64 KiB; the envelope adds very little.
MAX_REQUEST_BYTES = 80 * 1024


def _client_ip() -> str:
    # nginx overwrites X-Real-IP with the real peer address, and gunicorn is
    # bound to 127.0.0.1, so the header cannot be supplied by a client. Without
    # it every request would share nginx's address (no ProxyFix in this app).
    return request.headers.get("X-Real-IP") or request.remote_addr or ""


def _clip(value, length: int):
    return value[:length] if isinstance(value, str) else None


def _json(payload: dict, status: int = 200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def _record(license_data, machine, license_type, decision, reason, digest, signature) -> None:
    """Audit row for the decision. A logging failure never changes the answer."""
    license_data = license_data if isinstance(license_data, dict) else {}
    machine = machine if isinstance(machine, dict) else {}
    license_format = license_data.get("format")
    try:
        db.session.add(LicenseValidationLog(
            client_ip=_clip(_client_ip(), 45),
            decision=decision,
            reason_code=reason,
            license_format=license_format if type(license_format) is int and abs(license_format) < 2**31 else None,
            license_type=_clip(license_type, 20),
            license_hostname=_clip(license_data.get("hostname"), 255),
            license_mac=_clip(license_data.get("mac"), 64),
            machine_hostname=_clip(machine.get("hostname"), 255),
            license_sha256=digest,
            signature=signature,
        ))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        log.exception("Could not record license validation")


@bp.route("/licenses/validate", methods=["POST"])
@limiter.limit("30 per minute", key_func=_client_ip)
def validate_license():
    if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
        return _json({"error": "request_too_large"}, 413)

    body = request.get_json(silent=True)
    try:
        nonce, digest = lv.parse_envelope(body)
    except lv.EnvelopeError:
        # Nothing to bind an answer to; the installer fails closed on any 4xx.
        return _json({"error": "bad_request"}, 400)

    license_data, machine = body.get("license"), body.get("machine")
    try:
        public_key = lv.public_key_from_hex(current_app.config.get("LICENSE_PUBLIC_KEY"))
    except ValueError:
        log.error("LICENSE_PUBLIC_KEY is misconfigured")
        return _json({"error": "unavailable"}, 503)

    license_type, reason = lv.check_license(license_data, machine, public_key, lv.earliest_today())
    signature = lv.normalize_signature(license_data.get("signature")) if isinstance(license_data, dict) else None

    if reason is None:
        try:
            revoked = db.session.query(RevokedLicense.id).filter_by(signature=signature).first() is not None
        except SQLAlchemyError:
            db.session.rollback()
            log.exception("License revocation lookup failed")
            # 5xx = "service unavailable": a temporary license may then install
            # offline until its signed expiry; a permanent-online one may not.
            return _json({"error": "unavailable"}, 503)
        if revoked:
            reason = lv.REVOKED

    decision = "ack" if reason is None else "rej"
    _record(license_data, machine, license_type, decision, reason, digest, signature)
    log.info("License validation %s (%s) for %s, type %s", decision, reason or "ok",
             _clip(license_data.get("hostname"), 255) if isinstance(license_data, dict) else None,
             license_type)

    payload = {"protocol": lv.PROTOCOL, "nonce": nonce, "license_sha256": digest, "decision": decision}
    if reason:
        payload["reason_code"] = reason
    return _json(payload)


def _ip_allowed(ip: str, allowed: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in allowed.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            log.error("CHECKMK_ALLOWED_IPS has an invalid entry: %r", entry)
    return False


def _checkmk_authorized() -> bool:
    if not _ip_allowed(_client_ip(), current_app.config.get("CHECKMK_ALLOWED_IPS", "")):
        return False
    token = current_app.config.get("CHECKMK_TOKEN", "")
    if not token:
        return True
    sent = request.headers.get("Authorization", "")
    return hmac.compare_digest(sent.encode(), f"Bearer {token}".encode())


@bp.route("/alerts/checkmk", methods=["POST"])
def checkmk_alert():
    if not _checkmk_authorized():
        log.warning("Checkmk alert refused from %s", _client_ip())
        return _json({"error": "forbidden"}, 403)
    if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
        return _json({"error": "request_too_large"}, 413)

    try:
        alert = checkmk_alerts.parse_alert(request.get_json(silent=True))
        result, ticket = checkmk_alerts.handle_alert(alert)
    except checkmk_alerts.AlertError as exc:
        db.session.rollback()
        log.warning("Checkmk alert rejected (%s): %s", exc.code, request.get_data(as_text=True)[:1000])
        status = 422 if exc.code == "unknown_location" else 400
        return _json({"error": exc.code}, status)
    except SQLAlchemyError:
        db.session.rollback()
        log.exception("Checkmk alert could not be saved")
        return _json({"error": "unavailable"}, 503)

    log.info("Checkmk %s %s/%s -> %s %s", alert.notification_type, alert.host,
             alert.service or "-", result, ticket.ref if ticket else "-")
    return _json({"result": result, "ticket": ticket.ref if ticket else None})
