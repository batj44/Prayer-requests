"""Нууц үг, CSRF, хурдны хязгаар, Host шалгалт, header."""
from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from urllib.parse import urlsplit

from flask import session
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

import db

PW_MIN, PW_MAX = 10, 200

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def secret_key(cfg) -> bytes:
    path = db.data_dir(cfg) / "secret.key"
    if not path.exists():
        # Түр файлд (mkstemp = 0600) бүрэн бичээд link хийнэ: хагас бичигдсэн түлхүүр хэзээ ч уншигдахгүй,
        # хоёр процесс зэрэг асвал эхнийх нь үлдэнэ.
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(32))
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp)
    key = path.read_bytes()
    if len(key) < 32:
        raise RuntimeError("data/secret.key гэмтсэн байна; устгаад дахин асаана уу")
    return key


# --- нууц үг ---
_HASH_SEM = threading.BoundedSemaphore(2)      # scrypt бүр 32 MiB; зэрэгцээ хүсэлтээр санах ой дүүргэхгүй


def _norm(pw: str) -> str:
    return unicodedata.normalize("NFC", pw)    # кирилл «й» төхөөрөмжөөс хамаарч өөр кодлогдож болно


def hash_password(pw: str) -> str:
    with _HASH_SEM:
        return generate_password_hash(_norm(pw), method="scrypt")


_DUMMY_HASH = hash_password(secrets.token_hex(16))


def verify_password(user, pw: str) -> bool:
    """Хэрэглэгч байхгүй/идэвхгүй байсан ч ижил scrypt ажил хийнэ (timing ялгаагүй)."""
    with _HASH_SEM:
        ok = check_password_hash(user["pw_hash"] if user else _DUMMY_HASH, _norm(pw[:PW_MAX]))
    return bool(ok and user and user["active"] and len(pw) <= PW_MAX)


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --- CSRF ---
def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_ok(sent: str) -> bool:
    return bool(session.get("csrf")) and same(session["csrf"], sent)


# --- таньсан төхөөрөмж ---
class Devices:
    """Амжилттай нэвтэрсэн хөтчид өгдөг гарын үсэгтэй cookie.

    Ийм хөтөч тухайн хэрэглэгчээр нэвтрэхдээ өөрийн тусдаа хязгаартай тул гадны хүн буруу
    оролдлогоор IP/нэрийн хязгаарыг дүүргэсэн ч жинхэнэ эзэн түгжигдэхгүй. Нэвтрэх эрх өгөхгүй.
    """
    COOKIE = "prayer_device"
    MAX_AGE = 180 * 86400

    def __init__(self, key: bytes):
        self._s = URLSafeTimedSerializer(key, salt="prayer-device")

    def issue(self, uid: int) -> str:
        return self._s.dumps([uid, secrets.token_hex(8)])

    def nonce(self, cookie: str | None, uid: int) -> str | None:
        try:
            owner, nonce = self._s.loads(cookie or "", max_age=self.MAX_AGE)
        except (BadData, ValueError, TypeError):
            return None
        return nonce if owner == uid else None


# --- хурдны хязгаар ---
class Limiter:
    """Санах ой дахь гулсах цонх. Хаагдсан оролдлого тоологдохгүй тул түгжээ сунахгүй."""

    def __init__(self, max_keys: int = 10000):
        self._hits: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_keys

    def take(self, *rules: tuple[str, int, float]) -> tuple[int, float]:
        """rules: (түлхүүр, дээд тоо, секунд). Бүгд зөвшөөрвөл бүгдэд тоолно.
        Буцаах: (хүлээх секунд; 0 = болно, refund-д өгөх тэмдэг)."""
        now = time.monotonic()
        with self._lock:
            wait = 0.0
            for key, limit, per in rules:
                hits = [t for t in self._hits.get(key, ()) if now - t < per]
                if hits:
                    self._hits[key] = hits
                else:
                    self._hits.pop(key, None)
                if len(hits) >= limit:
                    wait = max(wait, hits[-limit] + per - now)
            if wait > 0:
                return int(wait) + 1, now
            for key, _, _ in rules:
                self._hits.setdefault(key, []).append(now)
                self._hits.move_to_end(key)
            while len(self._hits) > self._max:
                self._hits.popitem(last=False)
        return 0, now

    def refund(self, mark: float, *rules: tuple[str, int, float]) -> None:
        """Амжилттай оролдлогыг буцаана. Бусад бүртгэлийг тэглэхгүй: өөрийн дансаар нэвтэрч
        IP-ийн хязгаарыг цэвэрлэх боломжгүй."""
        with self._lock:
            for key, _, _ in rules:
                hits = self._hits.get(key)
                if hits and mark in hits:
                    hits.remove(mark)


def client_ip(remote_addr: str | None) -> str:
    """X-Forwarded-For үл хэрэгсэнэ. IPv6-г /64-өөр бүлэглэнэ (нэг хүн бүх /64-ийг эзэмшдэг)."""
    try:
        ip = ipaddress.ip_address((remote_addr or "").split("%")[0])
    except ValueError:
        return "?"
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


# --- Host ---
def allowed_hosts(cfg) -> set[str]:
    names = {"localhost", (urlsplit(cfg.base_url).hostname or "").lower()}
    names |= {n.strip().lower() for n in cfg.server_names}
    return names - {""}


def host_ok(host: str, allowed: set[str]) -> bool:
    """DNS rebinding-ийн эсрэг: мэдэгдэж буй нэр эсвэл IP-литерал (rebinding-д DNS нэр хэрэгтэй)."""
    try:
        name = (urlsplit("//" + host).hostname or "").lower()
    except ValueError:
        return False
    if name in allowed:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False
