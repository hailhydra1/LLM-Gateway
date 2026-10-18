import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.keys import generate_key, hash_key
from app.auth.store import SqlKeyStore
from app.config import Settings
from app.db.models import ApiKey
from app.main import create_app
from app.providers.mock import MockProvider

ADMIN = {"authorization": "Bearer admin-secret"}
BODY = {"model": "mock", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'gw.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = SqlKeyStore(sessions)
    await store.init()
    app = create_app(
        Settings(admin_token="admin-secret"), providers={"mock": MockProvider()}, key_store=store
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    yield http, sessions
    await http.aclose()
    await engine.dispose()


async def _create(http, name="app1") -> dict:
    r = await http.post("/admin/keys", json={"name": name}, headers=ADMIN)
    assert r.status_code == 201
    return r.json()


async def test_created_key_works_on_chat(env):
    http, _ = env
    key = (await _create(http))["key"]
    r = await http.post(
        "/v1/chat/completions", json=BODY, headers={"authorization": f"Bearer {key}"}
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "headers,code",
    [
        ({}, "missing_api_key"),
        ({"authorization": "Basic abc"}, "missing_api_key"),
        ({"authorization": "Bearer"}, "missing_api_key"),
        ({"authorization": "Bearer gw-not-a-real-key"}, "invalid_api_key"),
    ],
)
async def test_bad_key_gets_401(env, headers, code):
    http, _ = env
    r = await http.post("/v1/chat/completions", json=BODY, headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == code
    assert r.json()["error"]["type"] == "authentication_error"


async def test_auth_checked_before_body_validation(env):
    http, _ = env
    r = await http.post("/v1/chat/completions", json={}, headers={})
    assert r.status_code == 401


async def test_key_is_never_stored_in_plaintext(env):
    http, sessions = env
    created = await _create(http)
    key = created["key"]
    async with sessions() as s:
        row = await s.scalar(select(ApiKey))
        assert row.key_hash == hash_key(key) and row.key_hash != key
        assert row.prefix == key[:7] == created["prefix"]
        # nothing in any column (or the raw table) contains the plaintext
        dump = (await s.execute(text("select * from api_keys"))).all()
    assert key not in repr(dump)


async def test_revoked_key_is_rejected(env):
    http, sessions = env
    key = (await _create(http))["key"]
    async with sessions() as s:
        row = await s.scalar(select(ApiKey))
        from datetime import UTC, datetime

        row.revoked_at = datetime.now(UTC)
        await s.commit()
    r = await http.post(
        "/v1/chat/completions", json=BODY, headers={"authorization": f"Bearer {key}"}
    )
    assert r.status_code == 401


async def test_keys_are_unique_and_prefixed(env):
    http, _ = env
    a, b = await _create(http, "a"), await _create(http, "b")
    assert a["key"] != b["key"] and a["key"].startswith("gw-")
    assert generate_key() != generate_key()


@pytest.mark.parametrize(
    "headers", [{}, {"authorization": "Bearer wrong"}, {"authorization": "Bearer "}]
)
async def test_admin_requires_admin_token(env, headers):
    http, _ = env
    r = await http.post("/admin/keys", json={"name": "x"}, headers=headers)
    assert r.status_code == 401


async def test_admin_token_cannot_call_chat_and_api_key_cannot_call_admin(env):
    http, _ = env
    r = await http.post("/v1/chat/completions", json=BODY, headers=ADMIN)
    assert r.status_code == 401
    key = (await _create(http))["key"]
    r = await http.post(
        "/admin/keys", json={"name": "x"}, headers={"authorization": f"Bearer {key}"}
    )
    assert r.status_code == 401


async def test_blank_admin_token_disables_admin_api():
    app = create_app(Settings(admin_token=""), providers={})
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    r = await http.post("/admin/keys", json={"name": "x"}, headers={"authorization": "Bearer "})
    assert r.status_code == 401
    r = await http.post("/admin/keys", json={"name": "x"})
    assert r.status_code == 401


async def test_key_name_validated(env):
    http, _ = env
    r = await http.post("/admin/keys", json={"name": ""}, headers=ADMIN)
    assert r.status_code == 400


async def test_health_needs_no_key(env):
    http, _ = env
    assert (await http.get("/health")).status_code == 200
