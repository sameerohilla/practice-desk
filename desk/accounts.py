"""Authentication, membership invitations, and disposable synthetic demo accounts."""

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import OrderedDict
from threading import Lock

from fastapi import HTTPException, Request

from . import store

SESSION = "desk_session"
DEMO_COOKIE = "desk_demo"
DURATION = 7 * 86400
DEMO_DURATION = 86400
SECURE = os.getenv("DESK_SECURE_COOKIES", "0") == "1"
PROFILES = {
    "owner": "Harbor & Finch · Owner",
    "meridian": "Harbor & Finch · Meridian accountant",
    "limited": "Harbor & Finch · Juniper client",
    "other": "Larkspur Practice · Owner",
}
SAMPLES = {
    "text": "04_OCR_And_Recovery/01_text_invoice.pdf",
    "scan": "04_OCR_And_Recovery/03_scanned_invoice.png",
    "rotated": "04_OCR_And_Recovery/timber_invoice_handwritten_rotated.jpg",
    "bad": "04_OCR_And_Recovery/corrupted_invoice_expected_failure.pdf",
    "recovery": "04_OCR_And_Recovery/01_text_invoice.pdf",
}
RATE = OrderedDict()
RATE_LOCK = Lock()


def limit(request, action, count, period=900):
    address = request.client.host if request.client else "local"
    key = action, address
    now = time.monotonic()
    with RATE_LOCK:
        history = [timestamp for timestamp in RATE.get(key, []) if now - timestamp < period]
        if len(history) >= count:
            raise HTTPException(429, "Too many attempts. Try again shortly.")
        RATE[key] = history + [now]
        RATE.move_to_end(key)
        while len(RATE) > 4096:
            RATE.popitem(last=False)


def email_address(email):
    result = email.strip().casefold()
    if len(result) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", result):
        raise HTTPException(422, "Enter a valid email address.")
    return result


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()


DUMMY_HASH = password_hash("timing-equalizer")


def valid_password(password, stored):
    salt, _ = stored.split(":", 1)
    return hmac.compare_digest(password_hash(password, bytes.fromhex(salt)), stored)


def new_session(connection, user, duration=DURATION):
    value = secrets.token_urlsafe(32)
    connection.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
    connection.execute("INSERT INTO sessions VALUES (?,?,?)", (store.digest(value.encode()), user,
                                                               int(time.time()) + duration))
    return value


def set_cookie(response, name, value, duration):
    response.set_cookie(name, value, max_age=duration, secure=SECURE, httponly=True, samesite="lax")


def identity(request: Request):
    token = request.cookies.get(SESSION)
    if token:
        with store.db() as connection:
            user = connection.execute("""
                SELECT u.id FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token=? AND s.expires>?
            """, (store.digest(token.encode()), time.time())).fetchone()
            if user:
                return user["id"]
    raise HTTPException(401, "Sign in to continue")


def accept_invitation(connection, token, user, email):
    invitation = connection.execute("""
        SELECT * FROM invitations WHERE token=? AND expires>? AND used=0 AND email=?
    """, (store.digest(token.encode()), time.time(), email)).fetchone()
    if not invitation:
        raise HTTPException(400, "This invitation is expired, used, or belongs to another email address.")
    firm_id = invitation["firm_id"]
    current = connection.execute("SELECT role FROM members WHERE firm_id=? AND user_id=?",
                                 (firm_id, user)).fetchone()
    if current and current["role"] != invitation["role"]:
        raise HTTPException(409, "The existing membership has a different role. Ask the firm administrator.")
    if current and current["role"] == "client" and connection.execute("""
        SELECT 1 FROM assignments a JOIN workspaces w ON w.id=a.workspace_id
        WHERE a.user_id=? AND w.firm_id=? AND a.workspace_id<>?
    """, (user, firm_id, invitation["workspace_id"])).fetchone():
        raise HTTPException(409, "Client accounts are limited to one workspace per firm.")
    if not current:
        connection.execute("INSERT INTO members VALUES (?,?,?)", (firm_id, user, invitation["role"]))
    if invitation["workspace_id"]:
        connection.execute("INSERT OR IGNORE INTO assignments VALUES (?,?)", (invitation["workspace_id"], user))
    connection.execute("UPDATE invitations SET used=1 WHERE token=?", (store.digest(token.encode()),))


def upload_media(name, content):
    suffix = name.rsplit(".", 1)[-1].lower()
    if suffix == "pdf" and content.lstrip().startswith(b"%PDF-"):
        return "application/pdf"
    if suffix == "png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if suffix in {"jpg", "jpeg"} and content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise HTTPException(415, "Upload a PDF, PNG, or JPEG with a matching file extension and signature.")


def setup_demo(connection, token):
    now = time.time()
    # The public demo can enqueue OCR work. Limit fresh packs independently of per-IP throttling.
    active = connection.execute("SELECT count(*) FROM demos WHERE profile='owner' AND expires>?", (now,)).fetchone()[0]
    if active >= int(os.getenv("DESK_DEMO_DAILY_PACKS", "40")):
        raise HTTPException(429, "Today's demo capacity has been reached. You can still create a practice.")
    key = store.digest(token.encode())
    primary, other = store.uid(), store.uid()
    connection.executemany("INSERT INTO firms(id,name) VALUES (?,?)", (
        (primary, "Harbor & Finch Accounting"), (other, "Larkspur Practice"),
    ))
    clients = {}
    folders = (("Juniper Transit", primary, "01_Juniper_Transit"),
               ("Meridian Venue Works", primary, "02_Meridian_Venue_Works"),
               ("Cedar Fulfilment", other, "03_Cedar_Fulfilment"))
    for label, firm, folder in folders:
        workspace = store.uid()
        clients[label] = workspace
        connection.execute("INSERT INTO workspaces(id,firm_id,name) VALUES (?,?,?)", (workspace, firm, label))
        # Text files get a head start so queries can run while OCR proceeds.
        for index, path in enumerate(sorted((store.ROOT / "fixtures" / folder).glob("*.pdf"))):
            raw = path.read_bytes()
            delay = 20 if "scan" in path.stem or "handwritten" in path.stem else 0
            store.enqueue(connection, workspace, path.name, "application/pdf", raw, now + index / 100 + delay)
    connection.execute("INSERT INTO workspaces(id,firm_id,name) VALUES (?,?,?)",
                       (store.uid(), primary, "OCR & Recovery Lab"))
    selected = {}
    accounts = (
        ("owner", "Avery Morgan", primary, "owner", None),
        ("meridian", "Jordan Lee", primary, "accountant", "Meridian Venue Works"),
        ("limited", "Riley Chen", primary, "client", "Juniper Transit"),
        ("other", "Morgan Ellis", other, "owner", None),
    )
    for profile, name, firm, role, client in accounts:
        user = store.uid()
        connection.execute("INSERT INTO users VALUES (?,?,?,?)",
                           (user, f"{profile}.{user}@demo.invalid", name, DUMMY_HASH))
        connection.execute("INSERT INTO members VALUES (?,?,?)", (firm, user, role))
        if client:
            connection.execute("INSERT INTO assignments VALUES (?,?)", (clients[client], user))
        connection.execute("INSERT INTO demos VALUES (?,?,?,?)", (key, profile, user, int(now) + DEMO_DURATION))
        selected[profile] = user
    return selected
