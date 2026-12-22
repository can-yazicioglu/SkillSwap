"""Authentication, configuration, pages, error responses, request body limits, response headers and requests served at the same time."""
import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from test_messages import match

ROOT = Path(__file__).resolve().parent.parent
API_ROUTES = [("get", "/api/profile"), ("post", "/api/profile"), ("get", "/api/swipe"), ("post", "/api/swipe"),
              ("get", "/api/matches"), ("delete", "/api/matches?username=bob"), ("get", "/api/chat?username=bob"),
              ("post", "/api/chat"), ("post", "/api/reports")]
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


def test_api_requests_wait_for_supabase_at_the_same_time(fake, run_async, alice):
    # Each Supabase request is held until four of them wait together. That only
    # happens when the API routes run in the thread pool. On the event loop the
    # first request would wait alone and give up after five seconds.
    together = threading.Barrier(4, timeout=5)
    fake.before_answer = lambda request: together.wait()

    async def four_profile_requests(client):
        return await asyncio.gather(*(client.get("/api/profile", headers=alice.headers) for _ in range(4)))

    responses = run_async(four_profile_requests)
    assert [response.status_code for response in responses] == [200] * 4
    assert {response.json()["username"] for response in responses} == {"alice"}


@pytest.mark.parametrize("method, path", API_ROUTES)
def test_pages_load_while_an_api_request_waits_for_the_database(api, fake, run_async, alice, bob, carol,
                                                                method, path):
    match(api, alice, bob)
    bodies = {"/api/profile": {"bio": "Hello"}, "/api/swipe": {"swiped_id": carol.id, "direction": "like"},
              "/api/chat": {"receiver_username": "bob", "content": "Hello"},
              "/api/reports": {"username": "bob", "reason": "spam"}}
    body = bodies[path] if method == "post" else None
    waiting = threading.Event()
    go_on = threading.Event()

    def hold_the_first_database_request(request):
        if request.url.path.startswith("/rest/v1/") and not waiting.is_set():
            waiting.set()
            go_on.wait(5)

    fake.before_answer = hold_the_first_database_request
    finished = []

    async def send(client, name, method, path, **options):
        response = await client.request(method, path, **options)
        finished.append(name)
        return response

    async def page_during_api_request(client):
        api_request = asyncio.create_task(send(client, "api", method, path, json=body, headers=alice.headers))
        assert await asyncio.to_thread(waiting.wait, 5)
        page = await send(client, "page", "get", "/login")
        go_on.set()
        return page, await api_request

    page, response = run_async(page_during_api_request)
    assert finished == ["page", "api"]
    assert page.status_code == 200
    assert response.status_code == 200


def padded(body, size):
    """The body as JSON of exactly size bytes, filled out with a field that the API ignores."""
    start = json.dumps({**body, "padding": ""}).encode()
    return start[:-2] + b"x" * (size - len(start)) + start[-2:]


@pytest.mark.parametrize("path", ["/api/profile", "/api/swipe", "/api/chat", "/api/reports"])
def test_request_bodies_have_a_size_limit(api, fake, alice, bob, carol, path):
    match(api, alice, bob)
    body = {"/api/profile": {"bio": "Hello"}, "/api/swipe": {"swiped_id": carol.id, "direction": "like"},
            "/api/chat": {"receiver_username": "bob", "content": "Hello"},
            "/api/reports": {"username": "bob", "reason": "spam"}}[path]
    headers = {**alice.headers, "Content-Type": "application/json"}
    swipes = fake.rows("swipes")

    response = api.post(path, headers=headers, content=padded(body, main.MAX_BODY_SIZE + 1))
    assert response.status_code == 413
    assert fake.rows("profiles", id=alice.id)[0]["bio"] == ""
    assert fake.rows("swipes") == swipes
    assert fake.rows("messages") == []
    assert fake.rows("reports") == []

    response = api.post(path, headers=headers, content=padded(body, main.MAX_BODY_SIZE))
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/api/profile", "/api/swipe", "/api/chat", "/api/reports"])
def test_a_body_over_the_size_limit_is_refused_before_the_sign_in(api, path):
    response = api.post(path, headers={"Content-Type": "application/json"},
                        content=padded({}, main.MAX_BODY_SIZE + 1))
    assert response.status_code == 413


def test_a_route_that_reads_no_body_does_not_run_for_one_over_the_size_limit(api, fake, alice, bob):
    match(api, alice, bob)
    unmatch = {"params": {"username": "bob"}, "headers": alice.headers}
    response = api.request("DELETE", "/api/matches", content=b"x" * (main.MAX_BODY_SIZE + 1), **unmatch)
    assert response.status_code == 413
    assert len(fake.rows("matches")) == 1

    response = api.request("DELETE", "/api/matches", content=b"x" * main.MAX_BODY_SIZE, **unmatch)
    assert response.status_code == 200
    assert fake.rows("matches") == []


def status_line(server, request):
    """Sends the request as written and gives the first line of the answer.

    The connection stays open meanwhile, so a server that waits for the rest
    of a body gives no answer.
    """
    address = urlparse(server)
    answer = b""
    with socket.create_connection((address.hostname, address.port), timeout=5) as connection:
        connection.sendall(request)
        while b"\r\n" not in answer:
            try:
                data = connection.recv(4096)
            except TimeoutError:
                pytest.fail("no answer within 5 seconds")
            if not data:
                break
            answer += data
    return answer.split(b"\r\n")[0]


def test_a_body_declared_over_the_size_limit_is_refused_unread(server):
    # The client announces a body of 50 MB, sends none of it and has no token.
    # The server answers without waiting for the body.
    request = (b"POST /api/profile HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
               b"Content-Length: 50000000\r\n\r\n")
    assert status_line(server, request).startswith(b"HTTP/1.1 413 ")


def test_a_body_of_unknown_size_is_refused_once_it_passes_the_size_limit(server):
    # A body sent in chunks has no size up front. This one passes the limit by
    # one byte, and the client leaves it unfinished.
    size = main.MAX_BODY_SIZE + 1
    request = (b"POST /api/profile HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
               b"Transfer-Encoding: chunked\r\n\r\n" + b"%x\r\n" % size + b"x" * size)
    assert status_line(server, request).startswith(b"HTTP/1.1 413 ")


TWO_SUPABASE_REQUESTS = """
from backend import database

for request in (lambda: database.supabase.auth.get_user("some-token"),
                lambda: database.supabase.table("skills").insert({"name": "Go"}).execute()):
    try:
        request()
    except Exception as error:
        print(type(error).__name__, error)
"""


def test_the_supabase_client_uses_http_1_1(tmp_path, settings):
    # The API routes share the Supabase client between threads, and httpx's
    # HTTP/2 connections are not safe for that. This TLS server offers HTTP/2,
    # notes the protocol that each connection agrees on and hangs up.
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert],
                   capture_output=True, timeout=60, check=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    tls.set_alpn_protocols(["h2", "http/1.1"])
    protocols = []
    done = threading.Event()

    def note_protocols(listener):
        while not done.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection:
                connection.settimeout(10)
                try:
                    with tls.wrap_socket(connection, server_side=True) as secure:
                        protocols.append(secure.selected_alpn_protocol())
                except OSError as error:
                    protocols.append(repr(error))

    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(0.1)
        server = threading.Thread(target=note_protocols, args=(listener,))
        server.start()
        environment = {**os.environ, **settings, "PYTHONPATH": str(ROOT), "SSL_CERT_FILE": str(cert),
                       "SUPABASE_URL": f"https://127.0.0.1:{listener.getsockname()[1]}",
                       # Straight to this server, also where a proxy is set
                       "NO_PROXY": "*", "no_proxy": "*"}
        try:
            result = subprocess.run([sys.executable, "-c", TWO_SUPABASE_REQUESTS], cwd=tmp_path, env=environment,
                                    capture_output=True, text=True, timeout=60, check=False)
        finally:
            done.set()
            server.join()
    assert result.returncode == 0, result.stderr
    assert len(protocols) >= 2, result.stdout
    assert set(protocols) == {"http/1.1"}, protocols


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


SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "content-security-policy": "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
    "referrer-policy": "strict-origin-when-cross-origin",
}


def in_chunks(size):
    """A body of size bytes from a generator, sent without a Content-Length, so that the server does not know its size up front."""
    for start in range(0, size, 65536):
        yield b"x" * min(65536, size - start)


def json_headers(user):
    return {**user.headers, "Content-Type": "application/json"}


# Each kind of answer that the app gives, with its status and how to ask for it
PAGES_AND_FILES = {
    "page": (200, lambda api, user: api.get("/swipe")),
    "script": (200, lambda api, user: api.get("/static/app.js")),
    "stylesheet": (200, lambda api, user: api.get("/static/style.css")),
    "image": (200, lambda api, user: api.get("/static/logo.png")),
    "404-page": (404, lambda api, user: api.get("/no-such-page")),
    "404-page-for-a-path-that-starts-like-the-api": (404, lambda api, user: api.get("/apix")),
    "missing-file": (404, lambda api, user: api.get("/static/no-such-file.js")),
}
API_ANSWERS = {
    "config": (200, lambda api, user: api.get("/config")),
    "profile": (200, lambda api, user: api.get("/api/profile", headers=user.headers)),
    "no-token": (401, lambda api, user: api.get("/api/profile")),
    "unknown-route": (404, lambda api, user: api.get("/api/no-such-route")),
    "api-root": (404, lambda api, user: api.get("/api")),
    "invalid-request": (422, lambda api, user: api.post("/api/swipe", headers=user.headers, json={})),
    "body-declared-too-large": (413, lambda api, user: api.post(
        "/api/profile", headers=json_headers(user), content=padded({}, main.MAX_BODY_SIZE + 1))),
    "body-in-chunks-too-large": (413, lambda api, user: api.post(
        "/api/profile", headers=json_headers(user), content=in_chunks(main.MAX_BODY_SIZE + 1))),
}


@pytest.mark.parametrize("status_code, ask", PAGES_AND_FILES.values(), ids=PAGES_AND_FILES)
def test_pages_and_files_are_checked_for_a_newer_copy_before_each_use(api, alice, status_code, ask):
    # Otherwise a browser could keep using a copy for a while after an update
    # without asking, and run a new page with an old script
    response = ask(api, alice)
    assert response.status_code == status_code
    assert response.headers["cache-control"] == "no-cache"


def test_an_unchanged_file_is_not_sent_again(api):
    first = api.get("/static/app.js")
    again = api.get("/static/app.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["cache-control"] == "no-cache"
    assert {name: again.headers.get(name) for name in SECURITY_HEADERS} == SECURITY_HEADERS


@pytest.mark.parametrize("status_code, ask", API_ANSWERS.values(), ids=API_ANSWERS)
def test_api_answers_and_the_config_are_never_stored(api, alice, status_code, ask):
    response = ask(api, alice)
    assert response.status_code == status_code
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("status_code, ask", [*PAGES_AND_FILES.values(), *API_ANSWERS.values()],
                         ids=[*PAGES_AND_FILES, *API_ANSWERS])
def test_every_answer_limits_what_other_sites_can_do_with_it(api, alice, status_code, ask):
    response = ask(api, alice)
    assert response.status_code == status_code
    assert {name: response.headers.get(name) for name in SECURITY_HEADERS} == SECURITY_HEADERS


def test_a_server_error_gets_the_headers_too(alice, monkeypatch):
    # FastAPI answers a server error outside any middleware that the app adds
    # in the usual way, so this answer needs the headers added around all of it
    def fail(user_id):
        raise RuntimeError("an error that the app does not expect")

    monkeypatch.setattr(main, "get_profile", fail)
    response = TestClient(main.app, raise_server_exceptions=False).get("/api/profile", headers=alice.headers)
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert {name: response.headers.get(name) for name in SECURITY_HEADERS} == SECURITY_HEADERS


def test_a_header_that_a_route_sets_itself_is_kept():
    async def route(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"cache-control", b"max-age=60"), (b"x-frame-options", b"SAMEORIGIN")]})
        await send({"type": "http.response.body", "body": b"kept"})

    response = TestClient(main.AddResponseHeaders(route)).get("/static/app.js")
    assert response.headers["cache-control"] == "max-age=60"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_an_answer_that_leaves_out_its_headers_gets_them_too():
    async def route(scope, receive, send):
        # ASGI lets an answer leave out its headers
        await send({"type": "http.response.start", "status": 204})
        await send({"type": "http.response.body", "body": b""})

    response = TestClient(main.AddResponseHeaders(route)).get("/api/profile")
    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    assert {name: response.headers.get(name) for name in SECURITY_HEADERS} == SECURITY_HEADERS


def test_answers_under_a_path_prefix_are_told_apart_like_the_routes_do(alice):
    # A server can put a prefix in front of every path, as uvicorn does with
    # --root-path, and the routes match the path without it
    client = TestClient(main.app, root_path="/prefix")
    profile = client.get("/prefix/api/profile", headers=alice.headers)
    assert (profile.status_code, profile.headers["cache-control"]) == (200, "no-store")
    config = client.get("/prefix/config")
    assert (config.status_code, config.headers["cache-control"]) == (200, "no-store")
    page = client.get("/prefix/swipe")
    assert (page.status_code, page.headers["cache-control"]) == (200, "no-cache")


@pytest.mark.parametrize("path, body", [
    ("/api/swipe", '{"swiped_id": NaN, "direction": "like"}'),
    ("/api/profile", '{"bio": Infinity}'),
    ("/api/profile", '{"teach_skills": [-Infinity]}'),
    ("/api/chat", '{"receiver_username": "bob", "content": NaN}'),
    ("/api/reports", '{"username": "bob", "reason": "spam", "details": -Infinity}'),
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
