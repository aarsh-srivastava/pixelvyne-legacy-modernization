"""Create (or reset) a PixelVyne user from the command line: the first admin of a new install.

    python scripts/create_user.py admin@example.com --name "Aarsh" --role admin
    (asks for the password twice; at least 12 characters; never echoed, logged or stored as text)

Uses APP_DATABASE_URL like the API. With --reset, an existing user gets the new password and
role, is re-activated and unlocked, and every session they had is revoked.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))   # a checkout
sys.path.insert(0, str(ROOT))                # the hosted image, where the backend is /code

from sqlalchemy import select, update  # noqa: E402

from app.database.models import User, UserSession  # noqa: E402
from app.database.session import SessionLocal  # noqa: E402
from app.security import auth  # noqa: E402


def main(argv: list[str] | None = None, ask=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("email")
    parser.add_argument("--name", default=None)
    parser.add_argument("--role", choices=["viewer", "engineer", "admin"], default="viewer")
    parser.add_argument("--reset", action="store_true", help="update an existing user instead of refusing")
    args = parser.parse_args(argv)
    password = ask("Password: ")
    if password != ask("Again: "):
        print("The two passwords differ. Nothing was changed.")
        return 2
    try:
        auth.check_password_rules(password)
    except ValueError as exc:
        print(f"{exc} Nothing was changed.")
        return 2
    email = auth.normal_email(args.email)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is not None and not args.reset:
            print(f"{email} already exists; use --reset to change its password and role. Nothing was changed.")
            return 1
        if user is None:
            user = User(email=email, name=args.name or email.split("@")[0], role=args.role, active=True, failed_logins=0,
                        password_hash=auth.hash_password(password))
            db.add(user)
            action = "created"
        else:
            user.password_hash, user.role, user.active = auth.hash_password(password), args.role, True
            user.failed_logins, user.locked_until = 0, None
            if args.name:
                user.name = args.name
            db.execute(update(UserSession).where(UserSession.user_id == user.id).values(revoked=True))
            action = "reset"
        db.commit()
        auth.audit(db, None, f"user_{action}_from_cli", target_type="user", target_id=user.id,
                   detail={"email": email, "role": args.role}, email="command line")
    print(f"{email} {action} with role {args.role}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
