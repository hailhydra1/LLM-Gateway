import pytest

import app.main
from app.auth.store import InMemoryKeyStore


@pytest.fixture(autouse=True)
def _default_key_store(monkeypatch):
    """Apps built without an explicit key_store get an in-memory one that accepts 'test-key',
    so tests never need a database. Auth behaviour itself is covered in test_auth.py."""
    monkeypatch.setattr(
        app.main, "build_key_store", lambda settings: InMemoryKeyStore(("test-key",))
    )
