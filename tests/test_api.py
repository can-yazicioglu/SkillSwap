"""Authentication, configuration, pages and error responses."""
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
API_ROUTES = [("get", "/api/profile"), ("post", "/api/profile"), ("get", "/api/swipe"), ("post", "/api/swipe"),
              ("get", "/api/matches"), ("get", "/api/chat?username=bob"), ("post", "/api/chat")]
PAGES = {
    "/": "SkillSwap",
    "/login": "Login - SkillSwap",
    "/signup": "Sign Up - SkillSwap",
    "/profile-setup": "Profile Setup - SkillSwap",
    "/profile": "Profile - SkillSwap",
    "/swipe": "Swipe - SkillSwap",
    "/matches": "Your Matches - SkillSwap",
    "/chat": "Chat - SkillSwap",
}


@pytest.mark.parametrize("method, path", API_ROUTES)
def test_api_routes_need_a_bearer_token(api, method, path):
    response = api.request(method, path, json={})
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.parametrize("method, path", API_ROUTES)
def test_api_routes_refuse_a_token_supabase_does_not_accept(api, method, path):
    response = api.request(method, path, json={}, headers={"Authorization": "Bearer forged"})
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.parametrize("answer", [
    {"status_code": 503, "text": "Service Unavailable"},
    {"status_code": 500, "json": {"code": 500, "msg": "Internal server error"}},
    {"status_code": 500, "text": "Internal Server Error"},
    {"status_code": 429, "json": {"code": 429, "error_code": "over_request_rate_limit",
                                  "msg": "Request rate limit reached"}},
    None,
])
def test_api_routes_say_when_supabase_auth_cannot_check_the_token(api, fake, monkeypatch, alice, answer):
    # Supabase Auth is down, busy or cannot be reached, so a good token cannot
    # be checked. The client can try again, and need not log in again.
    def get_user(request):
        if answer is None:
            raise httpx.ConnectError("Connection refused", request=request)
        return httpx.Response(**answer)

    monkeypatch.setattr(fake, "_get_user", get_user)
    for method, path in API_ROUTES:
        response = api.request(method, path, json={}, headers=alice.headers)
        assert response.status_code == 503
        assert response.json() == {"detail": "Sign-in could not be checked. Try again in a moment."}


def test_config_shares_the_publishable_key_and_never_the_secret_key(api, settings):
    response = api.get("/config")
    assert response.json() == {"supabase_url": settings["SUPABASE_URL"],
                               "supabase_key": settings["SUPABASE_PUBLISHABLE_KEY"]}
    assert settings["SUPABASE_SECRET_KEY"] not in response.text


@pytest.mark.parametrize("path, title", PAGES.items())
def test_pages_are_served(api, path, title):
    response = api.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert f"<title>{title}</title>" in response.text


def test_static_files_are_served(api):
    response = api.get("/static/app.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_unknown_page_shows_the_404_page(api):
    response = api.get("/no-such-page")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>404 - SkillSwap</title>" in response.text


@pytest.mark.parametrize("path", ["/api", "/api/no-such-route", "/static/no-such-file.js"])
def test_unknown_api_routes_and_files_keep_a_json_404(api, path):
    response = api.get(path)
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("path, body", [
    ("/api/swipe", '{"swiped_id": NaN, "direction": "like"}'),
    ("/api/profile", '{"bio": Infinity}'),
    ("/api/profile", '{"teach_skills": [-Infinity]}'),
    ("/api/chat", '{"receiver_username": "bob", "content": NaN}'),
])
def test_numbers_that_json_cannot_hold_get_a_422(api, alice, path, body):
    # Python reads NaN and Infinity in a request body, but cannot send them back as JSON
    response = api.post(path, headers={**alice.headers, "Content-Type": "application/json"}, content=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["input"] in ("NaN", "Infinity", "-Infinity")


FROM_ANOTHER_FOLDER = """
from fastapi.testclient import TestClient
import main
client = TestClient(main.app)
for path in ("/", "/swipe", "/no-such-page", "/static/app.js"):
    response = client.get(path)
    print(path, response.status_code, "<title>" in response.text)
"""


def test_app_serves_its_pages_and_files_from_any_working_directory(tmp_path, settings):
    environment = {**os.environ, **settings, "PYTHONPATH": str(ROOT)}
    result = subprocess.run([sys.executable, "-c", FROM_ANOTHER_FOLDER], cwd=tmp_path,
                            env=environment, capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "/ 200 True", "/swipe 200 True", "/no-such-page 404 True", "/static/app.js 200 False"]
