"""SQLite schema, transactions, and tenant-aware resource lookups."""

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parent.parent
DATABASE = Path(os.environ.get("DESK_DB", ROOT / "runtime" / "desk.sqlite3"))
ATTEMPTS = 3
MAX_FILE = 20 * 1024 * 1024
MAX_BATCH = 60 * 1024 * 1024
MAX_PAGES = 60
DEMO = os.getenv("DESK_DEMO", "1") == "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS firms (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, last_dispatch REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS members (
    firm_id TEXT REFERENCES firms(id), user_id TEXT REFERENCES users(id),
    role TEXT NOT NULL CHECK(role IN ('owner','admin','accountant','client')),
    PRIMARY KEY(firm_id, user_id)
);
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id), name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assignments (
    workspace_id TEXT REFERENCES workspaces(id), user_id TEXT REFERENCES users(id),
    PRIMARY KEY(workspace_id,user_id)
);
CREATE TABLE IF NOT EXISTS invitations (
    token TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id),
    workspace_id TEXT REFERENCES workspaces(id), email TEXT NOT NULL, role TEXT NOT NULL,
    expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS demos (
    token TEXT NOT NULL, profile TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id),
    expires INTEGER NOT NULL, PRIMARY KEY(token,profile)
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL, digest TEXT NOT NULL, media TEXT NOT NULL, size INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','processing','ready','failed')),
    stage TEXT NOT NULL DEFAULT 'extraction' CHECK(stage IN ('extraction','indexing')),
    attempts INTEGER NOT NULL DEFAULT 0, error TEXT, retryable INTEGER NOT NULL DEFAULT 0,
    demo_fault INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
    output TEXT, UNIQUE(workspace_id,digest)
);
CREATE INDEX IF NOT EXISTS document_queue ON documents(status,created);
CREATE TABLE IF NOT EXISTS originals (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE, content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS previews (
    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE, page INTEGER, content BLOB NOT NULL,
    PRIMARY KEY(document_id,page)
);
CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
    document_id UNINDEXED, page UNINDEXED, start_line UNINDEXED, end_line UNINDEXED,
    section, text, context UNINDEXED, tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS chat (
    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    user_id TEXT NOT NULL REFERENCES users(id), query TEXT NOT NULL, filter TEXT,
    revision INTEGER NOT NULL, result TEXT NOT NULL, created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_history ON chat(workspace_id,user_id,created);
"""

DOC_FIELDS = "id,name,media,size,status,stage,attempts,error,retryable,created,updated"


def connect():
    connection = sqlite3.connect(DATABASE, timeout=15, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def initialize():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with db() as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(SCHEMA)


@contextmanager
def db(write=False, snapshot=False):
    connection = connect()
    try:
        if write:
            connection.execute("BEGIN IMMEDIATE")
        elif snapshot:
            connection.execute("BEGIN")
        yield connection
        if connection.in_transaction:
            connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


def uid():
    return secrets.token_hex(12)


def digest(content):
    return hashlib.sha256(content).hexdigest()


def role(connection, user, firm):
    row = connection.execute(
        "SELECT role FROM members WHERE user_id=? AND firm_id=?", (user, firm)
    ).fetchone()
    if not row:
        raise HTTPException(404, "Firm not found")
    return row["role"]


def admin(connection, user, firm):
    if role(connection, user, firm) not in {"owner", "admin"}:
        raise HTTPException(403, "Firm administrator access required")


def workspace(connection, user, workspace_id):
    row = connection.execute("""
        SELECT w.*,m.role FROM workspaces w JOIN members m ON m.firm_id=w.firm_id
        WHERE w.id=? AND m.user_id=? AND (m.role IN ('owner','admin') OR EXISTS (
            SELECT 1 FROM assignments a WHERE a.workspace_id=w.id AND a.user_id=m.user_id
        ))
    """, (workspace_id, user)).fetchone()
    if not row:
        raise HTTPException(404, "Client workspace not found")
    return row


def document(connection, user, workspace_id, document_id, fields="*"):
    access = workspace(connection, user, workspace_id)
    row = connection.execute(f"SELECT {fields} FROM documents WHERE id=? AND workspace_id=?",
                             (document_id, workspace_id)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return access, row


def enqueue(connection, workspace_id, name, media, content, now, fault=False):
    checksum = digest(content)
    existing = connection.execute(
        f"SELECT {DOC_FIELDS} FROM documents WHERE workspace_id=? AND digest=?",
        (workspace_id, checksum),
    ).fetchone()
    if existing:
        return dict(existing) | {"duplicate": True}
    count = connection.execute("""
        SELECT count(*) FROM documents WHERE workspace_id=? AND (media='application/pdf')=?
    """, (workspace_id, media == "application/pdf")).fetchone()[0]
    if count >= 50:
        raise HTTPException(409, "This workspace has reached its limit of 50 files of this type")
    doc_id = uid()
    connection.execute("""
        INSERT INTO documents(id,workspace_id,name,digest,media,size,created,updated,demo_fault)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (doc_id, workspace_id, name, checksum, media, len(content), now, now, fault))
    connection.execute("INSERT INTO originals VALUES (?,?)", (doc_id, content))
    row = connection.execute(f"SELECT {DOC_FIELDS} FROM documents WHERE id=?", (doc_id,)).fetchone()
    return dict(row) | {"duplicate": False}
