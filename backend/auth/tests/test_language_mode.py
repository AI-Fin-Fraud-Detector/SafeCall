"""GET/PUT /api/auth/language with the DB and auth dependencies replaced by fakes."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as auth


class FakeConn:
    def __init__(self, mode="en"):
        self.mode = mode
        self.updates = []

    async def fetchval(self, query, *args):
        return self.mode

    async def execute(self, query, *args):
        self.updates.append(args)
        return "UPDATE 1"


@pytest.fixture
def client():
    uid = uuid.uuid4()
    conn = FakeConn()
    user = SimpleNamespace(uuid=uid)

    async def fake_user():
        return user

    async def fake_conn():
        yield conn

    auth.app.dependency_overrides[auth.get_current_user] = fake_user
    auth.app.dependency_overrides[auth.get_db_connection] = fake_conn
    c = TestClient(auth.app)
    c.conn = conn
    c.uid = uid
    yield c
    auth.app.dependency_overrides.clear()


def test_get_defaults_to_en(client):
    r = client.get("/api/auth/language")
    assert r.status_code == 200
    assert r.json() == {"language_mode": "en"}


def test_put_zh_tw_persists_for_user(client):
    r = client.put("/api/auth/language", json={"language_mode": "zh-TW"})
    assert r.status_code == 200
    assert r.json() == {"language_mode": "zh-TW"}
    assert client.conn.updates == [("zh-TW", client.uid)]


def test_put_rejects_unknown_mode(client):
    r = client.put("/api/auth/language", json={"language_mode": "fr"})
    assert r.status_code == 422
    assert client.conn.updates == []


def test_endpoints_require_auth():
    auth.app.dependency_overrides.clear()
    c = TestClient(auth.app)
    assert c.get("/api/auth/language").status_code == 401
    assert c.put("/api/auth/language", json={"language_mode": "en"}).status_code == 401
