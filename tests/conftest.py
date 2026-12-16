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

import socket  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from anyio.from_thread import start_blocking_portal  # noqa: E402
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
def server(fake):
    """Runs the app in a background thread on a free port, and gives its address."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    app_server = uvicorn.Server(uvicorn.Config(main.app, log_level="warning"))
    thread = threading.Thread(target=app_server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not app_server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    app_server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def run_async():
    """Runs scenario(client) with an async client for the app, so it can have several requests open at once.

    It runs on an event loop in another thread, since the browser tests keep
    Playwright's event loop running in this one.
    """
    def run(scenario):
        async def with_client():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await scenario(client)

        with start_blocking_portal() as portal:
            return portal.call(with_client)

    return run


@pytest.fixture
def alice(fake):
    return fake.add_user("alice@example.com", "alice")


@pytest.fixture
def bob(fake):
    return fake.add_user("bob@example.com", "bob")


@pytest.fixture
def carol(fake):
    return fake.add_user("carol@example.com", "carol")
