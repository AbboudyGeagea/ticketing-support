from datetime import datetime
from app.extensions import db


class MonitoredServer(db.Model):
    """A server watched by Checkmk and the hospital/product its alerts belong to.

    Identified by hostname + IP: cloned servers share a hostname (pfpacs exists
    at several clients). Rows with no hospital are servers that sent an alert
    before anyone mapped them.
    """
    __tablename__ = "monitored_servers"
    __table_args__ = (db.UniqueConstraint("ip", "hostname", name="uq_monitored_servers_ip_hostname"),)

    id = db.Column(db.Integer, primary_key=True)
    hostname = db.Column(db.String(200), nullable=False, default="")  # always lower case; "" = any
    ip = db.Column(db.String(64), nullable=False, default="")
    description = db.Column(db.String(200), nullable=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey("hospitals.id", ondelete="SET NULL"), nullable=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    rustdesk_id = db.Column(db.String(50), nullable=True)  # copied to the alert's ticket
    last_alert_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    hospital = db.relationship("Hospital")
    product = db.relationship("Product")

    def __repr__(self):
        return f"<MonitoredServer {self.hostname or '*'} {self.ip}>"
