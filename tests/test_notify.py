import logging
import smtplib
import sqlite3
import threading
import time
from email import message_from_bytes, policy

import pytest
import requests

import db
import notify
from conftest import APP_PW, TOKEN, WEBHOOK, Response

NAME, CONTACT, TITLE, BODY = "Нэргүй Болд", "99112233", "Гарчиг-нууцхан", "Агуулга-нууцхан"


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1_800_000_000

        def __call__(self):
            return self.now
    c = Clock()
    monkeypatch.setattr(time, "time", c)
    return c


@pytest.fixture
def store(cfg, clock):
    db.init(cfg)
    return cfg


def add(cfg, title=TITLE, body=BODY, name=NAME, contact=CONTACT, confidential=0, want_contact=1,
        category="health", channels=("discord", "email")):
    conn = db.connect(cfg)
    now = int(time.time())
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    uid = conn.execute("INSERT INTO users(name, username, contact, pw_hash, role, active, session_ver, created_at)"
                       " VALUES(?,?,?,'x','member',1,1,?)", (name, f"u{n}", contact, now)).lastrowid
    rid = conn.execute("INSERT INTO requests(user_id, category, title, body, confidential, want_contact, status,"
                       " created_at, updated_at) VALUES(?,?,?,?,?,?,'new',?,?)",
                       (uid, category, title, body, confidential, want_contact, now, now)).lastrowid
    for ch in channels:
        conn.execute("INSERT INTO outbox(request_id, channel, state, attempts, next_at) VALUES(?,?,'pending',0,?)",
                     (rid, ch, now))
    conn.commit()
    conn.close()
    return rid


def rows(cfg, channel="discord"):
    conn = db.connect(cfg)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM outbox WHERE channel=? ORDER BY id", (channel,))]
    finally:
        conn.close()


def parsed(msg):
    """Утсаар дамжих байт болгоод буцааж задална: header injection ингэж л харагдана."""
    m = message_from_bytes(msg.as_bytes(policy=policy.SMTP), policy=policy.default)
    return m, m.get_body(("plain",)).get_content(), m.get_body(("html",)).get_content()


# ------------------------------------------------------------ амжилттай хүргэлт
def test_delivers_both_channels_once(store, discord, mail, clock):
    rid = add(store)
    assert notify.process_due(store) == 2
    assert notify.process_due(store) == 0
    assert len(discord.calls) == len(mail.sent) == 1
    for ch in notify.CHANNELS:
        row, = rows(store, ch)
        assert (row["state"], row["attempts"], row["last_error"], row["sent_at"]) == ("sent", 1, None, clock.now)
    call = discord.calls[0]
    assert call["url"] == WEBHOOK and call["allow_redirects"] is False and call["timeout"]
    assert call["params"] == {"wait": "true"}
    assert call["json"]["allowed_mentions"] == {"parse": []}
    embed = str(discord.embeds[0])
    assert "Гарчиг" in embed and "Агуулга" in embed and NAME in embed and "Эрүүл мэнд" in embed
    assert f"http://127.0.0.1:5050/inbox/{rid}" in embed
    assert CONTACT not in embed


def test_email_content_and_transport(store, discord, mail):
    store.pastor_emails = ["a@example.mn", "b@example.mn"]
    rid = add(store)
    notify.process_due(store)
    host, port, timeout, context = mail.connects[0]
    assert (host, port) == ("smtp.gmail.com", 465) and timeout and context.check_hostname
    assert mail.logins == [("church@gmail.com", APP_PW)]
    m, plain, html = parsed(mail.sent[0])
    assert m["To"] == "a@example.mn, b@example.mn" and "church@gmail.com" in m["From"]
    assert TITLE in m["Subject"]
    for part in (plain, html):
        for value in (NAME, CONTACT, TITLE, BODY, "Эрүүл мэнд", f"/inbox/{rid}"):
            assert value in part


def test_not_due_yet_is_left_alone(store, discord, mail, clock):
    add(store)
    clock.now -= 5
    assert notify.process_due(store) == 0 and not discord.calls and not mail.sent


# ------------------------------------------------------------ нууцлал
def test_confidential_discord_reveals_nothing(store, discord, mail):
    rid = add(store, confidential=1)
    notify.process_due(store)
    sent = str(discord.calls[0]["json"])
    for value in ("Гарчиг", "Агуулга", NAME, "Болд", CONTACT, "Эрүүл мэнд"):
        assert value not in sent
    assert "Нууц хүсэлт ирлээ" in sent and f"/inbox/{rid}" in sent


def test_confidential_email_is_complete_but_subject_is_generic(store, discord, mail):
    add(store, confidential=1)
    notify.process_due(store)
    m, plain, html = parsed(mail.sent[0])
    assert TITLE not in m["Subject"] and NAME not in m["Subject"]
    assert all(v in plain and v in html for v in (NAME, CONTACT, TITLE, BODY, "НУУЦ"))


@pytest.mark.parametrize("error", [
    requests.ConnectionError(f"Max retries exceeded with url: {WEBHOOK}"),
    requests.exceptions.InvalidURL(WEBHOOK), RuntimeError(f"{WEBHOOK} {BODY}"),
])
def test_exception_text_never_leaks(store, discord, mail, caplog, capfd, error):
    caplog.set_level(logging.DEBUG)
    add(store)
    discord.replies = [error]
    mail.send_error = smtplib.SMTPDataError(550, f"{BODY} {APP_PW} pastor@example.mn".encode())
    notify.process_due(store)
    ok_d, msg_d = notify.send_test(store, "email")
    discord.replies = [error]
    ok_e, msg_e = notify.send_test(store, "discord")
    assert not ok_d and not ok_e
    out = capfd.readouterr()
    text = "".join([caplog.text, out.out, out.err, msg_d, msg_e,
                    *(r["last_error"] for ch in notify.CHANNELS for r in rows(store, ch))])
    for secret in (TOKEN, "123456789012345678", APP_PW, BODY, TITLE, NAME, CONTACT, "pastor@example.mn"):
        assert secret not in text
    assert rows(store, "email")[0]["last_error"] == "SMTPDataError 550"


def test_success_logs_nothing_personal(store, discord, mail, caplog):
    caplog.set_level(logging.DEBUG)
    add(store)
    notify.process_due(store)
    for secret in (TOKEN, APP_PW, BODY, TITLE, NAME, CONTACT, "pastor@example.mn"):
        assert secret not in caplog.text


def test_urllib3_debug_log_is_silenced():
    assert not logging.getLogger("urllib3.connectionpool").isEnabledFor(logging.INFO)


# ------------------------------------------------------------ Discord хязгаар, текст
def embed_size(e):
    return sum(notify._units(s) for s in (
        e["title"], e["description"], e["footer"]["text"], *(f["name"] + f["value"] for f in e["fields"])))


@pytest.mark.parametrize("char", ["a", "*", "😀", "Ө", "\n"])
def test_embed_limits_at_maximum_input(store, discord, mail, char):
    add(store, title="T" + char * 119, body="B" + char * 3999, name=char * 60)
    notify.process_due(store)
    e = discord.embeds[0]
    assert notify._units(e["title"]) <= 256 and notify._units(e["description"]) <= 4096
    assert all(f["value"] and len(f["value"]) <= 1024 for f in e["fields"])
    assert embed_size(e) <= 6000


def test_long_body_says_it_was_cut_without_splitting_an_escape(store, discord, mail):
    add(store, body="*" * 4000)
    notify.process_due(store)
    d = discord.embeds[0]["description"]
    assert d.endswith(notify.CUT)
    assert set(d.removesuffix(notify.CUT).replace("\\*", "")) == set()


def test_4000_plain_characters_are_not_cut(store, discord, mail):
    add(store, body="ө" * 4000)
    notify.process_due(store)
    assert discord.embeds[0]["description"] == "ө" * 4000


def test_markup_and_mentions_are_neutralised(store, discord, mail):
    evil = "@everyone <@123456> [энд](https://evil.example) **b** `c` ||d||\n# том"
    add(store, title=evil, body=evil, name="<@&99> _x_")
    notify.process_due(store)
    e = discord.embeds[0]
    for s in (e["title"], e["description"], e["fields"][0]["value"]):
        for i, ch in enumerate(s):
            if ch in "*_`|<>[]()#@:":
                assert s[i - 1] == "\\"
    assert "\n" not in e["title"] and "\n" in e["description"]


def test_email_html_escaped_and_headers_not_injectable(store, discord, mail):
    evil = "<script>x</script>\r\nBcc: victim@example.mn\u2028X-Evil: 1\x85Y: 2\x00"
    add(store, title=evil, body=evil, name=evil, contact='"><img src=x>')
    notify.process_due(store)
    m, plain, html = parsed(mail.sent[0])
    assert "Bcc" not in m and "X-Evil" not in m and "Y" not in m
    assert m["To"] == "pastor@example.mn"
    assert "<script" not in html and "<img" not in html and "&lt;script&gt;" in html
    assert "<script>x</script>" in plain


# ------------------------------------------------------------ дахин оролдлого
def test_backoff_schedule_then_failed(store, discord, mail, clock):
    add(store, channels=("discord",))
    for n, wait in enumerate((30, 120, 600, 3600, 21600), 1):
        discord.replies = [Response(500)]
        notify.process_due(store)
        row, = rows(store)
        assert (row["state"], row["attempts"], row["next_at"] - clock.now, row["last_error"]) == (
            "pending", n, wait, "HTTP 500")
        clock.now += wait - 1
        notify.process_due(store)
        assert len(discord.calls) == n
        clock.now += 1
    discord.replies = [Response(500)]
    notify.process_due(store)
    row, = rows(store)
    assert (row["state"], row["attempts"]) == ("failed", 6)
    clock.now += 10 ** 7
    assert notify.process_due(store) == 0 and len(discord.calls) == 6


def test_recovers_after_outage_and_clears_error(store, discord, mail, clock):
    add(store, channels=("discord",))
    discord.replies = [requests.Timeout()]
    notify.process_due(store)
    clock.now += 30
    assert notify.process_due(store) == 1
    row, = rows(store)
    assert (row["state"], row["attempts"], row["last_error"]) == ("sent", 2, None)


def test_redirect_is_a_failure(store, discord, mail):
    add(store, channels=("discord",))
    discord.replies = [Response(302, headers={"Location": "https://evil.example"})]
    notify.process_due(store)
    assert rows(store)[0]["last_error"] == "HTTP 302" and len(discord.calls) == 1


def test_one_bad_row_does_not_block_the_next(store, discord, mail):
    add(store), add(store)
    discord.replies = [RuntimeError("x")]
    notify.process_due(store)
    assert [r["state"] for r in rows(store)] == ["pending", "sent"]


@pytest.mark.parametrize("json,headers,wait", [
    ({"retry_after": 2.3}, {}, 3), ({"retry_after": 0}, {}, 1), (None, {"Retry-After": "45"}, 45),
    (None, {}, 30), ({"retry_after": "nan"}, {}, 30), ({"retry_after": 1e12}, {}, 86400), ([], {}, 30),
])
def test_429_waits_for_whole_channel_without_using_an_attempt(store, discord, mail, clock, json, headers, wait):
    add(store), add(store)
    discord.replies = [Response(429, json, headers)]
    notify.process_due(store)
    assert len(discord.calls) == 1                         # хоёр дахь мөрийг ч илгээхгүй
    assert [(r["state"], r["attempts"], r["next_at"] - clock.now) for r in rows(store)] == [
        ("pending", 0, wait)] * 2
    assert [r["state"] for r in rows(store, "email")] == ["sent", "sent"]
    clock.now += wait
    assert notify.process_due(store) == 2


# ------------------------------------------------------------ Email онцлог
@pytest.mark.parametrize("field,error,text", [
    ("connect_error", OSError("dns"), "OSError"), ("connect_error", TimeoutError(), "TimeoutError"),
    ("login_error", smtplib.SMTPAuthenticationError(535, b"secret"), "SMTPAuthenticationError 535"),
    ("send_error", smtplib.SMTPServerDisconnected("x"), "SMTPServerDisconnected"),
])
def test_email_failure_is_retried_and_discord_still_sent(store, discord, mail, field, error, text):
    add(store)
    setattr(mail, field, error)
    assert notify.process_due(store) == 1
    row, = rows(store, "email")
    assert (row["state"], row["attempts"], row["last_error"]) == ("pending", 1, text)
    assert rows(store)[0]["state"] == "sent"


@pytest.mark.parametrize("error", [smtplib.SMTPResponseException(421, b"bye"), TimeoutError()])
def test_quit_error_after_accept_is_not_a_failure(store, discord, mail, error):
    add(store, channels=("email",))
    mail.quit_error = error
    assert notify.process_due(store) == 1 and rows(store, "email")[0]["state"] == "sent"


def test_partly_refused_recipients_are_noted_not_resent(store, discord, mail):
    add(store, channels=("email",))
    mail.refused = {"b@example.mn": (550, b"no")}
    assert notify.process_due(store) == 1
    row, = rows(store, "email")
    assert row["state"] == "sent" and "1" in row["last_error"] and "b@" not in row["last_error"]


# ------------------------------------------------------------ унах, зэрэгцээ ажиллах
def test_crash_mid_send_keeps_row_pending_and_resends_after_lease(store, discord, mail, clock):
    add(store, channels=("email",))

    class Killed(BaseException):
        pass
    mail.send_error = Killed()
    with pytest.raises(Killed):
        notify.process_due(store)
    row, = rows(store, "email")
    assert (row["state"], row["attempts"], row["next_at"]) == ("pending", 0, clock.now + notify.LEASE)
    mail.send_error = None
    assert notify.process_due(store) == 0                  # түрээс дуусаагүй
    clock.now += notify.LEASE
    assert notify.process_due(store) == 1


def test_duplicate_after_crash_has_same_message_id(store, discord, mail):
    add(store, channels=("email",)), add(store, channels=("email",))
    notify.process_due(store)
    conn = db.connect(store)
    conn.execute("UPDATE outbox SET state='pending', next_at=0")
    conn.commit()
    conn.close()
    notify.process_due(store)
    ids = [m["Message-ID"] for m in mail.sent]
    assert ids[:2] == ids[2:] and ids[0] != ids[1]


def test_second_worker_during_send_does_not_duplicate(store, discord, mail):
    add(store, channels=("discord",))

    def reenter():
        assert rows(store)[0]["state"] == "pending"
        assert notify.process_due(store) == 0
        return Response(200)
    discord.replies = [reenter]
    assert notify.process_due(store) == 1 and len(discord.calls) == 1


def test_parallel_workers_send_each_row_once(store, discord, mail):
    ids = [add(store, channels=("discord",)) for _ in range(12)]
    gate, errors = threading.Barrier(4), []

    def run():
        try:
            gate.wait()
            notify.process_due(store)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert not errors
    links = sorted(int(e["fields"][-1]["value"].rsplit("/", 1)[1]) for e in discord.embeds)
    assert links == sorted(ids)
    assert {r["state"] for r in rows(store)} == {"sent"}


def test_late_failure_does_not_overwrite_a_newer_claim(store, discord, mail, clock):
    add(store, channels=("discord",))

    def slow():
        clock.now += notify.LEASE                          # түрээс дууссан, өөр worker амжилттай илгээв
        assert notify.process_due(store) == 1
        return Response(500)
    discord.replies = [slow]
    notify.process_due(store)
    assert rows(store)[0]["state"] == "sent"


def test_recording_sent_is_retried_when_db_is_locked(store, discord, mail, monkeypatch):
    add(store, channels=("discord",))
    real, failures = notify._execute, [1, 1]

    def flaky(conn, sql, args):
        if "'sent'" in sql and failures:
            failures.pop()
            raise sqlite3.OperationalError("database is locked")
        return real(conn, sql, args)
    monkeypatch.setattr(notify, "_execute", flaky)
    assert notify.process_due(store) == 1 and rows(store)[0]["state"] == "sent"


# ------------------------------------------------------------ тохиргоо
@pytest.mark.parametrize("url", [
    "", "http://discord.com/api/webhooks/123456789012345678/" + TOKEN,
    "https://discord.com.evil.example/api/webhooks/123456789012345678/" + TOKEN,
    "https://evil.example/https://discord.com/api/webhooks/123456789012345678/" + TOKEN,
    "https://discord.com@evil.example/api/webhooks/123456789012345678/" + TOKEN,
    WEBHOOK + "\n", WEBHOOK + "/../x", WEBHOOK + "?a=b", "https://discord.com/api/webhooks/1/x",
])
def test_bad_webhook_is_never_contacted(store, discord, mail, url):
    store.discord_webhook = url
    add(store)
    assert notify.channel_status(store) == {"discord": False, "email": True}
    assert notify.process_due(store) == 1
    row, = rows(store)
    assert (row["state"], row["attempts"], row["last_error"]) == ("skipped", 0, None)
    assert not notify.send_test(store, "discord")[0] and not discord.calls


@pytest.mark.parametrize("change", [
    {"gmail_user": ""}, {"gmail_app_password": ""}, {"pastor_emails": []}, {"smtp_host": ""},
    {"pastor_emails": ["ok@example.mn", "bad"]}, {"pastor_emails": ["a@example.mn\nBcc: b@example.mn"]},
])
def test_incomplete_email_is_skipped(store, discord, mail, change):
    for k, v in change.items():
        setattr(store, k, v)
    add(store)
    assert notify.channel_status(store) == {"discord": True, "email": False}
    notify.process_due(store)
    assert rows(store, "email")[0]["state"] == "skipped" and not mail.connects


def test_send_test(store, discord, mail):
    for ch in notify.CHANNELS:
        ok, message = notify.send_test(store, ch)
        assert ok and TOKEN not in message
    assert discord.calls[0]["json"]["allowed_mentions"] == {"parse": []} and len(mail.sent) == 1
    assert notify.send_test(store, "sms")[0] is False
    discord.replies = [Response(404)]
    ok, message = notify.send_test(store, "discord")
    assert not ok and "HTTP 404" in message
    discord.replies = [Response(429, {"retry_after": 5})]
    assert notify.send_test(store, "discord")[0] is False


# ------------------------------------------------------------ worker
@pytest.fixture
def worker(cfg, discord, mail, monkeypatch):
    """Жинхэнэ цагтай, POLL урт: зөвхөн wake() л сэрээж чадна. Төгсгөлд thread-үүд зогсоно."""
    db.init(cfg)
    monkeypatch.setattr(notify, "POLL", 60)
    monkeypatch.setattr(notify, "_workers", {})
    stop = threading.Event()
    real = notify._run_channel

    def run(c, channel):
        if stop.is_set():
            raise SystemExit
        return real(c, channel)
    loop = notify._loop

    def quiet_loop(*args):
        try:
            loop(*args)
        except SystemExit:
            pass
    monkeypatch.setattr(notify, "_loop", quiet_loop)
    monkeypatch.setattr(notify, "_run_channel", run)
    yield cfg
    stop.set()
    notify.wake()
    for t, _ in notify._workers.values():
        t.join(5)
        assert not t.is_alive()


def until(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def states(cfg, channel):
    return [r["state"] for r in rows(cfg, channel)]


def test_worker_sends_backlog_at_start_and_wakes(worker, discord, mail):
    add(worker)                                            # өмнөх ажиллагаанаас үлдсэн мөр
    notify.start_worker(worker)
    assert until(lambda: states(worker, "discord") == states(worker, "email") == ["sent"])
    add(worker)
    notify.wake()
    assert until(lambda: states(worker, "discord") == states(worker, "email") == ["sent", "sent"])
    assert len(discord.calls) == len(mail.sent) == 2


def test_start_worker_twice_starts_one_set_of_daemons(worker):
    notify.start_worker(worker)
    before = dict(notify._workers)
    notify.start_worker(worker)
    assert notify._workers == before and len(before) == 2
    assert all(t.daemon for t, _ in before.values())


def test_hanging_channel_does_not_delay_the_other(worker, discord, mail):
    release, entered = threading.Event(), threading.Event()

    def hang():
        entered.set()
        release.wait(10)
        return Response(200)
    discord.replies = [hang]
    add(worker)
    notify.start_worker(worker)
    try:
        assert entered.wait(5)
        assert until(lambda: states(worker, "email") == ["sent"])
        add(worker)                                        # гацсан гүйлтийн дундуур wake
        notify.wake()
        assert until(lambda: states(worker, "email") == ["sent", "sent"])
        assert states(worker, "discord") == ["pending", "pending"]
    finally:
        release.set()
    assert until(lambda: states(worker, "discord") == ["sent", "sent"])
    assert len(discord.calls) == 2


def test_worker_survives_errors(worker, discord, mail, monkeypatch, caplog):
    real, broken = db.connect, threading.Event()
    broken.set()

    def connect(c):
        if broken.is_set() and threading.current_thread().name.startswith("notify-"):
            raise sqlite3.OperationalError(WEBHOOK)
        return real(c)
    monkeypatch.setattr(db, "connect", connect)
    add(worker)
    notify.start_worker(worker)
    assert until(lambda: caplog.text.count("OperationalError") >= 2)
    assert TOKEN not in caplog.text
    broken.clear()
    notify.wake()
    assert until(lambda: states(worker, "discord") == states(worker, "email") == ["sent"])


def test_wake_without_worker_is_harmless(monkeypatch):
    monkeypatch.setattr(notify, "_workers", {})
    notify.wake()
