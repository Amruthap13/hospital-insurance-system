"""Operational commands.

    python -m app.manage create-admin --email admin@hospital.example --first-name Ada --last-name Admin

The password is read from the ADMIN_PASSWORD environment variable, or prompted for (twice)
when it is not set. It is never accepted as a command-line argument, so it does not end up
in shell history or process listings. All other accounts are created through the API by an
administrator.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from sqlalchemy import select

from app.audit import record_audit
from app.auth import hash_password
from app.db.models import User, UserRole
from app.db.session import SessionLocal

MIN_ADMIN_PASSWORD = 12


def _password() -> str:
    password = os.environ.get("ADMIN_PASSWORD")
    if password is None:
        password = getpass.getpass("New administrator password: ")
        if getpass.getpass("Repeat the password: ") != password:
            raise SystemExit("Passwords do not match")
    if len(password) < MIN_ADMIN_PASSWORD:
        raise SystemExit(f"The administrator password must be at least {MIN_ADMIN_PASSWORD} characters")
    return password


def create_admin(email: str, first_name: str, last_name: str) -> None:
    email = email.strip().lower()
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == email)) is not None:
            raise SystemExit(f"An account with the email {email} already exists; nothing was changed")
        user = User(email=email, password_hash=hash_password(_password()), role=UserRole.ADMIN, first_name=first_name, last_name=last_name, is_active=True)
        db.add(user)
        db.flush()
        record_audit(db, action="admin_account_bootstrapped", entity_type="User", entity_id=user.id, actor_user_id=None, details={"source": "app.manage"})
        db.commit()
    print(f"Administrator {email} created.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.manage")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an active administrator account")
    admin.add_argument("--email", required=True)
    admin.add_argument("--first-name", required=True)
    admin.add_argument("--last-name", required=True)
    args = parser.parse_args(argv)
    if args.command == "create-admin":
        create_admin(args.email, args.first_name, args.last_name)


if __name__ == "__main__":
    main(sys.argv[1:])
