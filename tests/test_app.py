"""Аппыг SPEC.md-ийн дагуу гаднаас нь (HTTP + DB) шалгана."""
import html
import re
import stat

import pytest
from werkzeug.security import generate_password_hash

import db
import notify
from conftest import APP_PW, TOKEN, Response

PW = "зөв-нууц-үг-123"
PW_HASH = generate_password_hash(PW, method="scrypt:1024:8:1")     # тест хурдан байх сул параметр
FORM = {"category": "health", "title": "Ээжийн төлөө", "body": "Ээжийн эдгэрлийн төлөө залбирна уу"}
_CSRF = re.compile(r'<input[^>]*name="csrf"[^>]*>')
_ips = iter(f"10.{a}.{b}.1" for a in range(256) for b in range(256))


class Browser:
    """Хуудаснаас CSRF token-оо авдаг хөтөч. Тус бүр өөр IP-тэй тул хурдны хязгаар тестүүдэд нөлөөлөхгүй."""

    def __init__(self, app):
        self.c = app.test_client()
        self.kw = {"base_url": app.config["TEST_BASE_URL"], "environ_base": {"REMOTE_ADDR": next(_ips)}}

    def get(self, path, **kw):
        return self.c.get(path, **{**self.kw, **kw})

    def raw_post(self, path, data=None, **kw):
        return self.c.post(path, data=data or {}, **{**self.kw, **kw})

    def token(self, page):
        m = _CSRF.search(self.get(page).get_data(as_text=True))
        assert m, f"{page}: csrf талбар алга"
        return html.unescape(re.search(r'value="([^"]+)"', m[0])[1])

    def post(self, path, data=None, page="/login", **kw):
        return self.raw_post(path, {**(data or {}), "csrf": self.token(page)}, **kw)

    def login(self, username, password=PW):
        return self.post("/login", {"username": username, "password": password})

    def submit(self, **over):
        r = self.post("/requests", {**FORM, **over}, page="/requests/new")
        assert r.status_code == 303, r.status_code
        return int(re.search(r"/requests/(\d+)/sent$", r.headers["Location"])[1])


def text(r):
    return html.unescape(r.get_data(as_text=True))


def query(cfg, sql, *args):
    conn = db.connect(cfg)
    try:
        rows = [dict(r) for r in conn.execute(sql, args)]
        conn.commit()
        return rows
    finally:
        conn.close()


def make_app(cfg):
    from app import create_app
    app = create_app(cfg, start_worker=False)
    app.config["TEST_BASE_URL"] = cfg.base_url
    return app


def add_user(cfg, username, role="member", name=None, contact=""):
    query(cfg, "INSERT INTO users(name, username, contact, pw_hash, role, active, session_ver, created_at)"
               " VALUES(?,?,?,?,?,1,1,1)", name or username, username, contact, PW_HASH, role)


@pytest.fixture
def app(cfg, discord, mail):
    app = make_app(cfg)
    add_user(cfg, "bold", name="Болд Нэрт", contact="99112233")
    add_user(cfg, "saraa", name="Сараа Нэрт")
    add_user(cfg, "pastor", role="pastor", name="Пастор")
    return app


@pytest.fixture
def user(app):
    def make(name=None):
        b = Browser(app)
        if name:
            assert b.login(name).status_code == 303
        return b
    return make


REG = {"name": "Шинэ Гишүүн", "username": "new.user", "contact": "88001122", "password": PW, "password2": PW,
       "invite_code": ""}


# ------------------------------------------------------------ нэвтрэлт, эрх
def test_healthz_and_home(user):
    r = user().get("/healthz")
    assert r.status_code == 200 and r.get_data(as_text=True).strip() == "ok"
    for name, target in ((None, "/login"), ("bold", "/requests/new"), ("pastor", "/inbox")):
        r = user(name).get("/")
        assert r.status_code in (302, 303) and r.headers["Location"].endswith(target)


@pytest.mark.parametrize("path", ["/requests/new", "/requests", "/requests/1/sent", "/inbox", "/inbox/1", "/settings"])
def test_anonymous_is_sent_to_login(user, path):
    r = user().get(path)
    assert r.status_code in (302, 303) and "/login" in r.headers["Location"]


def test_anonymous_post_changes_nothing(user, cfg):
    r = user().post("/requests", FORM)
    assert r.status_code in (302, 303, 401, 403)
    assert query(cfg, "SELECT * FROM requests") == []


def test_wrong_password_and_unknown_user_look_the_same(user):
    pages = []
    for name in ("bold", "nobody"):
        r = user().login(name, "буруу-нууц-үг")
        assert r.status_code in (400, 401)
        page = re.sub(r'value="[^"]*"', "", text(r)).replace(name, "")
        pages.append(page)
    assert pages[0] == pages[1] and "буруу-нууц-үг" not in pages[0]


def test_logout_and_session_cookie(user):
    b = user()
    r = b.login("bold")
    cookie = next(c for c in r.headers.getlist("Set-Cookie") if "session" in c)
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" not in cookie
    assert b.post("/logout", page="/requests/new").status_code in (302, 303)
    assert "/login" in b.get("/requests").headers["Location"]


def test_https_cookie_is_secure(cfg, discord, mail):
    cfg.https, cfg.base_url = True, "https://prayer.example.mn"
    app = make_app(cfg)
    add_user(cfg, "bold")
    r = Browser(app).login("bold")
    assert r.status_code == 303
    cookies = r.headers.getlist("Set-Cookie")
    assert cookies and all("Secure" in c for c in cookies)


@pytest.mark.parametrize("change", ["active = 0", "session_ver = session_ver + 1"])
def test_deactivation_and_version_change_end_live_session(user, cfg, change):
    b = user("bold")
    query(cfg, f"UPDATE users SET {change} WHERE username = 'bold'")
    assert "/login" in b.get("/requests").headers["Location"]


def test_deactivated_user_cannot_log_in(user, cfg):
    query(cfg, "UPDATE users SET active = 0 WHERE username = 'bold'")
    assert user().login("bold").status_code in (400, 401)


def test_login_is_rate_limited(user):
    b = user()
    codes = [b.login("bold", "буруу-нууц-үг").status_code for _ in range(40)]
    assert codes[0] in (400, 401) and codes[-1] == 429


# ------------------------------------------------------------ бүртгэл
@pytest.mark.parametrize("extra", [{}, {"role": "pastor", "is_pastor": "1", "active": "1", "id": "1"}])
def test_registration_logs_in_as_member_only(user, cfg, extra):
    b = user()
    r = b.post("/register", {**REG, **extra}, page="/register")
    assert r.status_code in (302, 303)
    row, = query(cfg, "SELECT * FROM users WHERE username = 'new.user'")
    assert row["role"] == "member" and PW not in row["pw_hash"]
    assert b.get("/requests/new").status_code == 200
    assert b.get("/inbox").status_code in (403, 404)


def test_first_registration_on_empty_site_is_still_a_member(cfg, discord, mail):
    b = Browser(make_app(cfg))
    b.post("/register", {**REG, "role": "pastor"}, page="/register")
    assert [u["role"] for u in query(cfg, "SELECT role FROM users")] == ["member"]


@pytest.mark.parametrize("bad", [
    {"name": "Б"}, {"name": "Б" * 61}, {"username": "ab"}, {"username": "a" * 33}, {"username": "болд"},
    {"username": "a b c"}, {"contact": "9" * 121}, {"password": "short", "password2": "short"},
    {"password": "x" * 201, "password2": "x" * 201}, {"password2": PW + "x"}, {"username": "BOLD"},
])
def test_invalid_registration_keeps_values(user, cfg, bad):
    r = user().post("/register", {**REG, **bad}, page="/register")
    assert r.status_code == 400
    assert len(query(cfg, "SELECT * FROM users")) == 3
    assert PW not in text(r)
    if "name" not in bad:
        assert REG["name"] in text(r)


def test_invite_code(cfg, discord, mail):
    cfg.invite_code = "урилга-77"
    app = make_app(cfg)
    b = Browser(app)
    assert "invite_code" in text(b.get("/register")) and "урилга-77" not in text(b.get("/register"))
    for code in ("", "буруу"):
        r = b.post("/register", {**REG, "invite_code": code}, page="/register")
        assert r.status_code == 400 and "урилга-77" not in text(r)
    assert query(cfg, "SELECT * FROM users") == []
    assert b.post("/register", {**REG, "invite_code": "урилга-77"}, page="/register").status_code in (302, 303)


# ------------------------------------------------------------ CSRF, Host, header
@pytest.mark.parametrize("who,page,path,data", [
    (None, "/login", "/login", {"username": "bold", "password": PW}),
    (None, "/register", "/register", REG),
    ("bold", "/requests/new", "/requests", FORM),
    ("bold", "/requests/new", "/logout", {}),
    ("pastor", "/settings", "/inbox/1/status", {"status": "answered"}),
    ("pastor", "/settings", "/inbox/1/resend", {}),
    ("pastor", "/settings", "/settings/test", {"channel": "discord"}),
])
def test_every_post_needs_own_csrf_token(user, cfg, discord, mail, who, page, path, data):
    user("saraa").submit()
    query(cfg, "UPDATE outbox SET state = 'failed'")
    before = query(cfg, "SELECT * FROM users"), query(cfg, "SELECT * FROM requests"), query(cfg, "SELECT * FROM outbox")
    b, other = user(who), user("saraa")
    b.get(page)
    for token in (None, "", "wrong", other.token("/requests/new")):
        r = b.raw_post(path, data if token is None else {**data, "csrf": token})
        assert r.status_code in (400, 403), token
    after = query(cfg, "SELECT * FROM users"), query(cfg, "SELECT * FROM requests"), query(cfg, "SELECT * FROM outbox")
    assert before == after and not discord.calls and not mail.sent
    if who:
        assert b.get(page).status_code == 200                  # logout ч хийгдээгүй


@pytest.mark.parametrize("path", ["/logout", "/inbox/1/status", "/inbox/1/resend", "/settings/test"])
def test_state_changes_reject_get(user, path):
    assert user("pastor").get(path).status_code in (404, 405)


def test_unknown_host_rejected(user):
    b = user()
    assert b.get("/login", base_url="http://evil.example").status_code in (400, 403, 404)
    assert b.get("/login", base_url="http://127.0.0.1:5050").status_code == 200


def test_server_names_are_accepted(cfg, discord, mail):
    cfg.server_names = ["prayer.example.mn"]
    b = Browser(make_app(cfg))
    assert b.get("/login", base_url="http://prayer.example.mn").status_code == 200


def test_security_headers(user):
    for b, path in ((user(), "/login"), (user("bold"), "/requests"), (user(), "/нет")):
        h = b.get(path).headers
        csp = h["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
        assert h["X-Content-Type-Options"] == "nosniff" and h["Referrer-Policy"] == "same-origin"
    assert "no-store" in user("bold").get("/requests").headers["Cache-Control"]


def test_pages_have_no_inline_script_or_style(user, cfg):
    bold, pastor = user("bold"), user("pastor")
    rid = bold.submit()
    pages = [(user(), p) for p in ("/login", "/register", "/missing")]
    pages += [(bold, p) for p in ("/requests/new", "/requests", f"/requests/{rid}/sent")]
    pages += [(pastor, p) for p in ("/inbox", f"/inbox/{rid}", "/settings")]
    for b, path in pages:
        body = b.get(path).get_data(as_text=True)
        assert not re.search(r"<script(?![^>]*\bsrc=)", body), path
        assert not re.search(r"<style|<[^>]+\s(?:style|on[a-z]+)=", body), path


def test_large_body_rejected(user, cfg):
    b = user("bold")
    r = b.post("/requests", {**FORM, "body": "x" * 70_000}, page="/requests/new")
    assert r.status_code == 413 and query(cfg, "SELECT * FROM requests") == []


# ------------------------------------------------------------ хүсэлт ба гишүүд хоорондын хандалт
def test_submit_creates_request_and_outbox(user, cfg):
    b = user("bold")
    rid = b.submit(want_contact="1", user_id="2", status="answered")
    req, = query(cfg, "SELECT r.*, u.username FROM requests r JOIN users u ON u.id = r.user_id")
    assert (req["username"], req["status"], req["confidential"], req["want_contact"]) == ("bold", "new", 0, 1)
    assert (req["category"], req["title"], req["body"]) == tuple(FORM.values())
    out = query(cfg, "SELECT * FROM outbox WHERE request_id = ?", rid)
    assert {(o["channel"], o["state"], o["attempts"]) for o in out} == {("discord", "pending", 0), ("email", "pending", 0)}
    assert b.get(f"/requests/{rid}/sent").status_code == 200
    assert FORM["title"] in text(b.get("/requests"))


def test_submit_wakes_worker_after_commit(user, cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(notify, "wake", lambda: seen.append(len(query(cfg, "SELECT * FROM outbox"))))
    user("bold").submit()
    assert seen == [2]


@pytest.mark.parametrize("bad", [
    {"category": "evil"}, {"category": ""}, {"title": "x"}, {"title": "x" * 121}, {"title": "   "},
    {"body": "abcd"}, {"body": "x" * 4001},
])
def test_invalid_request_keeps_values(user, cfg, bad):
    r = user("bold").post("/requests", {**FORM, **bad}, page="/requests/new")
    assert r.status_code == 400 and query(cfg, "SELECT * FROM requests") == []
    kept = "title" if "body" in bad else "body"
    assert FORM[kept] in text(r)


def test_limits_are_inclusive(user, cfg):
    user("bold").submit(title="x" * 120, body="y" * 4000)
    user("bold").submit(title="xx", body="yyyyy")
    assert len(query(cfg, "SELECT * FROM requests")) == 2


def test_member_cannot_reach_another_members_request(user, cfg):
    rid = user("bold").submit(title="Хувийн гарчиг", body="Хувийн агуулга")
    other = user("saraa")
    r, missing = other.get(f"/requests/{rid}/sent"), other.get("/requests/99999/sent")
    assert r.status_code == missing.status_code == 404
    assert text(r) == text(missing)
    for page in ("/requests", "/requests/new"):
        assert "Хувийн" not in text(other.get(page)) and "Болд" not in text(other.get(page))


def test_member_cannot_use_pastor_pages(user, cfg, discord, mail):
    b = user("bold")
    rid = b.submit()
    query(cfg, "UPDATE outbox SET state = 'failed'")
    for path in ("/inbox", f"/inbox/{rid}", "/settings"):
        assert b.get(path).status_code in (403, 404), path
    for path, data in ((f"/inbox/{rid}/status", {"status": "answered"}), (f"/inbox/{rid}/resend", {}),
                       ("/settings/test", {"channel": "discord"})):
        assert b.post(path, data, page="/requests/new").status_code in (403, 404), path
    assert query(cfg, "SELECT status FROM requests") == [{"status": "new"}]
    assert {o["state"] for o in query(cfg, "SELECT state FROM outbox")} == {"failed"}
    assert not discord.calls and not mail.sent


def test_user_text_is_escaped(user, cfg):
    evil = '<img src=x onerror=alert(1)>"\'{{7*7}}'
    query(cfg, "UPDATE users SET name = ?, contact = ? WHERE username = 'bold'", evil, evil)
    b, pastor = user("bold"), user("pastor")
    rid = b.submit(title=evil, body=evil)
    for who, path in ((b, "/requests"), (b, f"/requests/{rid}/sent"), (pastor, "/inbox"), (pastor, f"/inbox/{rid}")):
        body = who.get(path).get_data(as_text=True)
        assert "<img src=x" not in body, path
    r = b.post("/requests", {**FORM, "title": evil, "body": evil, "category": "bad"}, page="/requests/new")
    assert "<img src=x" not in r.get_data(as_text=True)


# ------------------------------------------------------------ пастор
def test_pastor_reads_filters_and_updates(user, cfg):
    rid = user("bold").submit(want_contact="1")
    p = user("pastor")
    assert FORM["title"] in text(p.get("/inbox")) and "Болд Нэрт" in text(p.get("/inbox"))
    detail = text(p.get(f"/inbox/{rid}"))
    assert all(v in detail for v in ("Болд Нэрт", "99112233", FORM["title"], FORM["body"]))
    r = p.post(f"/inbox/{rid}/status", {"status": "praying"}, page=f"/inbox/{rid}")
    assert r.status_code in (302, 303)
    assert query(cfg, "SELECT status FROM requests") == [{"status": "praying"}]
    assert FORM["title"] in text(p.get("/inbox?status=praying"))
    assert FORM["title"] not in text(p.get("/inbox?status=new"))
    assert p.post(f"/inbox/{rid}/status", {"status": "evil"}, page=f"/inbox/{rid}").status_code == 400
    assert query(cfg, "SELECT status FROM requests") == [{"status": "praying"}]
    assert p.get("/inbox/99999").status_code == 404


def test_inbox_pages(user, cfg):
    p = user("pastor")
    uid = query(cfg, "SELECT id FROM users WHERE username = 'bold'")[0]["id"]
    for i in range(120):
        query(cfg, "INSERT INTO requests(user_id, category, title, body, confidential, want_contact, status, created_at,"
                   " updated_at) VALUES(?,'other',?,'агуулга',0,0,'new',?,?)", uid, f"гарчиг-{i:03}", i, i)
    first, second = (set(re.findall(r"гарчиг-\d{3}", text(p.get(f"/inbox?page={n}")))) for n in (1, 2))
    assert "гарчиг-119" in first and second and not first & second
    for bad in ("0", "-1", "abc", "99999999999999999999"):
        assert p.get(f"/inbox?page={bad}").status_code in (200, 400, 404)


def test_settings_never_show_secrets(user, cfg):
    cfg.invite_code = "урилга-77"
    body = text(user("pastor").get("/settings"))
    for secret in (TOKEN, cfg.discord_webhook, APP_PW, "урилга-77"):
        assert secret not in body


def test_settings_test_button(user, cfg, discord, mail):
    p = user("pastor")
    for ch in notify.CHANNELS:
        assert p.post("/settings/test", {"channel": ch}, page="/settings").status_code in (200, 302, 303)
    assert len(discord.calls) == len(mail.sent) == 1
    discord.replies = [RuntimeError(cfg.discord_webhook)]
    p.post("/settings/test", {"channel": "discord"}, page="/settings")
    assert TOKEN not in text(p.get("/settings"))
    r = p.post("/settings/test", {"channel": "sms"}, page="/settings")
    assert r.status_code in (302, 303, 400) and len(discord.calls) == 2


# ------------------------------------------------------------ outbox эцсээс эцэст
def test_confidential_end_to_end(user, cfg, discord, mail):
    b, p = user("bold"), user("pastor")
    rid = b.submit(title="Маш хувийн", body="Нууц агуулга энд", confidential="1")
    assert query(cfg, "SELECT confidential FROM requests") == [{"confidential": 1}]
    assert notify.process_due(cfg) == 2
    sent = str(discord.calls[0]["json"])
    for value in ("Маш", "хувийн", "агуулга", "Болд", "99112233"):
        assert value not in sent
    assert f"/inbox/{rid}" in sent
    plain = mail.sent[0].get_body(("plain",)).get_content()
    assert all(v in plain for v in ("Маш хувийн", "Нууц агуулга энд", "Болд Нэрт"))
    assert "Маш хувийн" not in mail.sent[0]["Subject"]
    assert "Нууц агуулга энд" in text(p.get(f"/inbox/{rid}"))
    assert user("saraa").get(f"/requests/{rid}/sent").status_code == 404


def test_failed_channel_is_kept_and_pastor_can_resend(user, cfg, discord, mail):
    b, p = user("bold"), user("pastor")
    rid = b.submit()
    discord.replies = [Response(500)]
    assert notify.process_due(cfg) == 1
    states = "SELECT channel, state, attempts FROM outbox ORDER BY channel"
    assert query(cfg, states) == [{"channel": "discord", "state": "pending", "attempts": 1},
                                  {"channel": "email", "state": "sent", "attempts": 1}]
    query(cfg, "UPDATE outbox SET state = 'failed', attempts = 6 WHERE channel = 'discord'")
    assert p.post(f"/inbox/{rid}/resend", page=f"/inbox/{rid}").status_code in (302, 303)
    assert notify.process_due(cfg) == 1                        # аль хэдийн очсон имэйл дахин явахгүй
    assert len(discord.calls) == 2 and len(mail.sent) == 1
    assert {o["state"] for o in query(cfg, states)} == {"sent"}


def test_skipped_can_be_resent_after_configuration(user, cfg, discord, mail):
    webhook, cfg.discord_webhook = cfg.discord_webhook, ""
    rid = user("bold").submit()
    assert notify.process_due(cfg) == 1
    cfg.discord_webhook = webhook
    p = user("pastor")
    p.post(f"/inbox/{rid}/resend", page=f"/inbox/{rid}")
    assert notify.process_due(cfg) == 1 and len(discord.calls) == 1


def test_request_is_accepted_while_channels_are_down(user, cfg, discord, mail):
    discord.replies = [Response(503)]
    mail.connect_error = OSError("down")
    b = user("bold")
    b.submit()
    assert notify.process_due(cfg) == 0
    assert FORM["title"] in text(b.get("/requests"))
    assert {o["state"] for o in query(cfg, "SELECT state FROM outbox")} == {"pending"}


# ------------------------------------------------------------ файлын эрх
def test_private_files(app, cfg):
    for name in ("prayer.db", "secret.key"):
        assert stat.S_IMODE((cfg.data_dir / name).stat().st_mode) == 0o600
    assert query(cfg, "PRAGMA journal_mode") == [{"journal_mode": "wal"}]
