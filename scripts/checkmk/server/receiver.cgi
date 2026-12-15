#!/usr/bin/python3 -I
"""Stores the Checkmk agent output that a server sends about itself.

POST, gzip body, "Authorization: Bearer <key>". The key decides which host the data
belongs to, so a server can only ever report about itself. Keys are stored as SHA-256:
~/etc/agent_push/keys/<sha256 of the key> contains the Checkmk host name.

A CGI program on purpose: as a WSGI script it would share the web server's Python with
the Checkmk GUI, and that breaks the GUI ("PyO3 modules do not yet support subinterpreters").
"""
import hashlib
import os
import re
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(os.environ.get("OMD_ROOT") or __file__.split("/local/")[0])
KEYS = ROOT / "etc/agent_push/keys"
DATA = ROOT / "var/agent_push"
MAX_BODY = 10 * 1024 * 1024
MAX_TEXT = 60 * 1024 * 1024
HOST_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,239}")


def without_piggyback(data: bytes) -> bytes:
    """Drops <<<<other host>>>> blocks: they would be data about someone else."""
    out, foreign = [], False
    for line in data.splitlines(keepends=True):
        if line.startswith(b"<<<<"):
            foreign = not line.startswith(b"<<<<>>>>")
            continue
        if not foreign:
            out.append(line)
    return b"".join(out)


def handle(environ) -> tuple[str, str]:
    if environ["REQUEST_METHOD"] != "POST":
        return "405 Method Not Allowed", "POST only"
    scheme, _, key = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        return "401 Unauthorized", "missing key"
    key_file = KEYS / hashlib.sha256(key.strip().encode()).hexdigest()
    try:
        host = key_file.read_text().strip()
    except FileNotFoundError:
        return "401 Unauthorized", "unknown key"
    if not HOST_NAME.fullmatch(host):
        return "500 Internal Server Error", "bad host name for this key"

    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if not 0 < length <= MAX_BODY:
        return "413 Request Entity Too Large", "body missing or too large"
    unzip = zlib.decompressobj(31)
    try:
        data = unzip.decompress(sys.stdin.buffer.read(length), MAX_TEXT)
    except zlib.error:
        return "400 Bad Request", "body is not gzip"
    if not unzip.eof:
        return "400 Bad Request", "incomplete or too large"
    data = without_piggyback(data.removeprefix(b"\xef\xbb\xbf"))
    if not data.startswith(b"<<<check_mk"):
        return "400 Bad Request", "not Checkmk agent output"

    DATA.mkdir(mode=0o770, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, DATA / host)   # the reader never sees half a file
    except BaseException:
        os.unlink(tmp)
        raise
    return "200 OK", f"accepted for {host}"


if __name__ == "__main__":
    try:
        status, text = handle(os.environ)
    except Exception as exc:
        print(f"agent push: {exc!r}", file=sys.stderr)   # the web server's error log
        status, text = "500 Internal Server Error", "could not store the data"
    sys.stdout.write(f"Status: {status}\r\nContent-Type: text/plain\r\n\r\n{text}\n")
