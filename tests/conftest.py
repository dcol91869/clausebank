from datetime import date

import pytest
from fastapi.testclient import TestClient

from clausebank.api.app import create_app
from clausebank.db import Database
from clausebank.models import Role, User
from clausebank.sample_library import load
from clausebank.seed import STAFF, create_staff

KEYS = {email: f"test-{role.value}" for _, email, role in STAFF}
TODAY = date(2026, 12, 6)

NDA_INPUTS = {
    "parties": [
        {"name": "Harbourside Robotics Pty Ltd", "abn": "51 824 753 556", "address": "1 George St, Sydney NSW"},
        {"name": "Northshore Analytics Pty Ltd"},
    ],
    "purpose": "evaluating a potential software licence",
    "effective_date": "2026-12-07",
    "term_years": 3,
    "jurisdiction": "New South Wales",
}


@pytest.fixture
def database():
    return Database("sqlite://")


@pytest.fixture
def db(database):
    with database.SessionLocal() as s:
        create_staff(s, KEYS)
        yield s


@pytest.fixture
def users(db):
    return {u.role: u for u in db.query(User)}


@pytest.fixture
def library_db(db, users):
    load(db, users[Role.AUTHOR], users[Role.REVIEWER])
    return db


@pytest.fixture
def api(database):
    with database.SessionLocal() as s:
        create_staff(s, KEYS)
        users = {u.role: u for u in s.query(User)}
        load(s, users[Role.AUTHOR], users[Role.REVIEWER])
    return TestClient(create_app(database))


def H(role: str) -> dict:
    return {"X-API-Key": f"test-{role}"}
