from pathlib import Path

import pytest

import config


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(config, "ENV_FILE", path)
    return lambda text: path.write_text(text, encoding="utf-8")


def test_defaults():
    c = config.load()
    assert (c.host, c.port, c.base_url, c.https) == ("127.0.0.1", 5050, "http://127.0.0.1:5050", False)
    assert c.data_dir == config.ROOT / "data"
    assert (c.smtp_host, c.smtp_port) == ("smtp.gmail.com", 465)
    assert c.server_names == [] and c.pastor_emails == []
    assert c.invite_code == c.discord_webhook == c.gmail_user == c.gmail_app_password == ""
    assert config.Config().data_dir == Path("data")


def test_every_variable(monkeypatch, tmp_path):
    for k, v in {
        "HOST": "0.0.0.0", "PORT": "8000", "DATA_DIR": str(tmp_path), "BASE_URL": "https://p.example.mn/",
        "HTTPS": "1", "SERVER_NAMES": "P.example.mn, www.example.mn,", "INVITE_CODE": "код",
        "DISCORD_WEBHOOK": "w", "SMTP_HOST": "mail.x", "SMTP_PORT": "466", "GMAIL_USER": "a@gmail.com",
        "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop", "PASTOR_EMAILS": "a@x.mn, b@x.mn",
    }.items():
        monkeypatch.setenv("PRAYER_" + k, v)
    assert config.load() == config.Config(
        host="0.0.0.0", port=8000, data_dir=tmp_path, base_url="https://p.example.mn", https=True,
        server_names=["p.example.mn", "www.example.mn"], invite_code="код", discord_webhook="w",
        smtp_host="mail.x", smtp_port=466, gmail_user="a@gmail.com", gmail_app_password="abcdefghijklmnop",
        pastor_emails=["a@x.mn", "b@x.mn"])


def test_env_file_syntax(env_file):
    env_file("""\ufeff# тайлбар
export PRAYER_PORT=6000
PRAYER_INVITE_CODE="a # b=c"   # тайлбар
PRAYER_GMAIL_USER = a@gmail.com # тайлбар
PRAYER_DISCORD_WEBHOOK=   # хоосон
PRAYER_SMTP_HOST='mail.x'
энэ мөр буруу
""")
    c = config.load()
    assert (c.port, c.invite_code, c.gmail_user, c.discord_webhook, c.smtp_host) == (
        6000, "a # b=c", "a@gmail.com", "", "mail.x")
    assert c.base_url == "http://127.0.0.1:6000"


def test_environment_beats_file(env_file, monkeypatch):
    env_file("PRAYER_INVITE_CODE=file\nPRAYER_PORT=6000\n")
    monkeypatch.setenv("PRAYER_INVITE_CODE", "env")
    assert (config.load().invite_code, config.load().port) == ("env", 6000)


def test_relative_data_dir_is_under_project(monkeypatch, tmp_path):
    monkeypatch.setenv("PRAYER_DATA_DIR", "other")
    monkeypatch.chdir(tmp_path)
    assert config.load().data_dir == config.ROOT / "other"


@pytest.mark.parametrize("raw,want", [("true", True), ("ON", True), ("0", False), ("no", False), ("", False)])
def test_https_values(monkeypatch, raw, want):
    monkeypatch.setenv("PRAYER_HTTPS", raw)
    assert config.load().https is want


@pytest.mark.parametrize("name,value", [
    ("PRAYER_PORT", "secret-abc"), ("PRAYER_PORT", "70000"), ("PRAYER_SMTP_PORT", "0"),
    ("PRAYER_HTTPS", "secret-maybe"), ("PRAYER_BASE_URL", "javascript:secret"),
    ("PRAYER_BASE_URL", "secret.example.mn"), ("PRAYER_BASE_URL", "http://a:secret/"),
])
def test_invalid_value_names_variable_only(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert name in str(e.value) and value not in str(e.value)


def test_repr_hides_secrets(cfg):
    cfg.invite_code = "invite-secret"
    text = repr(cfg)
    for secret in (cfg.discord_webhook, cfg.gmail_app_password, cfg.gmail_user, "invite-secret", "pastor@"):
        assert secret not in text


def test_example_file_is_valid_and_lists_every_variable(monkeypatch):
    example = config.ROOT / ".env.example"
    monkeypatch.setattr(config, "ENV_FILE", example)
    c = config.load()
    assert c.discord_webhook == c.gmail_app_password == ""
    import re
    used = set(re.findall(r'"(PRAYER_[A-Z_]+)"', Path(config.__file__).read_text(encoding="utf-8")))
    listed = set(re.findall(r"^#?\s*(PRAYER_[A-Z_]+)=", example.read_text(encoding="utf-8"), re.M))
    assert used == listed
