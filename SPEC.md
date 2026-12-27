# Залбирлын хүсэлт — нэгдсэн гэрээ (Амийн Талх)

Итгэгч нэвтэрч залбирлын хүсэлт илгээнэ → DB-д хадгална → пасторт Discord ба Gmail мэдэгдэл очно.
sermon-reels-ээс бүрэн тусдаа апп. Python 3 + Flask + SQLite, Jinja template, build алхамгүй.
Хаяг: http://127.0.0.1:5050 . UI-ийн бүх текст монгол кирилл.

## Файлын эзэмшил (өөр агентын файлыг БҮҮ өөрчил; зөрчил олбол тайландаа бич)
- A backend: app.py, db.py, security.py, manage.py
- B frontend: templates/*.html, static/style.css, static/app.js
- C notify: notify.py, config.py, tests/*, deploy/*, README.md, .env.example, serve

## config.py (C)
`load() -> Config` (dataclass). Эх: орчны хувьсагч, дараа нь төслийн .env (өөрөө энгийнээр уншина).
Талбар: host="127.0.0.1", port=5050, data_dir=Path("data"), base_url="http://127.0.0.1:5050", https=False,
server_names=[] , invite_code="", discord_webhook="", smtp_host="smtp.gmail.com", smtp_port=465, gmail_user="",
gmail_app_password="", pastor_emails=[] .
Env нэр: PRAYER_HOST, PRAYER_PORT, PRAYER_DATA_DIR, PRAYER_BASE_URL, PRAYER_HTTPS, PRAYER_SERVER_NAMES,
PRAYER_INVITE_CODE, PRAYER_DISCORD_WEBHOOK, PRAYER_SMTP_HOST, PRAYER_SMTP_PORT, PRAYER_GMAIL_USER,
PRAYER_GMAIL_APP_PASSWORD, PRAYER_PASTOR_EMAILS (таслалаар).

## db.py (A) — SQLite data/prayer.db, WAL, foreign_keys=ON, файл 0600
`connect(cfg) -> sqlite3.Connection` (row_factory=Row, thread бүрт тусдаа холболт), `init(cfg)`.
users(id, name, username UNIQUE COLLATE NOCASE, contact, pw_hash, role 'member'|'pastor', active, session_ver, created_at)
requests(id, user_id, category, title, body, confidential 0/1, want_contact 0/1, status 'new'|'praying'|'answered',
         created_at, updated_at)
outbox(id, request_id, channel 'discord'|'email', state 'pending'|'sent'|'failed'|'skipped', attempts, next_at, last_error, sent_at)
Огноо = UTC epoch int. Хүсэлт ба хоёр outbox мөр НЭГ transaction-д бичигдэнэ.
Ангилал: health Эрүүл мэнд | family Гэр бүл | work Ажил, санхүү | faith Итгэл, сүнслэг амьдрал | thanks Талархал | other Бусад

## notify.py (C)
`start_worker(cfg)`: daemon thread, хугацаа болсон pending мөрийг илгээнэ; `wake()`: шууд сэрээнэ (хүсэлт хадгалсны дараа A дуудна);
`process_due(cfg) -> int`: нэг удаагийн синхрон гүйлт (тест). `channel_status(cfg) -> {"discord": bool, "email": bool}` (тохируулсан эсэх).
`send_test(cfg, channel) -> (ok, message)`. Backoff 30с, 2м, 10м, 1ц, 6ц; 6 оролдлогын дараа failed. Discord 429 retry_after мөрдөнө.
Тохируулаагүй суваг: 'skipped' (алдаа биш). Тасарч унасан ч мөр pending хэвээр үлдэж дахин асахад илгээгдэнэ.
Discord: embed, `allowed_mentions={"parse":[]}`, redirect дагахгүй, webhook URL-ийг discord.com pattern-аар шалгана.
Email: SMTP_SSL, UTF-8, plain + HTML (бүх утга escape), header injection-оос хамгаална.
НУУЦЛАЛ: confidential=1 бол Discord-д нэр/гарчиг/агуулга ОРОХГҮЙ («Нууц хүсэлт ирлээ» + холбоос). Email (зөвхөн пасторт) бүрэн орно.
Лог, last_error-т webhook URL, нууц үг, хүсэлтийн агуулга бичихгүй.

## Route (A), template (B)
GET / : нэвтрээгүй → /login; member → /requests/new; pastor → /inbox
GET|POST /login (username,password) → login.html
GET|POST /register (name,username,contact,password,password2,invite_code) → register.html [invite_required]
   invite_code тохируулаагүй бол бүртгэл нээлттэй; амжилттай бол шууд нэвтэрнэ, role үргэлж member
POST /logout
GET /requests/new → request_new.html [categories, form]; POST /requests (category,title,body,confidential,want_contact) → 303 /requests/<id>/sent
GET /requests/<id>/sent → request_sent.html [req]   (зөвхөн эзэн)
GET /requests → request_list.html [requests] (зөвхөн өөрийн)
GET /inbox?status=&page= → inbox.html [requests, counts, status, page, pages] (pastor)
GET /inbox/<id> → inbox_detail.html [req, outbox] (pastor); POST /inbox/<id>/status (status); POST /inbox/<id>/resend (failed/skipped → pending)
GET /settings → settings.html [channels] ; POST /settings/test (channel) (pastor) — нууц утга хэзээ ч харуулахгүй
GET /healthz → 200 "ok". Алдаа → error.html [code, message]
Бүх template-д: current_user (Row|None), csrf_token() функц, categories dict, get_flashed_messages(with_categories=True) ('ok'|'err'),
filter `dt` (epoch → Улаанбаатарын цаг, "2026-12-27 14:05"). req мөрд users.name→user_name, users.contact→contact нэмж өгнө.
Бүх POST form: <input type="hidden" name="csrf" value="{{ csrf_token() }}">. Алдаатай форм 400-аар утгаа хадгалж дахин гарна: errors dict (талбар→мессеж), form dict.
Хязгаар: name 2–60, username 3–32 [a-z0-9_.-], contact 0–120, password 10–200, title 2–120, body 5–4000.

## Аюулгүй байдал (A)
scrypt/pbkdf2 (werkzeug), нэвтрэлтийн rate limit (IP + username), бүртгэл/хүсэлтийн rate limit, timing-ийн ялгаа гаргахгүй login,
CSRF, session cookie HttpOnly+SameSite=Lax+(https үед Secure), session_ver, secret key data/secret.key 0600, IDOR шалгалт (өөр хүний → 404),
Host шалгалт, header: CSP (default-src 'self'; inline script/style БАЙХГҮЙ; font Google Fonts зөвшөөрнө), nosniff, frame-ancestors 'none',
Referrer-Policy same-origin, Cache-Control no-store (нэвтэрсэн хуудас). MAX_CONTENT_LENGTH 64 KB. X-Forwarded-For-д итгэхгүй.
manage.py: `create-pastor <username>` , `set-password <username>`, `list-users`, `deactivate <username>`; нууц үг зөвхөн getpass-аар.
app.py: `create_app(cfg=None, start_worker=True) -> Flask`; `python app.py` ажиллуулна (debug=False, threaded).

## Дизайн (B)
Амийн Талх Reel студитэй нэг гэр бүл: /data/projects/sermon-reels/web/static/login.html, index.html-ийн токен (өнгө, --grad, aurora,
шилэн surface, Unbounded + Inter, dark default + light toggle), лого static/logo.png. Гар утас эхэнд (360px), дараа desktop. Хүртээмж: label, focus, AA контраст,
prefers-reduced-motion. Дулаан, тайван өнгө аястай; хэт олон чимэглэлгүй. JS-гүй ч бүх урсгал ажиллана.
