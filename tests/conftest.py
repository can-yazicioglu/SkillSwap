"""Shared fixtures. Every test talks to an in-memory Supabase, never a real project."""
import os

# These must be set before the app is imported. load_dotenv() never overrides
# a variable that is already set, so a developer's .env file cannot point the
# tests at a real Supabase project.
TEST_SETTINGS = {
    "SUPABASE_URL": "http://supabase.test",
    "SUPABASE_PUBLISHABLE_KEY": "test-publishable-key",
    "SUPABASE_SECRET_KEY": "test-secret-key",
}
os.environ.update(TEST_SETTINGS)

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from supabase import create_client  # noqa: E402
from supabase.lib.client_options import SyncClientOptions  # noqa: E402

import backend.database as database  # noqa: E402
import main  # noqa: E402
from fake_supabase import FakeSupabase  # noqa: E402


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    """Points the app's Supabase client at a fresh in-memory Supabase for each test."""
    server = FakeSupabase(api_key=TEST_SETTINGS["SUPABASE_SECRET_KEY"])
    http = httpx.Client(transport=server)
    client = create_client(TEST_SETTINGS["SUPABASE_URL"], TEST_SETTINGS["SUPABASE_SECRET_KEY"],
                           options=SyncClientOptions(httpx_client=http))
    monkeypatch.setattr(database, "supabase", client)
    monkeypatch.setattr(main, "supabase", client)
    yield server
    http.close()


@pytest.fixture
def settings():
    return dict(TEST_SETTINGS)


@pytest.fixture
def api():
    return TestClient(main.app)


@pytest.fixture
def alice(fake):
    return fake.add_user("alice@example.com", "alice")


@pytest.fixture
def bob(fake):
    return fake.add_user("bob@example.com", "bob")


@pytest.fixture
def carol(fake):
    return fake.add_user("carol@example.com", "carol")
