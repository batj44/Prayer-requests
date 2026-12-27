# Залбирлын хүсэлт — Амийн Талх

Гишүүн нэвтэрч залбирлын хүсэлт илгээнэ. Хүсэлт SQLite-д хадгалагдаж, пасторт Discord ба Gmail-ээр мэдэгдэл очно.
Аль нэг суваг тохируулаагүй байсан ч сайт ажиллана, хүсэлт бүгд пасторын хуудсанд (`/inbox`) харагдана.

## Дэлгэцийн зураг

### «Оройн сүм» (одоо ашиглаж байгаа загвар)

![«Оройн сүм» загвар, компьютер](docs/vigil-desktop.jpg)

![«Оройн сүм» загвар, гар утас](docs/vigil-mobile.jpg)

### «Өглөөний гэрэл» (хоёр дахь хувилбар)

![«Өглөөний гэрэл» загвар, компьютер](docs/dawn-desktop.jpg)

![«Өглөөний гэрэл» загвар, гар утас](docs/dawn-mobile.jpg)

Зураг дээрх нэр, утас, хүсэлтүүд нь туршилтын мэдээлэл.

## Суулгах

```sh
cd /data/projects/prayer-requests
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env
```

## Пасторын эрх үүсгэх

```sh
.venv/bin/python manage.py create-pastor pastor --name "Пастор Нэр"
```

Нууц үгийг асууна (10–200 тэмдэгт). Сайтаар бүртгүүлсэн хүн үргэлж энгийн гишүүн болно.
Бусад тушаал: `set-password <нэр>`, `list-users`, `deactivate <нэр>`.

## Discord webhook

Залбирлын хүсэлт хувийн мэдээлэл тул **зөвхөн пастор хардаг тусдаа суваг** үүсгэ. Reel студийн webhook-ийг бүү ашигла.

1. Discord-д хаалттай (private) суваг үүсгэнэ.
2. Сувгийн тохиргоо → **Integrations → Webhooks → New Webhook → Copy Webhook URL**.
3. `.env` → `PRAYER_DISCORD_WEBHOOK=https://discord.com/api/webhooks/…`

Энэ URL нууц үгтэй адил: мэдсэн хүн бүр суваг руу бичиж чадна. Алдагдвал Discord дээр устгаад шинээр үүсгэ.

«Нууц» гэж тэмдэглэсэн хүсэлтийн нэр, гарчиг, агуулга Discord руу **явахгүй**, зөвхөн холбоос очно.
Энгийн хүсэлтийн нэр, гарчиг, агуулга очно. Утас зэрэг холбоо барих мэдээлэл зөвхөн имэйл ба сайтад байна.

## Gmail App Password

1. Илгээх Google данс дээр **2-Step Verification** асаана: <https://myaccount.google.com/security>. Үүнгүйгээр App Password үүсгэх боломжгүй.
2. <https://myaccount.google.com/apppasswords> → нэр өгөөд үүсгэнэ → 16 тэмдэгт гарна.
3. `.env`:

```sh
PRAYER_GMAIL_USER=church@gmail.com
PRAYER_GMAIL_APP_PASSWORD=abcd efgh ijkl mnop
PRAYER_PASTOR_EMAILS=pastor@example.mn
```

Имэйлд нууц хүсэлт ч бүтнээрээ очдог тул `PRAYER_PASTOR_EMAILS`-д зөвхөн пасторын хаяг бич.

## Ажиллуулах

```sh
./serve
```

<http://127.0.0.1:5050> → пастороор нэвтэрч **Тохиргоо** хуудаснаас суваг бүрийг туршина.
`.env` өөрчилбөл дахин асаана. Бүх хувьсагчийн тайлбар `.env.example`-д бий.

## systemd

`deploy/prayer-requests.service` доторх `User`, `Group`, замыг шалгаад:

```sh
sudo cp deploy/prayer-requests.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now prayer-requests
journalctl -u prayer-requests -f
```

`ProtectHome=yes` тул төсөл `/home` дотор байвал энэ мөрийг `ProtectHome=read-only` болгоно.

## Мэдэгдэл хэрхэн хүргэгддэг вэ

- Хүсэлттэй хамт суваг тус бүрийн мөр DB-д бичигдэж, үнэхээр илгээгдэх хүртэл хүлээгдэнэ. Сервер унтарсан ч алдагдахгүй.
- Бүтэхгүй бол 30 с, 2 мин, 10 мин, 1 цаг, 6 цагийн дараа дахин оролдоно. 6 дахь удаад бүтэхгүй бол «failed» болно.
- Тохируулаагүй суваг «skipped» болно. Хоёуланг нь хүсэлтийн хуудаснаас **дахин илгээж** болно.
- Discord ба имэйл бие биенээ хүлээхгүй.
- **Давхар мэдэгдэл ирж болох тохиолдол:** илгээсний дараа, «илгээсэн» гэж бичихээс өмнө процесс унавал 15 минутын дараа
  дахин илгээнэ. Хүсэлт алдсанаас давхар ирсэн нь дээр гэж ингэж сонгосон. Давхар имэйл ижил `Message-ID`-тай тул
  шуудангийн програм нэгтгэж болно, Discord-д хоёр харагдана.

## Нөөцлөлт

Ажиллаж байх үед `prayer.db`-г шууд `cp` хийж болохгүй (WAL). Ингэж хуулна:

```sh
( umask 077; mkdir -p ~/prayer-backup
  .venv/bin/python -c 'import sqlite3,sys; s=sqlite3.connect("data/prayer.db"); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close()' \
  ~/prayer-backup/prayer-$(date +%F).db )
```

Нөөцөд бүх хүсэлт ил байгаа тул өөр газар хадгалбал шифрлэ. `.env`-г тусад нь аюулгүй газар хадгал.

Сэргээх: сайтыг зогсоож, `data/prayer.db-wal` ба `data/prayer.db-shm`-ийг устгаад, нөөцийг `data/prayer.db` болгон хуулж
`chmod 600` хийгээд асаана. Нөөцлөх үед хүлээгдэж байсан мэдэгдэл дахин илгээгдэж магадгүй.

## Интернетэд гаргахын өмнө

Апп өөрөө TLS хийдэггүй. `PRAYER_HOST=127.0.0.1` хэвээр үлдээж, өмнө нь TLS-тэй reverse proxy тавина.

1. `.env`:

```sh
PRAYER_BASE_URL=https://prayer.example.mn
PRAYER_HTTPS=1
PRAYER_SERVER_NAMES=prayer.example.mn
PRAYER_INVITE_CODE=таамаглахад-хэцүү-код
```

2. Proxy, жишээ нь Caddy (TLS сертификатыг өөрөө авна):

```
prayer.example.mn {
    reverse_proxy 127.0.0.1:5050
}
```

nginx бол `proxy_set_header Host $host;` заавал нэмнэ, үгүй бол Host шалгалтад унана.

3. **Нэвтрэх оролдлогын хязгаарыг proxy дээр бас тавь** (nginx `limit_req`, `/login` ба `/register`).
   Апп `X-Forwarded-For`-д итгэдэггүй тул proxy-ийн ард бүх зочин нэг IP мэт харагдаж, нэг хүний олон буруу оролдлого
   бусдын шинэ төхөөрөмжөөс нэвтрэхийг түр хааж чадна.
4. Урилгын кодыг зөвхөн гишүүдэд өг. Код хоосон бол хэн ч бүртгүүлж чадна.
5. Галт хананд зөвхөн 443 (ба 80) нээлттэй, 5050 хаалттай байгааг шалга. Нөөцлөлтөө тохируул.

## Тест

```sh
.venv/bin/python -m pytest -q
```

Тестүүд Discord, Gmail руу хэзээ ч холбогдохгүй.
