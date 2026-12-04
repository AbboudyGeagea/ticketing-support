from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect
from flask import request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address


def client_ip() -> str:
    # nginx overwrites X-Real-IP with the real peer address and gunicorn only
    # listens behind it. Without this every visitor shares nginx's address, so
    # one user's requests used up the rate limit for everyone.
    return request.headers.get("X-Real-IP") or get_remote_address() or ""


db = SQLAlchemy()
login_manager = LoginManager()
migrate = Migrate()
csrf = CSRFProtect()
limiter = Limiter(key_func=client_ip, default_limits=[])
