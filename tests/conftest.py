"""Нийтлэг fixture. Ямар ч тест жинхэнэ сүлжээнд гарахгүй: socket түвшинд хориглосон."""
import os
import smtplib
import socket
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402

TOKEN = "S3cretTok-" + "x" * 58
WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/" + TOKEN
APP_PW = "abcdefghijklmnop"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def blocked(*a, **k):
        raise AssertionError("тест сүлжээнд гарах гэж оролдлоо")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    for key in list(os.environ):
        if key.startswith("PRAYER_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "no.env")


@pytest.fixture
def cfg(tmp_path):
    return config.Config(
        data_dir=tmp_path / "data", base_url="http://127.0.0.1:5050", discord_webhook=WEBHOOK,
        gmail_user="church@gmail.com", gmail_app_password=APP_PW, pastor_emails=["pastor@example.mn"])


class Response:
    def __init__(self, status=200, json=None, headers=None):
        self.status_code, self._json, self.headers = status, json, headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class Discord:
    """requests.post-ийн орлуулагч. replies: Response | Exception | callable; дууссаны дараа 200."""

    def __init__(self):
        self.calls, self.replies = [], []

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        reply = self.replies.pop(0) if self.replies else Response(200, {"id": "1"})
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def embeds(self):
        return [c["json"]["embeds"][0] for c in self.calls]


class Mail:
    def __init__(self):
        self.sent, self.logins, self.connects = [], [], []
        self.connect_error = self.login_error = self.send_error = self.quit_error = None
        self.refused = {}


@pytest.fixture
def discord(monkeypatch):
    d = Discord()
    monkeypatch.setattr(requests, "post", d)
    return d


@pytest.fixture
def mail(monkeypatch):
    m = Mail()

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            m.connects.append((host, port, timeout, context))
            if m.connect_error:
                raise m.connect_error

        def login(self, user, password):
            m.logins.append((user, password))
            if m.login_error:
                raise m.login_error

        def send_message(self, msg):
            if m.send_error:
                raise m.send_error
            m.sent.append(msg)
            return m.refused

        def quit(self):
            if m.quit_error:
                raise m.quit_error

        def close(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return m
