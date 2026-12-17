import os
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()


class Config:
    _secret = os.environ.get("SECRET_KEY")
    if not _secret:
        raise RuntimeError(
            "SECRET_KEY environment variable is not set. "
            "Generate one with: python scripts/generate-secret-key.py"
        )
    SECRET_KEY = _secret

    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", "postgresql://ticketing_user:password@localhost/ticketing_db"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Microsoft Graph API (inbound + outbound email)
    AZURE_TENANT_ID = os.environ.get("AZURE_TENANT_ID")
    AZURE_CLIENT_ID = os.environ.get("AZURE_CLIENT_ID")
    AZURE_CLIENT_SECRET = os.environ.get("AZURE_CLIENT_SECRET")
    O365_MAILBOX = os.environ.get("O365_MAILBOX")

    # Celery / Redis
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/0")
    RATELIMIT_STORAGE_URI = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")

    EMAIL_POLL_INTERVAL_SECONDS = int(os.environ.get("EMAIL_POLL_INTERVAL_SECONDS", 60))

    # Preventive maintenance: each hospital is due PM_INTERVAL_DAYS after its last
    # submitted checkup; agents get a heads-up PM_WARN_DAYS before, then daily once due
    PM_INTERVAL_DAYS = int(os.environ.get("PM_INTERVAL_DAYS", 30))
    PM_WARN_DAYS = int(os.environ.get("PM_WARN_DAYS", 7))

    # All timestamps are stored in UTC; this is the timezone used to display them.
    LOCAL_TZ_NAME = os.environ.get("LOCAL_TZ_NAME", "Asia/Beirut")

    # Hospital credentials vault
    CREDENTIAL_ENCRYPTION_KEY = os.environ.get("CREDENTIAL_ENCRYPTION_KEY", "")
    CREDENTIAL_MASTER_KEY = os.environ.get("CREDENTIAL_MASTER_KEY", "")

    # Licensed-installer online validation (POST /api/v1/licenses/validate).
    # Empty = the built-in CureHealthTech public key. Public key ONLY, never
    # the private signing key.
    LICENSE_PUBLIC_KEY = os.environ.get("LICENSE_PUBLIC_KEY", "")

    # Checkmk alerts -> tickets (POST /api/v1/alerts/checkmk).
    # Comma-separated IPs/CIDRs allowed to post; the token is optional.
    CHECKMK_ALLOWED_IPS = os.environ.get("CHECKMK_ALLOWED_IPS", "127.0.0.1,::1")
    CHECKMK_TOKEN = os.environ.get("CHECKMK_TOKEN", "")
    # Hospital name used when the server is not mapped (Admin > Monitored Servers)
    # and the alert's "location" matches no hospital name.
    CHECKMK_DEFAULT_HOSPITAL = os.environ.get("CHECKMK_DEFAULT_HOSPITAL", "")
    # Let the hospital's own users see Checkmk tickets in the portal and get
    # e-mails about them. Off: they contain server names and IPs.
    CHECKMK_VISIBLE_TO_CUSTOMERS = os.environ.get("CHECKMK_VISIBLE_TO_CUSTOMERS", "false").lower() == "true"

    # Automatic PM checkups (flask pm-auto) read service states from this API.
    # URL: https://<server>/<site>/check_mk/api/1.0, with a read-only automation user.
    CHECKMK_API_URL = os.environ.get("CHECKMK_API_URL", "")
    CHECKMK_API_USER = os.environ.get("CHECKMK_API_USER", "")
    CHECKMK_API_SECRET = os.environ.get("CHECKMK_API_SECRET", "")

    # File uploads
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", "/home/support/ticketing-support/uploads")
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB

    # App
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "https://support.intermedic.com")
    ITEMS_PER_PAGE = int(os.environ.get("ITEMS_PER_PAGE", 25))
    WTF_CSRF_ENABLED = True
    USE_BUNDLED_CSS = os.environ.get("USE_BUNDLED_CSS", "false").lower() == "true"

    # Session / cookie security
    # Browsers share cookies between ports, so another Flask app on the same host
    # overwrites "session" and login fails with "CSRF session token is missing".
    # Set a prefix when that applies. Changing it signs everyone out once.
    _cookie_prefix = os.environ.get("COOKIE_PREFIX", "")
    SESSION_COOKIE_NAME = _cookie_prefix + "session"
    REMEMBER_COOKIE_NAME = _cookie_prefix + "remember_token"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Set SECURE_COOKIES=true in production (behind HTTPS/Nginx)
    SESSION_COOKIE_SECURE = os.environ.get("SECURE_COOKIES", "false").lower() == "true"
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = os.environ.get("SECURE_COOKIES", "false").lower() == "true"
    PERMANENT_SESSION_LIFETIME = timedelta(
        days=int(os.environ.get("SESSION_LIFETIME_DAYS", 30))
    )
    # Allow agents to leave forms open for up to 8 hours without CSRF expiry
    WTF_CSRF_TIME_LIMIT = int(os.environ.get("CSRF_TIME_LIMIT", 28800))
