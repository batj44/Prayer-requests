"""Залбирлын хүсэлт — Flask апп. Гэрээ: SPEC.md"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

import db
import notify
import security

PAGE_SIZE = 20
SESSION_DAYS = 30
MAX_ID = 2**63 - 1                       # sqlite INTEGER-ийн дээд хязгаар
_USERNAME = re.compile(r"[a-z0-9_.-]{3,32}")
# Удирдах тэмдэгт ба текстийн чиглэл эргүүлэгч (bidi) — нэр, гарчгийг хуурамчаар харуулахаас сэргийлнэ
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_REQUEST_LIMITS = ((5, 600), (30, 86400))          # нэг итгэгч: 5/10 мин, 30/өдөр

ERRORS = {
    400: "Хүсэлт буруу байна.",
    403: "Танд энэ хуудсанд хандах эрх байхгүй байна.",
    404: "Таны хайсан хуудас байхгүй эсвэл хаяг өөрчлөгдсөн байна.",
    405: "Энэ үйлдлийг гүйцэтгэх боломжгүй.",
    413: "Илгээсэн мэдээллийн хэмжээ зөвшөөрөгдсөн хязгаараас хэтэрсэн байна.",
    429: "Оролдлогын тоо хязгаараас хэтэрлээ. Түр хүлээгээд дахин оролдоно уу.",
    500: "Системийн алдаа гарлаа. Түр хүлээгээд дахин оролдоно уу.",
}

try:
    TZ = ZoneInfo("Asia/Ulaanbaatar")
except ZoneInfoNotFoundError:
    TZ = timezone(timedelta(hours=8))


# --- оролт цэвэрлэх ---
def _text(name: str) -> str:
    """Олон мөрт текст."""
    v = request.form.get(name, "").replace("\r\n", "\n").replace("\r", "\n")
    return _UNSAFE.sub("", unicodedata.normalize("NFC", v)).strip()


def _line(name: str) -> str:
    return " ".join(_text(name).split())


def _checked(name: str) -> bool:
    return any(v.lower() in ("1", "on", "true", "yes") for v in request.form.getlist(name))


def _wait_text(seconds: int) -> str:
    return f"{seconds} секундийн" if seconds < 60 else f"{-(-seconds // 60)} минутын"


def create_app(cfg=None, start_worker: bool = True) -> Flask:
    if cfg is None:
        import config
        cfg = config.load()
    db.init(cfg)
    key = security.secret_key(cfg)

    app = Flask(__name__)
    app.secret_key = key
    app.config.update(
        MAX_CONTENT_LENGTH=64 * 1024,
        # Cookie портоор тусгаарлагддаггүй: ижил хаяг дээрх sermon-reels-ийн "session"-тэй мөргөлдөхгүй нэр
        SESSION_COOKIE_NAME="prayer_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cfg.https,
        PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
    )
    limiter = security.Limiter()
    devices = security.Devices(key)
    hosts = security.allowed_hosts(cfg)

    # --- хүсэлт бүрт ---
    def conn() -> sqlite3.Connection:
        if "db" not in g:
            g.db = db.connect(cfg)
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    @app.before_request
    def guard():
        g.user = None
        if not security.host_ok(request.headers.get("Host", ""), hosts):
            abort(400, "Энэ хаягаар хандах боломжгүй.")
        if request.endpoint in ("static", "healthz"):
            return
        # Session цэвэрлэхээс ӨМНӨ шалгана: хугацаа дууссан итгэгч алдаа биш, нэвтрэх хуудас харна
        if request.method not in ("GET", "HEAD", "OPTIONS") and not security.csrf_ok(request.form.get("csrf", "")):
            abort(400, "Хуудасны хүчинтэй хугацаа дууссан байна. Хуудсыг дахин ачаалж, үйлдлээ давтана уу.")
        uid = session.get("uid")
        if uid is not None:
            user = db.user_by_id(conn(), uid)
            if user and user["active"] and user["session_ver"] == session.get("ver"):
                g.user = user
            else:
                session.clear()

    @app.after_request
    def headers(resp):
        for k, v in security.HEADERS.items():
            resp.headers[k] = v
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def login_required(f):
        @wraps(f)
        def wrapped(*a, **kw):
            if g.user is None:
                if request.method == "GET":          # мэдэгдлийн холбоосоор орсон пастор нэвтрээд буцаж очно
                    session["next"] = request.path
                return redirect(url_for("login"), 303)
            return f(*a, **kw)
        return wrapped

    def pastor_required(f):
        @wraps(f)
        @login_required
        def wrapped(*a, **kw):
            if g.user["role"] != "pastor":
                abort(404)                           # байхгүй хуудаснаас ялгагдахгүй; DB-ээс хайхаас өмнө
            return f(*a, **kw)
        return wrapped

    def start_session(uid: int, ver: int):
        nxt = session.get("next")
        session.clear()                              # шинэ CSRF token
        session.permanent = True
        session["uid"], session["ver"] = uid, ver
        resp = redirect(nxt or url_for("home"), 303)
        resp.set_cookie(devices.COOKIE, devices.issue(uid), max_age=devices.MAX_AGE, path=url_for("login"),
                        httponly=True, samesite="Lax", secure=cfg.https)
        return resp

    def too_many(template: str, wait: int, **ctx):
        flash(f"Оролдлогын тоо хязгаараас хэтэрлээ. {_wait_text(wait)} дараа дахин оролдоно уу.", "err")
        return render_template(template, errors={}, **ctx), 429, {"Retry-After": str(wait)}

    # --- template ---
    @app.context_processor
    def common():
        return {"current_user": g.get("user"), "csrf_token": security.csrf_token,
                "categories": db.CATEGORIES, "statuses": db.STATUSES}

    @app.template_filter("dt")
    def dt(epoch):
        return datetime.fromtimestamp(epoch, TZ).strftime("%Y-%m-%d %H:%M") if epoch is not None else ""

    @app.errorhandler(HTTPException)
    def http_error(e):
        if e.code is None or e.code < 400:
            return e                                 # чиглүүлэлт (RequestRedirect)
        default = type(e).description
        message = ERRORS.get(e.code, ERRORS[400 if e.code < 500 else 500])
        if e.code == 400 and e.description != default:
            message = e.description                  # guard()-ийн өөрийн мессеж
        resp = app.make_response((render_template("error.html", code=e.code, message=message), e.code))
        if e.code == 405 and getattr(e, "valid_methods", None):
            resp.headers["Allow"] = ", ".join(e.valid_methods)
        return resp

    # --- нэвтрэлт ---
    @app.get("/")
    def home():
        if g.user is None:
            return redirect(url_for("login"), 303)
        return redirect(url_for("inbox" if g.user["role"] == "pastor" else "request_new"), 303)

    @app.get("/healthz")
    def healthz():
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            if g.user is not None:
                return redirect(url_for("home"), 303)
            return render_template("login.html", errors={}, form={"username": ""})
        username = request.form.get("username", "").strip().lower()[:64]
        password = request.form.get("password", "")
        form = {"username": username}
        user = db.user_for_login(conn(), username)
        device = devices.nonce(request.cookies.get(devices.COOKIE), user["id"]) if user else None
        if device:
            rules = [(f"dev:{device}", 10, 60)]
        else:
            ip = security.client_ip(request.remote_addr)
            rules = [(f"login:{ip}:{username}", 5, 60), (f"login:{ip}", 20, 60), (f"user:{username}", 30, 60)]
        wait, mark = limiter.take(*rules)            # шалгахаас ӨМНӨ тоолно: зэрэгцээ хүсэлтээр давахгүй
        if wait:
            return too_many("login.html", wait, form=form)
        if not security.verify_password(user, password):
            flash("Нэвтрэх нэр эсвэл нууц үг буруу байна.", "err")
            return render_template("login.html", errors={}, form=form), 400
        limiter.refund(mark, *rules)
        if session.get("next", "").startswith(("/inbox", "/settings")) and user["role"] != "pastor":
            session.pop("next")
        return start_session(user["id"], user["session_ver"])

    @app.route("/register", methods=["GET", "POST"])
    def register():
        ctx = {"invite_required": bool(cfg.invite_code)}
        if request.method == "GET":
            if g.user is not None:
                return redirect(url_for("home"), 303)
            return render_template("register.html", errors={},
                                   form={"name": "", "username": "", "contact": "", "invite_code": ""}, **ctx)
        form = {"name": _line("name"), "username": request.form.get("username", "").strip().lower(),
                "contact": _line("contact"), "invite_code": request.form.get("invite_code", "").strip()}
        password = request.form.get("password", "")
        ip = security.client_ip(request.remote_addr)
        # Чуулганы нэг Wi-Fi-аас олон хүн зэрэг бүртгүүлж болох тул өгөөмөр
        wait, _ = limiter.take((f"register:{ip}", 40, 600))
        if wait:
            return too_many("register.html", wait, form=form, **ctx)

        if cfg.invite_code:
            rule = (f"invite:{ip}", 20, 300)
            wait, mark = limiter.take(rule)
            if wait:
                return too_many("register.html", wait, form=form, **ctx)
            if not security.same(form["invite_code"], cfg.invite_code):
                # Бусад талбарыг шалгахгүй: кодгүй хүн ямар нэр бүртгэлтэйг мэдэж болохгүй
                return render_template("register.html", form=form, **ctx,
                                       errors={"invite_code": "Урилгын код буруу байна."}), 400
            limiter.refund(mark, rule)

        errors = {}
        if not 2 <= len(form["name"]) <= 60:
            errors["name"] = "Нэр 2–60 тэмдэгттэй байна."
        if not _USERNAME.fullmatch(form["username"]):
            errors["username"] = "Нэвтрэх нэр 3–32 тэмдэгттэй бөгөөд латин жижиг үсэг, тоо болон _ . - тэмдэгтээс бүрдэнэ."
        if len(form["contact"]) > 120:
            errors["contact"] = "Холбоо барих мэдээлэл 120 тэмдэгтээс хэтрэхгүй."
        if not security.PW_MIN <= len(password) <= security.PW_MAX:
            errors["password"] = f"Нууц үг {security.PW_MIN}–{security.PW_MAX} тэмдэгттэй байна."
        elif password != request.form.get("password2", ""):
            errors["password2"] = "Нууц үг хоорондоо таарахгүй байна."
        if not errors:
            try:
                uid = db.create_user(conn(), form["name"], form["username"], form["contact"],
                                     security.hash_password(password))
            except sqlite3.IntegrityError:
                errors["username"] = "Энэ нэвтрэх нэр бүртгэгдсэн байна. Өөр нэр сонгоно уу."
            else:
                session.pop("next", None)
                return start_session(uid, db.user_by_id(conn(), uid)["session_ver"])
        return render_template("register.html", errors=errors, form=form, **ctx), 400

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"), 303)

    # --- итгэгч ---
    @app.get("/requests/new")
    @login_required
    def request_new():
        return render_template("request_new.html", errors={}, form={
            "category": "", "title": "", "body": "", "confidential": False, "want_contact": False})

    @app.post("/requests")
    @login_required
    def request_create():
        form = {"category": request.form.get("category", ""), "title": _line("title"), "body": _text("body"),
                "confidential": _checked("confidential"), "want_contact": _checked("want_contact")}
        errors = {}
        if form["category"] not in db.CATEGORIES:
            errors["category"] = "Хүсэлтийн ангиллыг сонгоно уу."
        if not 2 <= len(form["title"]) <= 120:
            errors["title"] = "Гарчиг 2–120 тэмдэгттэй байна."
        if not 5 <= len(form["body"]) <= 4000:
            errors["body"] = "Хүсэлтийн агуулга 5–4000 тэмдэгттэй байна."
        if errors:
            return render_template("request_new.html", errors=errors, form=form), 400
        try:
            rid = db.create_request(conn(), g.user["id"], **form, limits=_REQUEST_LIMITS)
        except db.TooManyRequests as e:
            return too_many("request_new.html", e.retry_after, form=form)
        notify.wake()                                # commit хийгдсэн
        return redirect(url_for("request_sent", rid=rid), 303)

    @app.get(f"/requests/<int(max={MAX_ID}):rid>/sent")
    @login_required
    def request_sent(rid):
        req = db.own_request(conn(), rid, g.user["id"]) or abort(404)
        return render_template("request_sent.html", req=req)

    @app.get("/requests")
    @login_required
    def request_list():
        return render_template("request_list.html", requests=db.own_requests(conn(), g.user["id"]))

    # --- пастор ---
    @app.get("/inbox")
    @pastor_required
    def inbox():
        status = request.args.get("status", "")
        if status not in db.STATUSES:
            status = ""
        counts = db.status_counts(conn())
        pages = max(1, -(-counts[status or "all"] // PAGE_SIZE))
        page = min(max(request.args.get("page", 1, type=int), 1), pages)
        rows = db.inbox(conn(), status, PAGE_SIZE, (page - 1) * PAGE_SIZE)
        return render_template("inbox.html", requests=rows, counts=counts, status=status, page=page, pages=pages)

    @app.get(f"/inbox/<int(max={MAX_ID}):rid>")
    @pastor_required
    def inbox_detail(rid):
        req = db.any_request(conn(), rid) or abort(404)
        return render_template("inbox_detail.html", req=req, outbox=db.outbox_for(conn(), rid))

    @app.post(f"/inbox/<int(max={MAX_ID}):rid>/status")
    @pastor_required
    def inbox_status(rid):
        status = request.form.get("status", "")
        if status not in db.STATUSES:
            abort(400, "Төлөв буруу байна.")
        if not db.set_status(conn(), rid, status):
            abort(404)
        flash("Хүсэлтийн төлөвийг хадгаллаа.", "ok")
        return redirect(url_for("inbox_detail", rid=rid), 303)

    @app.post(f"/inbox/<int(max={MAX_ID}):rid>/resend")
    @pastor_required
    def inbox_resend(rid):
        if not db.any_request(conn(), rid):
            abort(404)
        if db.requeue(conn(), rid):
            notify.wake()
            flash("Мэдэгдлийг дахин илгээхээр бүртгэлээ.", "ok")
        else:
            flash("Дахин илгээх мэдэгдэл байхгүй байна.", "err")
        return redirect(url_for("inbox_detail", rid=rid), 303)

    @app.get("/settings")
    @pastor_required
    def settings():
        return render_template("settings.html", channels=notify.channel_status(cfg))

    @app.post("/settings/test")
    @pastor_required
    def settings_test():
        channel = request.form.get("channel", "")
        if channel not in db.CHANNELS:
            abort(400, "Суваг буруу байна.")
        wait, _ = limiter.take((f"test:{g.user['id']}", 5, 60))
        if wait:
            flash(f"Туршилтын тоо хязгаараас хэтэрлээ. {_wait_text(wait)} дараа дахин оролдоно уу.", "err")
        else:
            try:
                ok, message = notify.send_test(cfg, channel)
            except Exception as e:                   # мессежид нь webhook URL байж болзошгүй: зөвхөн төрлийг логлоно
                app.logger.error("send_test %s: %s", channel, type(e).__name__)
                ok, message = False, "Мэдэгдлийг илгээж чадсангүй."
            flash(str(message)[:300], "ok" if ok else "err")
        return redirect(url_for("settings"), 303)

    if start_worker:
        notify.start_worker(cfg)
    return app


if __name__ == "__main__":
    import config
    _cfg = config.load()
    from waitress import serve
    # Нэг процесс: хурдны хязгаар ба notify.wake() санах ойд байдаг
    serve(create_app(_cfg), host=_cfg.host, port=_cfg.port, threads=8, ident=None)
