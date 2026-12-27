"""Пасторт мэдэгдэл хүргэх: outbox → Discord ба Gmail.

Хүргэлт «дор хаяж нэг удаа»: мөр үнэхээр илгээгдэх хүртэл 'pending' хэвээр байна.
Илгээхийн өмнө мөрийн next_at-ийг LEASE секундээр урагшлуулж «түрээслэнэ» (нэг атом UPDATE), тиймээс
хоёр worker нэг мөрийг зэрэг авахгүй. Процесс илгээх дундуур унавал түрээс дуусаад дахин илгээгдэнэ.

Алдааны текстэд webhook URL, хаяг, агуулга орж ирдэг тул лог ба last_error-т зөвхөн алдааны төрөл,
тоон код бичнэ; str(exception)-ийг хаана ч бүү ашигла.
"""
from __future__ import annotations

import html
import logging
import math
import re
import smtplib
import sqlite3
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage

import requests

import db

log = logging.getLogger("prayer.notify")
# urllib3 DEBUG түвшинд webhook-ийн замыг (token-той нь) логлодог
logging.getLogger("urllib3").setLevel(logging.WARNING)

CHANNELS = ("discord", "email")
BACKOFF = (30, 120, 600, 3600, 21600)      # 1–5 дахь бүтэлгүйтлийн дараах хүлээлт; 6 дахь нь failed
MAX_ATTEMPTS = len(BACKOFF) + 1
LEASE = 900                                # нэг илгээлтийн бүх timeout-ын нийлбэрээс илт урт
POLL = 10
HTTP_TIMEOUT = (10, 20)
SMTP_TIMEOUT = 20
MAX_RETRY_AFTER = 86400

CATEGORIES = {
    "health": "Эрүүл мэнд", "family": "Гэр бүл", "work": "Ажил, санхүү",
    "faith": "Итгэл, сүнслэг амьдрал", "thanks": "Талархал", "other": "Бусад",
}
CHURCH = "Амийн Талх"
UB = timezone(timedelta(hours=8))

_WEBHOOK = re.compile(
    r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/[0-9]{10,25}/[A-Za-z0-9_-]{40,140}")
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_MARKDOWN = re.compile(r"[\\*_~`|<>\[\]()#+.:@-]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

TITLE_MAX = 256
DESCRIPTION_MAX = 4096
CUT = "…\n(Бүрэн эхийг сайтаас уншина уу)"


class SendError(Exception):
    """Текст нь нууцгүй, last_error-т шууд бичиж болно."""


class RateLimited(SendError):
    def __init__(self, delay: int):
        super().__init__("HTTP 429")
        self.delay = delay


# ---------------------------------------------------------------- текст
def _clean(s) -> str:
    return _CONTROL.sub("", str(s or "").replace("\r\n", "\n").replace("\r", "\n"))


def _line(s) -> str:
    """Нэг мөр болгоно (email header, embed title)."""
    return " ".join(_clean(str(s or "").replace("\x85", " ")).split())


def _units(s: str) -> int:
    """UTF-16 нэгжээр хэмжинэ: emoji 2 гэж тоологдох тул Discord-ийн хязгаараас хэзээ ч хэтрэхгүй."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _discord_escape(s: str, limit: int, cut: str = "…") -> str:
    """Markdown, mention, далд холбоосыг идэвхгүй болгож, escape хосыг хуваахгүйгээр limit-д багтаана."""
    parts = [_MARKDOWN.sub(lambda m: "\\" + m[0], c) for c in s]
    if sum(map(_units, parts)) <= limit:
        return "".join(parts)
    room, out = limit - _units(cut), []
    for p in parts:
        room -= _units(p)
        if room < 0:
            break
        out.append(p)
    return "".join(out).rstrip(" \n") + cut


def _link(cfg, row) -> str:
    return f"{cfg.base_url.rstrip('/')}/inbox/{int(row['request_id'])}"


def _when(epoch) -> str:
    return datetime.fromtimestamp(int(epoch), UB).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- Discord
def webhook_ok(url: str) -> bool:
    return bool(_WEBHOOK.fullmatch(url or ""))


def _discord_payload(cfg, row) -> dict:
    link = {"name": "Холбоос", "value": _link(cfg, row)}
    if row["confidential"]:
        # Discord-д нэр, гарчиг, агуулга, ангиллын аль нь ч гарахгүй
        embed = {"title": "🔒 Нууц хүсэлт ирлээ", "color": 0x8A7BD8, "fields": [link],
                 "description": "Сайтад нэвтэрч танилцана уу."}
    else:
        embed = {
            "title": _discord_escape(_line(row["title"]), TITLE_MAX),
            "description": _discord_escape(_clean(row["body"]), DESCRIPTION_MAX, CUT),
            "color": 0x6FDC9A,
            "fields": [
                {"name": "Илгээгч", "value": _discord_escape(_line(row["user_name"]), 200) or "—", "inline": True},
                {"name": "Ангилал", "value": CATEGORIES.get(row["category"], CATEGORIES["other"]), "inline": True},
                {"name": "Холбогдох хүсэлтэй", "value": "Тийм" if row["want_contact"] else "Үгүй",
                 "inline": True},
                link,
            ],
        }
    embed["footer"] = {"text": f"{CHURCH} · {_when(row['created_at'])}"}
    return {"content": "🙏 Шинэ залбирлын хүсэлт", "embeds": [embed]}


def _retry_after(r) -> int:
    raw = None
    try:
        raw = r.json().get("retry_after")
    except (ValueError, AttributeError):
        pass
    if raw is None:
        raw = r.headers.get("Retry-After")
    try:
        delay = float(raw)
    except (TypeError, ValueError):
        return BACKOFF[0]
    if not math.isfinite(delay):
        return BACKOFF[0]
    return int(min(max(math.ceil(delay), 1), MAX_RETRY_AFTER))


def _send_discord(cfg, payload: dict) -> None:
    body = {**payload, "username": f"{CHURCH} · Залбирал", "allowed_mentions": {"parse": []}}
    try:
        # wait=true: үгүй бол Discord хадгалж чадаагүй мессежийг ч амжилттай гэж хариулдаг
        r = requests.post(cfg.discord_webhook, params={"wait": "true"}, json=body,
                          timeout=HTTP_TIMEOUT, allow_redirects=False)
    except requests.RequestException as e:
        raise SendError(type(e).__name__) from None
    if r.status_code == 429:
        raise RateLimited(_retry_after(r))
    if r.status_code not in (200, 204):
        raise SendError(f"HTTP {int(r.status_code)}")


# ---------------------------------------------------------------- Email
def _message(cfg, subject: str, text: str, html_body: str, message_id: str | None = None) -> EmailMessage:
    m = EmailMessage()
    m["From"] = Address(f"{CHURCH} · Залбирал", addr_spec=cfg.gmail_user)
    m["To"] = [Address(addr_spec=a) for a in cfg.pastor_emails]
    m["Subject"] = _line(subject)
    if message_id:
        m["Message-ID"] = message_id
    m["Auto-Submitted"] = "auto-generated"
    m.set_content(text)
    m.add_alternative(html_body, subtype="html")
    return m


def _email_message(cfg, row) -> EmailMessage:
    secret = bool(row["confidential"])
    title, body = _line(row["title"]), _clean(row["body"])
    link = _link(cfg, row)
    facts = [
        ("Нэр", _line(row["user_name"])),
        ("Холбоо барих", _line(row["contact"]) or "—"),
        ("Холбогдох хүсэлтэй", "Тийм" if row["want_contact"] else "Үгүй"),
        ("Ангилал", CATEGORIES.get(row["category"], CATEGORIES["other"])),
        ("Огноо", _when(row["created_at"])),
    ]
    note = "🔒 НУУЦ ХҮСЭЛТ. Зөвхөн Пасторт зориулав. Бусдад дамжуулахгүй байхыг хүсье." if secret else ""
    # Гарчиг утасны түгжээтэй дэлгэц дээр харагддаг тул нууц хүсэлтийнхийг subject-д тавихгүй
    subject = "🔒 Нууц залбирлын хүсэлт ирлээ" if secret else f"🙏 Залбирлын хүсэлт: {title}"
    text = "\n".join(([note, ""] if note else []) + [title, ""] + [f"{k}: {v}" for k, v in facts]
                     + ["", body, "", f"Сайтаас үзэх: {link}", ""])
    e = html.escape
    rows = "".join(f'<tr><td style="padding:2px 14px 2px 0;color:#666">{e(k)}</td><td>{e(v)}</td></tr>'
                   for k, v in facts)
    html_body = (
        '<!doctype html><html lang="mn"><meta charset="utf-8">'
        '<body style="font-family:sans-serif;color:#222;max-width:640px">'
        + (f'<p style="color:#5a45b0;font-weight:bold">{e(note)}</p>' if note else "")
        + f"<h2>{e(title)}</h2><table>{rows}</table>"
        f'<p style="white-space:pre-wrap;line-height:1.6">{e(body)}</p>'
        f'<p><a href="{e(link)}">Сайтаас үзэх</a></p></body></html>')
    # Тогтмол Message-ID: давхар илгээгдвэл шуудангийн програм нэг захидал гэж таних боломжтой.
    # created_at — DB шинээр үүсэж id давтагдахад өөр захидалтай андуурахгүйн тулд.
    mid = f"<prayer-{int(row['id'])}-{int(row['created_at'])}@{cfg.gmail_user.rsplit('@', 1)[1]}>"
    return _message(cfg, subject, text, html_body, mid)


def _send_email(cfg, msg: EmailMessage) -> str | None:
    """Хүлээн авагчдын зарим нь л татгалзсан бол тайлбар буцаана (дахин илгээвэл бусдад давхардана)."""
    smtp = None
    try:
        smtp = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=SMTP_TIMEOUT,
                                context=ssl.create_default_context())
        smtp.login(cfg.gmail_user, cfg.gmail_app_password)
        refused = smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        code = getattr(e, "smtp_code", None)
        raise SendError(type(e).__name__ + (f" {code}" if isinstance(code, int) else "")) from None
    finally:
        # Сервер захидлыг аль хэдийн авсан байж болох тул QUIT-ийн алдаа илгээлтийг бүтэлгүй болгохгүй
        if smtp is not None:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                smtp.close()
    return f"{len(refused)} хүлээн авагч татгалзсан" if refused else None


# ---------------------------------------------------------------- суваг
def channel_status(cfg) -> dict[str, bool]:
    return {
        "discord": webhook_ok(cfg.discord_webhook),
        "email": bool(cfg.smtp_host and cfg.gmail_app_password and cfg.pastor_emails
                      and all(_EMAIL.fullmatch(a or "") for a in (cfg.gmail_user, *cfg.pastor_emails))),
    }


def _deliver(cfg, row) -> str | None:
    if row["channel"] == "discord":
        return _send_discord(cfg, _discord_payload(cfg, row))
    return _send_email(cfg, _email_message(cfg, row))


def send_test(cfg, channel: str) -> tuple[bool, str]:
    if channel not in CHANNELS:
        return False, "Тодорхойгүй суваг"
    name = "Discord" if channel == "discord" else "Имэйл"
    if not channel_status(cfg)[channel]:
        return False, f"{name} тохируулаагүй эсвэл тохиргоо буруу байна"
    text = "Туршилтын мэдэгдэл. Залбирлын хүсэлтийн мэдэгдлийг энэ сувгаар хүлээн авна."
    try:
        if channel == "discord":
            note = _send_discord(cfg, {"content": f"✅ {text}"})
        else:
            note = _send_email(cfg, _message(cfg, "✅ Туршилтын мэдэгдэл", text, f"<p>{html.escape(text)}</p>"))
    except SendError as e:
        return False, f"{name}: илгээж чадсангүй ({e})"
    except Exception as e:  # noqa: BLE001 — текстэд нь нууц байж болно
        return False, f"{name}: илгээж чадсангүй ({type(e).__name__})"
    return True, f"{name}: туршилтын мэдэгдэл илгээгдлээ" + (f" ({note})" if note else "")


# ---------------------------------------------------------------- outbox
def _execute(conn, sql: str, args: tuple) -> int:
    n = conn.execute(sql, args).rowcount
    conn.commit()
    return n


def _claim(conn, channel: str):
    """Хугацаа болсон нэг мөрийг түрээслэнэ → (row, lease) эсвэл None."""
    while True:
        now = int(time.time())
        row = conn.execute(
            "SELECT o.id, o.request_id, o.channel, o.attempts, o.next_at, r.category, r.title, r.body,"
            " r.confidential, r.want_contact, r.created_at, u.name AS user_name, u.contact AS contact"
            " FROM outbox o JOIN requests r ON r.id = o.request_id JOIN users u ON u.id = r.user_id"
            " WHERE o.channel = ? AND o.state = 'pending' AND COALESCE(o.next_at, 0) <= ?"
            " ORDER BY o.next_at, o.id LIMIT 1", (channel, now)).fetchone()
        if row is None:
            return None
        lease = now + LEASE
        if _execute(conn, "UPDATE outbox SET next_at = ? WHERE id = ? AND state = 'pending' AND next_at IS ?",
                    (lease, row["id"], row["next_at"])):
            return row, lease


def _run_channel(cfg, channel: str) -> int:
    conn = db.connect(cfg)
    try:
        if not channel_status(cfg)[channel]:
            _execute(conn, "UPDATE outbox SET state = 'skipped', last_error = NULL"
                           " WHERE channel = ? AND state = 'pending' AND COALESCE(next_at, 0) <= ?",
                     (channel, int(time.time())))
            return 0
        sent = 0
        while (claimed := _claim(conn, channel)) is not None:
            row, lease = claimed
            try:
                note = _deliver(cfg, row)
            except RateLimited as e:
                # Discord хүлээхийг хүссэн — бүтэлгүй оролдлогод тооцохгүй, бусад мөр ч мөн хүлээнэ
                now = int(time.time())
                _execute(conn, "UPDATE outbox SET next_at = ?, last_error = ?"
                               " WHERE id = ? AND state = 'pending' AND next_at = ?",
                         (now + e.delay, str(e), row["id"], lease))
                _execute(conn, "UPDATE outbox SET next_at = ? WHERE channel = ? AND state = 'pending'"
                               " AND COALESCE(next_at, 0) <= ?", (now + e.delay, channel, now))
                log.warning("%s: HTTP 429, %d с хүлээнэ", channel, e.delay)
                break
            except Exception as e:  # noqa: BLE001 — нэг муу мөр бусдыг зогсоохгүй
                _record_failure(conn, row, lease, str(e) if isinstance(e, SendError) else type(e).__name__)
            else:
                _record_sent(conn, row, note)
                sent += 1
                log.info("%s: outbox #%d илгээгдлээ", channel, row["id"])
        return sent
    finally:
        conn.close()


def _record_sent(conn, row, note: str | None) -> None:
    # Энэ бичилт бүтэхгүй бол мэдэгдэл давхардана, тиймээс түгжээтэй DB дээр хэд дахин оролдоно
    for attempt in range(3):
        try:
            _execute(conn, "UPDATE outbox SET state = 'sent', attempts = attempts + 1, sent_at = ?,"
                           " last_error = ? WHERE id = ? AND state = 'pending'",
                     (int(time.time()), note, row["id"]))
            return
        except sqlite3.OperationalError:
            if attempt == 2:
                raise


def _record_failure(conn, row, lease: int, error: str) -> None:
    attempts = row["attempts"] + 1
    failed = attempts >= MAX_ATTEMPTS
    now = int(time.time())
    _execute(conn, "UPDATE outbox SET state = ?, attempts = ?, next_at = ?, last_error = ?"
                   " WHERE id = ? AND state = 'pending' AND next_at = ?",
             ("failed" if failed else "pending", attempts, now if failed else now + BACKOFF[attempts - 1],
              error, row["id"], lease))
    log.warning("%s: outbox #%d оролдлого %d/%d бүтсэнгүй: %s",
                row["channel"], row["id"], attempts, MAX_ATTEMPTS, error)


def process_due(cfg) -> int:
    """Хугацаа болсон бүх мөрийг нэг удаа боловсруулна → илгээгдсэн тоо."""
    return sum(_run_channel(cfg, ch) for ch in CHANNELS)


# ---------------------------------------------------------------- worker
_lock = threading.Lock()
_workers: dict[tuple[str, str], tuple[threading.Thread, threading.Event]] = {}


def _loop(cfg, channel: str, event: threading.Event) -> None:
    while True:
        event.clear()                      # гүйлтийн дундуур ирсэн wake() дараагийн гүйлтийг шууд эхлүүлнэ
        try:
            _run_channel(cfg, channel)
        except Exception as e:  # noqa: BLE001 — worker хэзээ ч унахгүй
            log.error("%s worker: %s", channel, type(e).__name__)
        event.wait(POLL)


def start_worker(cfg) -> None:
    """Суваг бүрт тусдаа thread: нэг нь гацахад нөгөө нь саатахгүй. Давтан дуудахад аюулгүй."""
    status = channel_status(cfg)
    with _lock:
        for ch in CHANNELS:
            key = (str(cfg.data_dir), ch)
            if key in _workers and _workers[key][0].is_alive():
                continue
            if not status[ch]:
                log.warning("%s тохируулаагүй эсвэл буруу — мэдэгдэл алгасагдана", ch)
            event = threading.Event()
            t = threading.Thread(target=_loop, args=(cfg, ch, event), name=f"notify-{ch}", daemon=True)
            _workers[key] = (t, event)
            t.start()


def wake() -> None:
    with _lock:
        for _, event in _workers.values():
            event.set()
