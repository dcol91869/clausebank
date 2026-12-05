"""Create users (and optionally the starter library). `python -m clausebank.seed --with-library`."""

from __future__ import annotations

import hashlib
import secrets
import sys

from sqlalchemy.orm import Session

from .db import Database
from .models import Role, User

STAFF = [
    ("Ada Author", "ada@firm.example", Role.AUTHOR),
    ("Rex Reviewer", "rex@firm.example", Role.REVIEWER),
    ("Uma User", "uma@firm.example", Role.USER),
    ("Ari Admin", "ari@firm.example", Role.ADMIN),
]


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_staff(db: Session, keys: dict[str, str] | None = None) -> dict[str, str]:
    out = {}
    for name, email, role in STAFF:
        key = (keys or {}).get(email) or "cb_" + secrets.token_urlsafe(24)
        db.add(User(name=name, email=email, role=role, api_key_hash=hash_key(key)))
        out[email] = key
    db.commit()
    return out


if __name__ == "__main__":
    database = Database()
    with database.SessionLocal() as s:
        keys = create_staff(s)
        if "--with-library" in sys.argv:
            from .sample_library import load

            users = {u.role: u for u in s.query(User)}
            load(s, users[Role.AUTHOR], users[Role.REVIEWER])
        for email, key in keys.items():
            print(f"{email:<20} {key}")
