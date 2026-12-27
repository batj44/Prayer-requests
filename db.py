"""SQLite давхарга: data/prayer.db (WAL, 0600)."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

CATEGORIES = {
    "health": "Эрүүл мэнд",
    "family": "Гэр бүл",
    "work": "Ажил, санхүү",
    "faith": "Итгэл, сүнслэг амьдрал",
    "thanks": "Талархал",
    "other": "Бусад",
}
STATUSES = {"new": "Шинэ", "praying": "Залбирч байна", "answered": "Хариулагдсан"}
CHANNELS = ("discord", "email")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    username    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    contact     TEXT NOT NULL DEFAULT '',
    pw_hash     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('member','pastor')),
    active      INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    session_ver INTEGER NOT NULL DEFAULT 1,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS requests(
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    category     TEXT NOT NULL,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    confidential INTEGER NOT NULL DEFAULT 0 CHECK(confidential IN (0,1)),
    want_contact INTEGER NOT NULL DEFAULT 0 CHECK(want_contact IN (0,1)),
    status       TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','praying','answered')),
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_user ON requests(user_id, created_at);
CREATE INDEX IF NOT EXISTS requests_status ON requests(status, created_at);
CREATE TABLE IF NOT EXISTS outbox(
    id         INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    channel    TEXT NOT NULL CHECK(channel IN ('discord','email')),
    state      TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sent','failed','skipped')),
    attempts   INTEGER NOT NULL DEFAULT 0,
    next_at    INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    sent_at    INTEGER,
    UNIQUE(request_id, channel)
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, next_at);
"""


class TooManyRequests(Exception):
    """Нэг гишүүн богино хугацаанд хэт олон хүсэлт илгээсэн."""

    def __init__(self, retry_after: int):
        super().__init__("too many requests")
        self.retry_after = retry_after


def data_dir(cfg) -> Path:
    """Харьцангуй зам бол төслийн хавтаснаас тооцно (cwd-ээс хамаарахгүй)."""
    d = ROOT / Path(cfg.data_dir)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def connect(cfg) -> sqlite3.Connection:
    """Дуудалт бүрт ШИНЭ холболт: thread хооронд хуваалцахгүй, дуудсан тал нь хаана."""
    path = data_dir(cfg) / "prayer.db"
    # Файлыг sqlite-аас өмнө 0600-аар үүсгэнэ; -wal, -shm нь энэ эрхийг өвлөнө.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(cfg) -> None:
    conn = connect(cfg)
    try:
        os.chmod(data_dir(cfg) / "prayer.db", 0o600)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# --- хэрэглэгч ---
def user_for_login(conn, username: str):
    """pw_hash-тай цорын ганц хайлт; template руу дамжуулахгүй."""
    return conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()


def user_by_id(conn, uid: int):
    return conn.execute("SELECT id, name, username, contact, role, active, session_ver, created_at "
                        "FROM users WHERE id=?", (uid,)).fetchone()


def create_user(conn, name: str, username: str, contact: str, pw_hash: str, role: str = "member") -> int:
    """Нэр давхардвал sqlite3.IntegrityError."""
    with conn:
        return conn.execute(
            "INSERT INTO users(name, username, contact, pw_hash, role, created_at) VALUES(?,?,?,?,?,?)",
            (name, username, contact, pw_hash, role, int(time.time()))).lastrowid


def set_password(conn, username: str, pw_hash: str) -> bool:
    """session_ver нэмэгдэх тул хуучин бүх session дуусна."""
    with conn:
        return conn.execute("UPDATE users SET pw_hash=?, session_ver=session_ver+1 WHERE username=?",
                            (pw_hash, username)).rowcount == 1


def deactivate(conn, username: str) -> bool:
    with conn:
        return conn.execute("UPDATE users SET active=0, session_ver=session_ver+1 WHERE username=?",
                            (username,)).rowcount == 1


def list_users(conn):
    return conn.execute("SELECT id, name, username, role, active, created_at FROM users ORDER BY id").fetchall()


# --- хүсэлт ---
_REQ = "SELECT r.*, u.name AS user_name, u.contact AS contact FROM requests r JOIN users u ON u.id=r.user_id "


def create_request(conn, user_id: int, category: str, title: str, body: str,
                   confidential: bool, want_contact: bool, limits=()) -> int:
    """Хүсэлт ба хоёр outbox мөрийг НЭГ transaction-д бичнэ.

    limits: (дээд тоо, секунд) хосууд. Бичих түгжээн дотор тоолдог тул зэрэгцээ хүсэлтээр давахгүй.
    """
    now = int(time.time())
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for limit, per in limits:
            row = conn.execute("SELECT created_at FROM requests WHERE user_id=? AND created_at>? "
                               "ORDER BY created_at DESC LIMIT 1 OFFSET ?",
                               (user_id, now - per, limit - 1)).fetchone()
            if row:
                raise TooManyRequests(max(1, row["created_at"] + per - now))
        rid = conn.execute(
            "INSERT INTO requests(user_id, category, title, body, confidential, want_contact, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (user_id, category, title, body, int(confidential), int(want_contact), now, now)).lastrowid
        conn.executemany("INSERT INTO outbox(request_id, channel, next_at) VALUES(?,?,?)",
                         [(rid, ch, now) for ch in CHANNELS])
    return rid


def own_request(conn, rid: int, user_id: int):
    return conn.execute(_REQ + "WHERE r.id=? AND r.user_id=?", (rid, user_id)).fetchone()


def own_requests(conn, user_id: int):
    return conn.execute(_REQ + "WHERE r.user_id=? ORDER BY r.created_at DESC, r.id DESC", (user_id,)).fetchall()


def any_request(conn, rid: int):
    """Зөвхөн пасторын route-оос дуудна."""
    return conn.execute(_REQ + "WHERE r.id=?", (rid,)).fetchone()


def status_counts(conn) -> dict:
    counts = dict.fromkeys(STATUSES, 0)
    counts.update({r["status"]: r["n"] for r in
                   conn.execute("SELECT status, COUNT(*) AS n FROM requests GROUP BY status")})
    counts["all"] = sum(counts.values())
    return counts


def inbox(conn, status: str, limit: int, offset: int):
    where, args = ("WHERE r.status=? ", [status]) if status else ("", [])
    return conn.execute(_REQ + where + "ORDER BY r.created_at DESC, r.id DESC LIMIT ? OFFSET ?",
                        (*args, limit, offset)).fetchall()


def outbox_for(conn, rid: int):
    return conn.execute("SELECT * FROM outbox WHERE request_id=? ORDER BY id", (rid,)).fetchall()


def set_status(conn, rid: int, status: str) -> bool:
    with conn:
        return conn.execute("UPDATE requests SET status=?, updated_at=? WHERE id=?",
                            (status, int(time.time()), rid)).rowcount == 1


def requeue(conn, rid: int) -> int:
    with conn:
        return conn.execute("UPDATE outbox SET state='pending', attempts=0, next_at=?, last_error=NULL "
                            "WHERE request_id=? AND state IN ('failed','skipped')",
                            (int(time.time()), rid)).rowcount
