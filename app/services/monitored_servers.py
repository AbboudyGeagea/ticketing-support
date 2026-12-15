"""Which hospital/product a Checkmk alert belongs to (see MonitoredServer)."""
import csv
import ipaddress
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.hospital import Hospital
from app.models.monitored_server import MonitoredServer
from app.models.product import Product
from app.models.ticket import Ticket

CSV_COLUMNS = ("hostname", "ip", "hospital", "product", "description", "rustdesk_id")


class MappingImportError(ValueError):
    """The CSV has problems; .problems lists them. Nothing was imported."""

    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def find_mapped(hostname: str, ip: str) -> MonitoredServer | None:
    """The mapped server for this alert: hostname + IP, else the IP alone when
    exactly one mapped server has it (Checkmk may know it by another name)."""
    hostname = hostname.strip().lower()
    servers = (MonitoredServer.query
               .filter(MonitoredServer.ip == ip, MonitoredServer.hospital_id.isnot(None))
               .all())
    for server in servers:
        if server.hostname == hostname:
            return server
    return servers[0] if ip and len(servers) == 1 else None


def register_unmapped(hostname: str, ip: str) -> MonitoredServer | None:
    """List an unknown server in the admin page so someone can map it."""
    hostname = hostname.strip().lower()
    query = MonitoredServer.query.filter_by(hostname=hostname, ip=ip)
    server = query.first()
    if server is None:
        try:
            with db.session.begin_nested():
                server = MonitoredServer(hostname=hostname, ip=ip)
                db.session.add(server)
        except IntegrityError:  # another alert registered it at the same moment
            server = query.first()
    return server


def move_open_tickets(servers) -> int:
    """Re-file open Checkmk tickets under their server's current mapping."""
    from app.services.checkmk_alerts import CLOSED_STATUSES, SOURCE

    wanted = {s.id for s in servers}
    moved = 0
    tickets = Ticket.query.filter(Ticket.source == SOURCE, Ticket.alert_key.isnot(None),
                                  Ticket.status.notin_(CLOSED_STATUSES)).all()
    for ticket in tickets:
        parts = ticket.alert_key.split("|", 2)  # host|ip|service
        if len(parts) != 3:
            continue
        server = find_mapped(parts[0], parts[1])
        if server is None or server.id not in wanted:
            continue
        if (ticket.hospital_id, ticket.product_id) != (server.hospital_id, server.product_id):
            ticket.hospital_id, ticket.product_id = server.hospital_id, server.product_id
            moved += 1
    return moved


def import_csv(path: str, dry_run: bool = False, create_products: bool = False) -> dict:
    """Load CSV_COLUMNS rows, updating servers that already exist. All or
    nothing: any bad row raises MappingImportError. Blank cells keep existing values.

    create_products adds products that do not exist yet. They are not linked to
    the hospitals, which would put them in the PM checkups and ticket forms."""
    hospitals = _by_name(Hospital)
    products = _by_name(Product)
    problems, rows, seen, new_products = [], [], set(), {}

    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = {"hostname", "ip", "hospital"} - set(reader.fieldnames or [])
        if missing:
            raise MappingImportError([f"missing column(s): {', '.join(sorted(missing))}"])
        for raw in reader:
            line = reader.line_num
            row = {c: (raw.get(c) or "").strip() for c in CSV_COLUMNS}
            if not any(row.values()):
                continue
            row["hostname"] = row["hostname"].lower()
            try:
                ipaddress.ip_address(row["ip"])
            except ValueError:
                problems.append(f"line {line}: invalid IP {row['ip']!r}")
            if row["hospital"].lower() not in hospitals:
                problems.append(f"line {line}: no hospital named {row['hospital']!r}")
            if row["product"] and row["product"].lower() not in products:
                if create_products:
                    new_products.setdefault(row["product"].lower(), row["product"][:200])
                else:
                    problems.append(f"line {line}: no product named {row['product']!r}")
            key = (row["hostname"], row["ip"])
            if key in seen:
                problems.append(f"line {line}: duplicate {row['hostname']} {row['ip']}")
            seen.add(key)
            rows.append(row)
    if problems:
        raise MappingImportError(problems)

    for key, name in new_products.items():
        product = Product(name=name, active=True)
        db.session.add(product)
        db.session.flush()
        products[key] = product.id

    result = {"created": 0, "updated": 0, "moved_tickets": 0,
              "new_products": sorted(new_products.values())}
    servers = []
    for row in rows:
        server = MonitoredServer.query.filter_by(hostname=row["hostname"], ip=row["ip"]).first()
        if server is None:
            server = MonitoredServer(hostname=row["hostname"], ip=row["ip"])
            db.session.add(server)
            result["created"] += 1
        else:
            result["updated"] += 1
        server.hospital_id = hospitals[row["hospital"].lower()]
        if row["product"]:
            server.product_id = products[row["product"].lower()]
        server.description = row["description"][:200] or server.description
        server.rustdesk_id = row["rustdesk_id"][:50] or server.rustdesk_id
        servers.append(server)
    db.session.flush()
    result["moved_tickets"] = move_open_tickets(servers)
    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()
    return result


def _by_name(model) -> dict:
    return {name.strip(): id_ for id_, name in db.session.query(model.id, func.lower(model.name))}


def touch(server: MonitoredServer | None) -> None:
    if server is not None:
        server.last_alert_at = datetime.utcnow()
