"""Reads current service states from the Checkmk REST API (read-only)."""
import re
from dataclasses import dataclass, field

import requests
from flask import current_app

COLUMNS = ["host_name", "host_address", "host_state", "description", "state",
           "staleness", "plugin_output", "perf_data"]
STALE_AFTER = 1.5  # check intervals without a new result; Checkmk's own threshold


class CheckmkError(RuntimeError):
    """Checkmk could not be read."""


@dataclass
class Service:
    name: str
    state: int          # 0 OK, 1 WARN, 2 CRIT, 3 UNKNOWN
    output: str
    metrics: dict
    stale: bool         # no current result, or the host is down


@dataclass
class Host:
    name: str
    address: str
    services: list = field(default_factory=list)


def _metrics(raw) -> dict:
    """perf_data as {metric: value}; the API may send it parsed or as text."""
    if isinstance(raw, dict):
        pairs = raw.items()
    else:
        pairs = re.findall(r"(\S+?)=([^;\s]+)", str(raw or ""))
    out = {}
    for name, value in pairs:
        match = re.match(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", str(value))
        if match:
            out[name] = float(match.group())
    return out


def fetch_hosts() -> list[Host]:
    """Every monitored host with its services. Raises CheckmkError."""
    config = current_app.config
    url, user, secret = (config.get(k) for k in
                         ("CHECKMK_API_URL", "CHECKMK_API_USER", "CHECKMK_API_SECRET"))
    if not (url and user and secret):
        raise CheckmkError("CHECKMK_API_URL, CHECKMK_API_USER and CHECKMK_API_SECRET must be set.")
    try:
        response = requests.post(
            f"{url.rstrip('/')}/domain-types/service/collections/all",
            headers={"Authorization": f"Bearer {user} {secret}", "Accept": "application/json"},
            json={"columns": COLUMNS}, timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        hosts = {}
        for item in payload["value"]:
            row = item["extensions"]
            key = (row["host_name"], row["host_address"])
            host = hosts.setdefault(key, Host(*key))
            host.services.append(Service(
                name=row["description"], state=int(row["state"]), output=row["plugin_output"] or "",
                metrics=_metrics(row["perf_data"]),
                stale=int(row["host_state"]) != 0 or float(row["staleness"]) >= STALE_AFTER,
            ))
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        raise CheckmkError(f"Could not read Checkmk: {exc}") from exc
    return list(hosts.values())
