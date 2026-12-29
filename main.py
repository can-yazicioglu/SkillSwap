import json
import math
import os
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from dotenv import load_dotenv

from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import AfterValidator, BaseModel, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from supabase import AuthRetryableError

from backend.database import supabase, get_profile, save_profile, get_next_swipe, record_swipe, get_matches, get_messages, save_message
from backend.database import report_user, suggest_skills, unmatch
from backend.database import AlreadyReportedError, AlreadySwipedError, NoProfileError, NotFoundError
from backend.database import OwnProfileError

load_dotenv()

# Paths are resolved from this file, so the app works from any working directory
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "frontend" / "static"
TEMPLATES_DIR = BASE_DIR / "frontend" / "templates"

# FastAPI reads a request body in full before any check, the sign-in
# included, so a client could have the server hold a body of any size in
# memory. A body larger than this is refused with 413 as soon as its
# Content-Length or the part read so far shows it, and none of the rest is
# kept. The largest profile that the limits below allow needs about half of
# it, even written in the longest form that JSON has.
MAX_BODY_SIZE = 256 * 1024

# Every answer from the app gets these headers, which limit what other sites
# can do with it.
SECURITY_HEADERS = {
    # A browser runs a script or applies a stylesheet only when it was sent as one
    "x-content-type-options": "nosniff",
    # Other sites cannot show the pages in a frame, where a page of theirs could
    # hide buttons such as Like, Unmatch or Report under its own content and
    # trick someone into clicking them. Recent browsers keep the storage of a
    # page framed by another site apart, so such a frame starts signed out, but
    # older browsers do not, and neither does a frame in a page of the same
    # site, such as another subdomain. X-Frame-Options does the same as
    # frame-ancestors in browsers that only know the older header. A <base>
    # element cannot change where the pages load their scripts from, forms can
    # only be sent to the app, and plugins cannot run. The policy does not limit
    # scripts, styles or connections. One that does would have to allow
    # supabase-js from esm.sh, the Supabase project and the inline style
    # attributes in the pages.
    "x-frame-options": "DENY",
    "content-security-policy": "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
    # Other sites get only the app's origin, never paths and queries such as
    # /chat?username=..., also from older browsers whose default sent them.
    # Current browsers do this by default. Supabase Auth needs the origin to
    # send people back to the app from the sign-up email, since the sign-up
    # page names no address for that.
    "referrer-policy": "strict-origin-when-cross-origin",
}


class AddResponseHeaders:
    """Adds the caching and security headers to every answer.

    A browser may keep pages and files, but asks before each use whether they
    changed, and StaticFiles answers that question for an unchanged file with
    304 Not Modified. Without this, a browser could keep using a page, script or
    stylesheet for a while after an update without asking, and run a new page
    with an old script. API answers hold profiles and messages, so neither
    they nor /config are stored at all. A header that a route set itself is
    kept.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # The routes see the path without a prefix that the server adds in
        # front of it, such as uvicorn's --root-path
        path = scope["path"]
        root_path = scope.get("root_path", "")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        stored = path not in ("/api", "/config") and not path.startswith("/api/")
        added = {"cache-control": "no-cache" if stored else "no-store", **SECURITY_HEADERS}

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                # ASGI lets an answer leave out its headers
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                for name, value in added.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class SkillSwapApp(FastAPI):
    """FastAPI with the headers added around all of its middleware.

    FastAPI answers a body whose declared size is over its limit, and a server
    error, from middleware outside any that add_middleware adds, so the headers
    would be missing from those answers.
    """

    def build_middleware_stack(self):
        return AddResponseHeaders(super().build_middleware_stack())


app = SkillSwapApp(max_body_size=MAX_BODY_SIZE)
security = HTTPBearer()


class RefuseDeclaredLargeBodies:
    """Answers 413 before any route runs when a request declares a body over MAX_BODY_SIZE.

    FastAPI's own limit refuses such a body when a route reads it. A route
    that reads no body, such as an unmatch, would otherwise run first and
    only then have its answer replaced by the 413.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            declared = dict(scope["headers"]).get(b"content-length", b"")
            if declared.isdigit() and int(declared) > MAX_BODY_SIZE:
                await PlainTextResponse("Content Too Large", status_code=413)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(RefuseDeclaredLargeBodies)


def storable_text(text: str) -> str:
    """Refuses NUL characters and unpaired surrogates, which PostgreSQL cannot store as text.

    Either would otherwise end in a server error.
    """
    if "\x00" in text:
        raise PydanticCustomError("nul_character", "Text cannot contain NUL characters")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise PydanticCustomError("invalid_unicode", "Text must be valid Unicode") from None
    return text


Text = Annotated[str, AfterValidator(storable_text)]

# Skill names are short labels. A much longer one would also break the unique
# index on skills.name, since PostgreSQL cannot index an entry over 2,704 bytes.
MAX_SKILL_LENGTH = 100

# A swipe card shows the bio in full, and the chat shows each message in full,
# so both have a limit.
MAX_BIO_LENGTH = 1000
MAX_MESSAGE_LENGTH = 2000

# A swipe card shows both skill lists in full, so each has a limit. Repeated and
# blank names do not count, since they are dropped.
MAX_SKILLS = 50

# What a report can say about the user it is about, in the reason column of the
# reports table. Its details are optional and have a limit, like a bio.
REPORT_REASONS = Literal["spam", "harassment", "inappropriate", "fake_profile", "other"]
MAX_REPORT_DETAILS_LENGTH = 1000

# Message ids are PostgreSQL bigints. A larger number would make the query fail.
MAX_MESSAGE_ID = 2**63 - 1


class ProfileUpdate(BaseModel):
    bio: Text | None = ""
    teach_skills: list[Text] = []
    learn_skills: list[Text] = []

    @field_validator("bio")
    @classmethod
    def bio_not_too_long(cls, bio: str | None) -> str | None:
        if bio is not None and len(bio) > MAX_BIO_LENGTH:
            raise PydanticCustomError("bio_too_long", f"A bio can have at most {MAX_BIO_LENGTH:,} characters")
        return bio

    @field_validator("teach_skills", "learn_skills")
    @classmethod
    def clean_skills(cls, skills: list[str], info: ValidationInfo) -> list[str]:
        """Drops extra spaces from the skill names and drops blank and repeated ones, keeping their order.

        Names that differ only in capitals are one skill, as in the swipe
        queue, and the first of them stays.
        """
        # A dict keeps the order and finds a repeated name at once, however
        # long the list that was sent
        cleaned = {}
        for skill in skills:
            name = " ".join(skill.split())
            if len(name) > MAX_SKILL_LENGTH:
                raise PydanticCustomError(
                    "skill_too_long", f"A skill name can have at most {MAX_SKILL_LENGTH} characters")
            if name and name.lower() not in cleaned:
                if len(cleaned) == MAX_SKILLS:
                    kind = "teach" if info.field_name == "teach_skills" else "learn"
                    raise PydanticCustomError(
                        "too_many_skills", f"You can list at most {MAX_SKILLS} skills to {kind}")
                cleaned[name.lower()] = name
        return list(cleaned.values())


class SwipeRequest(BaseModel):
    swiped_id: UUID
    direction: Literal["like", "pass"]


class MessageRequest(BaseModel):
    receiver_username: Text
    content: Text

    @field_validator("content")
    @classmethod
    def check_content(cls, content: str) -> str:
        """Refuses a message without text and one over MAX_MESSAGE_LENGTH characters."""
        if not content.strip():
            raise PydanticCustomError("blank_message", "A message needs some text")
        if len(content) > MAX_MESSAGE_LENGTH:
            raise PydanticCustomError(
                "message_too_long", f"A message can have at most {MAX_MESSAGE_LENGTH:,} characters")
        return content


class ReportRequest(BaseModel):
    username: Text
    reason: REPORT_REASONS
    details: Text = ""

    @field_validator("details")
    @classmethod
    def details_not_too_long(cls, details: str) -> str:
        if len(details) > MAX_REPORT_DETAILS_LENGTH:
            raise PydanticCustomError("details_too_long",
                                      f"Report details can have at most {MAX_REPORT_DETAILS_LENGTH:,} characters")
        return details


def supabase_auth_failed(error: Exception) -> bool:
    """Whether Supabase Auth could not check a token because it was out of reach, failing or busy.

    supabase-py raises AuthRetryableError when no answer came or a gateway
    failed. For other answers its error is caused by the HTTP error, also when
    the answer was not JSON, so the status is read from that.
    """
    if isinstance(error, AuthRetryableError):
        return True
    response = getattr(error.__cause__, "response", None)
    status = getattr(response, "status_code", None)
    return isinstance(status, int) and (status >= 500 or status == 429)


# The Supabase client blocks while it waits for an answer. So the API routes and
# this check are plain functions, which FastAPI runs in a thread pool. As async
# functions they would run on the event loop, and every other request, page and
# file would wait while one of them waits for Supabase.
def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    token = credentials.credentials
    try:
        user = supabase.auth.get_user(token)
        return user
    except Exception as error:
        # When Supabase Auth cannot be reached, fails or is busy, the token may well
        # be good, so the client is told to try again rather than to log in again
        if supabase_auth_failed(error):
            raise HTTPException(status_code=503, detail="Sign-in could not be checked. Try again in a moment.")
        raise HTTPException(status_code=401, detail="Not authenticated")


@app.get("/config")
async def get_config():
    return {
        "supabase_url": os.getenv("SUPABASE_URL"),
        "supabase_key": os.getenv("SUPABASE_PUBLISHABLE_KEY")
    }


@app.get("/api/profile")
def api_get_profile(user = Depends(get_current_user)):
    try:
        profile = get_profile(user.user.id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    return { **profile, "email": user.user.email }


@app.post("/api/profile")
def api_save_profile(data: ProfileUpdate, user = Depends(get_current_user)):
    try:
        save_profile(
            user_id=user.user.id,
            bio=data.bio,
            teach_skills=data.teach_skills,
            learn_skills=data.learn_skills
        )
    except NoProfileError:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    return { "success": True }


@app.get("/api/skills")
def api_suggest_skills(search: Annotated[Text, Query(max_length=MAX_SKILL_LENGTH)], kind: Literal["teach", "learn"],
                       user = Depends(get_current_user)):
    """Suggests skills for the text that someone is typing into the field of their teach or learn list."""
    return suggest_skills(user.user.id, search, kind)


@app.get("/api/swipe")
def api_get_next_swipe(user = Depends(get_current_user)):
    return get_next_swipe(user.user.id)


@app.post("/api/swipe")
def api_record_swipe(data: SwipeRequest, user = Depends(get_current_user)):
    swiped_id = str(data.swiped_id)
    if swiped_id == user.user.id:
        raise HTTPException(status_code=400, detail="You cannot swipe on yourself")
    try:
        record_swipe(
            swiper_id=user.user.id,
            swiped_id=swiped_id,
            direction=data.direction,
        )
    except NoProfileError:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    except NotFoundError:
        raise HTTPException(status_code=404, detail="User not found") from None
    except AlreadySwipedError:
        raise HTTPException(status_code=409, detail="You have already swiped on this user") from None
    return { "success": True }


@app.get("/api/matches")
def api_get_matches(user = Depends(get_current_user)):
    return get_matches(user.user.id)


@app.delete("/api/matches")
def api_unmatch(username: Text, user = Depends(get_current_user)):
    """Ends the match with the user of this username, for both of them, which closes their conversation."""
    try:
        ended = unmatch(user.user.id, username)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="User not found") from None
    if not ended:
        raise HTTPException(status_code=404, detail="You are not matched with this user")
    return { "success": True }


@app.post("/api/reports")
def api_report_user(data: ReportRequest, user = Depends(get_current_user)):
    """Saves a report about another user for the people who run the app.

    The swipe queue then never shows that user to the reporter again, a match
    between them ends, and they cannot match again. The reported user is not
    told about the report.
    """
    try:
        report_user(user.user.id, data.username, data.reason, data.details)
    except OwnProfileError:
        raise HTTPException(status_code=400, detail="You cannot report yourself") from None
    except NoProfileError:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    except NotFoundError:
        raise HTTPException(status_code=404, detail="User not found") from None
    except AlreadyReportedError:
        raise HTTPException(status_code=409, detail="You have already reported this user") from None
    return { "success": True }


@app.get("/api/chat")
def api_get_messages(username: Text, after: Annotated[int, Query(ge=0, le=MAX_MESSAGE_ID)] = 0,
                     user = Depends(get_current_user)):
    try:
        messages = get_messages(user.user.id, username, after)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="User not found") from None
    if messages is None:
        raise HTTPException(status_code=403, detail="You can only read conversations with users you have matched with")
    return messages


@app.post("/api/chat")
def api_save_messages(data: MessageRequest, user = Depends(get_current_user)):
    try:
        message = save_message(
            sender_id=user.user.id,
            receiver_username=data.receiver_username,
            content=data.content
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="User not found") from None
    if message is None:
        raise HTTPException(status_code=403, detail="You can only message users you have matched with")
    return { "success": True, "message": message }


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(StarletteHTTPException)
async def show_404_page(request: Request, exc: StarletteHTTPException):
    """Serves the 404 page for unknown pages. API and static file errors stay JSON."""
    path = request.url.path
    if exc.status_code == 404 and path != "/api" and not path.startswith(("/api/", "/static/")):
        return FileResponse(TEMPLATES_DIR / "404.html", status_code=404)
    return await http_exception_handler(request, exc)


def name_non_finite_numbers(value):
    """Replaces NaN and infinite numbers, which JSON cannot hold, with their names."""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {key: name_non_finite_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [name_non_finite_numbers(item) for item in value]
    return value


class EscapedJSONResponse(JSONResponse):
    """JSON that can echo any value a client sent.

    Every non-ASCII character is escaped, and NaN and infinite numbers are sent as their names.
    """

    def render(self, content) -> bytes:
        return json.dumps(name_non_finite_numbers(content), ensure_ascii=True, allow_nan=False,
                          separators=(",", ":")).encode("ascii")


@app.exception_handler(RequestValidationError)
async def explain_invalid_request(request: Request, exc: RequestValidationError):
    """Answers like FastAPI's own handler, in a form that can echo any invalid input.

    Text with an unpaired surrogate cannot be encoded as UTF-8, and NaN or
    Infinity is not valid JSON, so the default response would fail with a
    server error.
    """
    return EscapedJSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


@app.get("/")
def index():
    return FileResponse(TEMPLATES_DIR / "index.html")

@app.get("/chat")
def chat():
    return FileResponse(TEMPLATES_DIR / "chat.html")

@app.get("/login")
def login():
    return FileResponse(TEMPLATES_DIR / "login.html")

@app.get("/matches")
def matches():
    return FileResponse(TEMPLATES_DIR / "matches.html")

@app.get("/profile-setup")
def profile_setup():
    return FileResponse(TEMPLATES_DIR / "profile-setup.html")

@app.get("/profile")
def profile():
    return FileResponse(TEMPLATES_DIR / "profile.html")

@app.get("/signup")
def signup():
    return FileResponse(TEMPLATES_DIR / "signup.html")

@app.get("/swipe")
def swipe():
    return FileResponse(TEMPLATES_DIR / "swipe.html")
