"""Тохиргоо: орчны хувьсагч → төслийн .env → анхны утга.

Алдааны мессежид хувьсагчийн НЭР л орно, утга нь (нууц байж болох тул) орохгүй.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"", "0", "false", "no", "off"}


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 5050
    data_dir: Path = Path("data")
    base_url: str = "http://127.0.0.1:5050"
    https: bool = False
    server_names: list[str] = field(default_factory=list)
    # repr=False: Config-ийг санамсаргүй логлоход нууц гарахгүй
    invite_code: str = field(default="", repr=False)
    discord_webhook: str = field(default="", repr=False)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    gmail_user: str = field(default="", repr=False)
    gmail_app_password: str = field(default="", repr=False)
    pastor_emails: list[str] = field(default_factory=list, repr=False)


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE мөрүүд. `export `, хашилт, `#` тайлбарыг ойлгоно; хувьсагч орлуулалт хийхгүй."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.removeprefix("export ").partition("=")
        if not sep:
            continue
        value = value.strip()
        if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
            value = value[1:value.index(value[0], 1)]
        elif value.startswith("#"):
            value = ""
        else:
            value = value.split(" #", 1)[0].rstrip()
        out[key.strip()] = value
    return out


def _port(name: str, raw: str) -> int:
    try:
        port = int(raw)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name}: 1–65535 хооронд бүхэл тоо байх ёстой")
    return port


def _bool(name: str, raw: str) -> bool:
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    raise ConfigError(f"{name}: 1 эсвэл 0 байх ёстой")


def _list(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


def _base_url(name: str, raw: str) -> str:
    try:
        u = urlsplit(raw)
        ok = u.scheme in ("http", "https") and u.hostname and not (u.query or u.fragment or u.username)
        u.port  # noqa: B018 — буруу порт бол ValueError
    except ValueError:
        ok = False
    if not ok or any(c.isspace() for c in raw):
        raise ConfigError(f"{name}: http:// эсвэл https:// бүтэн хаяг байх ёстой")
    return raw.rstrip("/")


def load() -> Config:
    values = {**read_env_file(ENV_FILE), **os.environ}
    d = Config()

    def get(name: str, default: str = "") -> str:
        return values.get(name, "").strip() or default

    data_dir = Path(get("PRAYER_DATA_DIR", str(d.data_dir))).expanduser()
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir          # ажиллуулсан хавтсаас үл хамаарна
    port = _port("PRAYER_PORT", get("PRAYER_PORT", str(d.port)))
    return Config(
        host=get("PRAYER_HOST", d.host),
        port=port,
        data_dir=data_dir,
        base_url=_base_url("PRAYER_BASE_URL", get("PRAYER_BASE_URL", f"http://127.0.0.1:{port}")),
        https=_bool("PRAYER_HTTPS", get("PRAYER_HTTPS")),
        server_names=[n.lower() for n in _list(get("PRAYER_SERVER_NAMES"))],
        invite_code=get("PRAYER_INVITE_CODE"),
        discord_webhook=get("PRAYER_DISCORD_WEBHOOK"),
        smtp_host=get("PRAYER_SMTP_HOST", d.smtp_host),
        smtp_port=_port("PRAYER_SMTP_PORT", get("PRAYER_SMTP_PORT", str(d.smtp_port))),
        gmail_user=get("PRAYER_GMAIL_USER"),
        # Google нууц үгийг «abcd efgh ijkl mnop» гэж зайтай харуулдаг
        gmail_app_password="".join(get("PRAYER_GMAIL_APP_PASSWORD").split()),
        pastor_emails=_list(get("PRAYER_PASTOR_EMAILS")),
    )
