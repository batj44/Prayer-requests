"""Хэрэглэгч удирдах: python manage.py {create-pastor|set-password|list-users|deactivate}"""
from __future__ import annotations

import argparse
import getpass
import re
import sqlite3
import sys

import config
import db
import security


def _ask_password() -> str | None:
    pw = getpass.getpass(f"Нууц үг ({security.PW_MIN}–{security.PW_MAX} тэмдэгт): ")
    if not security.PW_MIN <= len(pw) <= security.PW_MAX:
        print("Нууц үгийн урт тохирохгүй байна.", file=sys.stderr)
        return None
    if getpass.getpass("Дахин оруулна уу: ") != pw:
        print("Нууц үг таарахгүй байна.", file=sys.stderr)
        return None
    return pw


def _missing(username: str) -> int:
    print(f"Хэрэглэгч олдсонгүй: {username}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Залбирлын хүсэлт: хэрэглэгч удирдах")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-pastor", help="пасторын эрх үүсгэх")
    c.add_argument("username")
    c.add_argument("--name", help="харагдах нэр (заагаагүй бол нэвтрэх нэр)")
    sub.add_parser("set-password", help="нууц үг солих (бүх төхөөрөмжөөс гарна)").add_argument("username")
    sub.add_parser("deactivate", help="эрхийг хаах").add_argument("username")
    sub.add_parser("list-users", help="жагсаалт")
    args = p.parse_args(argv)

    cfg = config.load()
    db.init(cfg)
    conn = db.connect(cfg)
    try:
        if args.cmd == "list-users":
            for u in db.list_users(conn):
                print(u["id"], u["username"], u["role"], "идэвхтэй" if u["active"] else "хаалттай", u["name"], sep="\t")
            return 0

        username = args.username.strip().lower()
        exists = db.user_for_login(conn, username) is not None
        if args.cmd == "deactivate":
            if not db.deactivate(conn, username):
                return _missing(username)
            print("Хаагдлаа, бүх session дууслаа.")
            return 0

        if args.cmd == "set-password":
            if not exists:
                return _missing(username)
            pw = _ask_password()
            if pw is None:
                return 1
            db.set_password(conn, username, security.hash_password(pw))
            print("Нууц үг солигдлоо, хуучин бүх session дууслаа.")
            return 0

        # create-pastor
        if not re.fullmatch(r"[a-z0-9_.-]{3,32}", username):
            print("Нэвтрэх нэр 3–32 тэмдэгт: a-z 0-9 _ . -", file=sys.stderr)
            return 1
        name = " ".join((args.name or username).split())
        if not 2 <= len(name) <= 60:
            print("Нэр 2–60 тэмдэгт байна.", file=sys.stderr)
            return 1
        if exists:
            print(f"Энэ нэр бүртгэлтэй байна: {username}", file=sys.stderr)
            return 1
        pw = _ask_password()
        if pw is None:
            return 1
        try:
            db.create_user(conn, name, username, "", security.hash_password(pw), role="pastor")
        except sqlite3.IntegrityError:
            print(f"Энэ нэр бүртгэлтэй байна: {username}", file=sys.stderr)
            return 1
        print(f"Пастор үүслээ: {username}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
