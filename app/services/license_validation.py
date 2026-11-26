"""Server side of the Licensed-installer validation protocol, protocol 1.

The RAYBURN / Orthanc Tools Licensed installer (orthanc-tools-web
dist_build/license_gate.py) POSTs the selected license to
POST /api/v1/licenses/validate before it copies any files; the full contract is
orthanc-tools-web/docs/license-validation-protocol.md. This module only decides
whether a license passes the checks that do not need the database; the route in
app/blueprints/api handles HTTP, the revocation list and the audit log.

It re-implements, independently of the client, exactly what LicenseGenerator
signs and app/licensing.py verifies:
    format 5: "RAYBURN-LICENSE|5|<hostname>|<mac>|<expires>|<license_type>"
    format 4: "RAYBURN-LICENSE|4|<hostname>|<mac>|<expires>"
"""
import re
from datetime import date, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROTOCOL = 1

# The public half of CureHealthTech's license signing key - the same value as
# PUBLIC_KEY in the product's app/licensing.py and license_gate.py. Overridable
# with the LICENSE_PUBLIC_KEY setting (64 hex characters). Never put the
# private key on this server: verifying needs only this half.
DEFAULT_PUBLIC_KEY_HEX = "15f062e11e8b11c98e1fe70de38134612d14a02ff22b2cc93be20f22f7b4277b"

LICENSE_TYPES = {"permanent_online", "permanent_offline", "temporary"}
MAX_MACS = 64

_HEX64 = re.compile(r"[0-9a-f]{64}")
_DATE8 = re.compile(r"\d{8}")

# Non-sensitive reason codes returned with "rej". The installer never shows
# server text, so these are for our own log and support conversations.
MALFORMED_LICENSE = "malformed_license"
MALFORMED_MACHINE = "malformed_machine"
UNSUPPORTED_FORMAT = "unsupported_format"
INVALID_SIGNATURE = "invalid_signature"
EXPIRED = "expired"
HOSTNAME_MISMATCH = "hostname_mismatch"
MAC_MISMATCH = "mac_mismatch"
REVOKED = "revoked"


class EnvelopeError(ValueError):
    """The protocol, nonce or digest is unusable, so no answer can be bound to
    the request: the route replies 400, which the installer treats as fail-closed."""


def parse_envelope(body) -> tuple[str, str]:
    """(nonce, license_sha256) from a request body, or EnvelopeError."""
    if not isinstance(body, dict):
        raise EnvelopeError("body is not a JSON object")
    protocol = body.get("protocol")
    if type(protocol) is not int or protocol != PROTOCOL:  # rejects True, 1.0, "1"
        raise EnvelopeError("unsupported protocol")
    nonce, digest = body.get("nonce"), body.get("license_sha256")
    if not (isinstance(nonce, str) and _HEX64.fullmatch(nonce)):
        raise EnvelopeError("nonce must be 64 lowercase hex characters")
    if not (isinstance(digest, str) and _HEX64.fullmatch(digest)):
        raise EnvelopeError("license_sha256 must be 64 lowercase hex characters")
    return nonce, digest


def public_key_from_hex(value: str | None) -> bytes:
    key = bytes.fromhex((value or DEFAULT_PUBLIC_KEY_HEX).strip())
    if len(key) != 32:
        raise ValueError("LICENSE_PUBLIC_KEY must be 32 bytes (64 hex characters)")
    return key


def signed_payload(license_format: int, hostname: str, mac: str, expires: str,
                   license_type: str | None) -> bytes:
    if license_format == 4:
        return f"RAYBURN-LICENSE|4|{hostname}|{mac}|{expires}".encode("utf-8")
    return f"RAYBURN-LICENSE|5|{hostname}|{mac}|{expires}|{license_type}".encode("utf-8")


_SIGNATURE = re.compile(r"[0-9a-fA-F]{128}")


def normalize_signature(value) -> str | None:
    """The canonical (lowercase) spelling of a 64-byte hex signature, else None.
    This is the key of the revocation list."""
    if isinstance(value, str) and _SIGNATURE.fullmatch(value):
        return value.lower()
    return None


def mac_key(value: str) -> str:
    """A MAC reduced to its hex digits, as the installer compares them."""
    return re.sub(r"[^0-9a-f]", "", value.lower())


def earliest_today(now: datetime | None = None) -> date:
    """Today's date in the westernmost time zone (UTC-12).

    The installer compares the expiry with the site PC's local date. Using the
    zone that is furthest behind means a license still valid somewhere on
    earth is never rejected here for time zone reasons alone; the client's own
    local check is the strict one."""
    return ((now or datetime.utcnow()) - timedelta(hours=12)).date()


def check_license(license_data, machine, public_key: bytes, today: date) -> tuple[str | None, str | None]:
    """(license_type, reason_code) for the request's "license" and "machine".

    reason_code None means the license passes signature, type/expiry,
    expiry date and machine binding; the caller still applies revocation.
    license_type is None when the license is too malformed to tell."""
    if not isinstance(license_data, dict):
        return None, MALFORMED_LICENSE

    license_format = license_data.get("format")
    if type(license_format) is not int or license_format not in (4, 5):
        return None, UNSUPPORTED_FORMAT

    hostname = license_data.get("hostname")
    mac = license_data.get("mac")
    expires = license_data.get("expires")
    signature_hex = license_data.get("signature")
    if not all(isinstance(v, str) for v in (hostname, mac, expires, signature_hex)):
        return None, MALFORMED_LICENSE
    if not hostname.strip() or not mac.strip():
        return None, MALFORMED_LICENSE

    if license_format == 4:
        license_type = "temporary" if expires else "permanent_offline"
    else:
        license_type = license_data.get("license_type")
        if not isinstance(license_type, str) or license_type not in LICENSE_TYPES:
            return None, MALFORMED_LICENSE
        if (license_type == "temporary") != bool(expires):
            return license_type, MALFORMED_LICENSE

    expiry = None
    if expires:
        try:
            if not _DATE8.fullmatch(expires):
                raise ValueError
            expiry = datetime.strptime(expires, "%Y%m%d").date()
        except ValueError:
            return license_type, MALFORMED_LICENSE

    # Exactly 128 hex digits: bytes.fromhex alone would also accept spaces,
    # giving one license several spellings and slipping past the revocation
    # list, which matches on normalize_signature().
    if normalize_signature(signature_hex) is None:
        return license_type, INVALID_SIGNATURE
    signature = bytes.fromhex(signature_hex)
    payload = signed_payload(license_format, hostname, mac, expires, license_type)
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
    except InvalidSignature:
        return license_type, INVALID_SIGNATURE

    if expiry is not None and expiry < today:
        return license_type, EXPIRED

    if not isinstance(machine, dict):
        return license_type, MALFORMED_MACHINE
    machine_hostname = machine.get("hostname")
    machine_macs = machine.get("macs")
    if (not isinstance(machine_hostname, str) or not isinstance(machine_macs, list)
            or len(machine_macs) > MAX_MACS or not all(isinstance(m, str) for m in machine_macs)):
        return license_type, MALFORMED_MACHINE
    if hostname.strip().casefold() != machine_hostname.strip().casefold():
        return license_type, HOSTNAME_MISMATCH
    if mac_key(mac) not in {mac_key(m) for m in machine_macs}:
        return license_type, MAC_MISMATCH

    return license_type, None
