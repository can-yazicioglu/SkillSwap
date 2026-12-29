"""An in-memory stand-in for the Supabase services that SkillSwap calls.

FakeSupabase is an httpx transport. The tests hand it to a real supabase-py
client, so every call still goes through the same client, query builder and
response parsing as in production. Only the server side is replaced.

It answers the auth "get user" request and the PostgREST requests that
backend/database.py makes: filters (eq, neq, comparisons, in, is.null, not
and the or/and logic trees), select lists with many-to-one embedding and with
inner joins of the rows that refer to a row, order, limit, offset, the max rows
setting, single-row responses, inserts of one or many rows, which can skip rows
that are there already, updates, deletes and calls of functions.
The tables, defaults, generated columns, constraints, functions and the
triggers on swipes, reports and messages mirror schema.sql, and the errors use
the codes and HTTP statuses that PostgREST returns.
Like Supabase's gateway, it fails a request whose URL and headers hold more
than 16 KB with a 520 error.
The app's API routes run in a thread pool, so requests can arrive at the same
time. A lock lets one request or test helper call at a time use the tables.
A test can set before_answer to a function that gets each request first,
outside the lock, to hold it or to change the tables before the answer.
tests/test_schema.py runs the real schema.sql on PostgreSQL. Filters, query
parameters, select items and Prefer options that it does not implement raise
UnsupportedRequest, so a test fails loudly when the app starts using them.
"""
from __future__ import annotations

import functools
import json
import re
import threading
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl

import httpx

OBJECT_MEDIA_TYPE = "application/vnd.pgrst.object+json"
# The columns of a bulk insert, and the unique key by which it skips rows that
# are there already
INSERT_PARAMETERS = {"columns", "on_conflict"}
RESERVED_PARAMETERS = {"select", "order", "limit", "offset", *INSERT_PARAMETERS}
SKIP_DUPLICATES = "resolution=ignore-duplicates"
SUPPORTED_PREFERENCES = {"return=representation", "return=minimal", SKIP_DUPLICATES}
# Aliases and casts, JSON paths, join hints and spreads in a select list
UNSUPPORTED_SELECT_MARKERS = (":", "->", "!", "...")
# The one join hint that is supported, as in "user_skills!inner(id)" for skills.
# It adds the rows that refer to a row, and leaves out a row without any.
INNER_JOIN = re.compile(r"(\w+)!inner\(([\w,]+)\)")
COMPARISONS = {
    "eq": lambda left, right: left == right,
    "neq": lambda left, right: left != right,
    "gt": lambda left, right: left > right,
    "gte": lambda left, right: left >= right,
    "lt": lambda left, right: left < right,
    "lte": lambda left, right: left <= right,
}


def with_single_spaces(text: str) -> str:
    # In Python \s has a few characters that it does not have in PostgreSQL with
    # the locales of the C library, the no-break spaces among them
    return re.sub(r"[^\S\x1c-\x1f\x85\u00a0\u2007\u202f]+", " ", text).strip(" ")


def match_name(name: str | None) -> str | None:
    """The name in small letters with single spaces, like the match_name column of skills."""
    return None if name is None else with_single_spaces(name).lower()


@dataclass(frozen=True)
class Table:
    """One table of schema.sql. Every table's primary key is "id"."""

    columns: dict[str, str]
    not_null: tuple[str, ...] = ()
    unique: tuple[tuple[str, ...], ...] = (("id",),)
    references: dict[str, str] = field(default_factory=dict)
    checks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    defaults: dict[str, object] = field(default_factory=dict)
    # Pairs of columns that cannot hold the same value, like check (a <> b)
    different: tuple[tuple[str, str], ...] = ()
    # Columns that the database makes from the others in the row
    generated: dict[str, Callable[[dict], object]] = field(default_factory=dict)


# Column types are "uuid", "identity" (bigint generated always as identity),
# "bigint", "text" and "timestamptz" (default now()).
SCHEMA = {
    "profiles": Table(
        columns={"id": "uuid", "username": "text", "bio": "text"},
        not_null=("id", "username"),
        unique=(("id",), ("username",)),
        defaults={"bio": ""},
    ),
    "skills": Table(
        columns={"id": "identity", "name": "text", "match_name": "text"},
        not_null=("name",),
        unique=(("id",), ("name",)),
        generated={"match_name": lambda row: match_name(row["name"])},
    ),
    "user_skills": Table(
        columns={"id": "identity", "user_id": "uuid", "skill_id": "bigint", "type": "text"},
        not_null=("type",),
        references={"user_id": "profiles", "skill_id": "skills"},
        checks={"type": ("teach", "learn")},
    ),
    "swipes": Table(
        columns={"id": "identity", "swiper_id": "uuid", "swiped_id": "uuid", "direction": "text",
                 "created_at": "timestamptz"},
        not_null=("direction",),
        unique=(("id",), ("swiper_id", "swiped_id")),
        references={"swiper_id": "profiles", "swiped_id": "profiles"},
        checks={"direction": ("like", "pass")},
    ),
    "matches": Table(
        columns={"id": "identity", "user1_id": "uuid", "user2_id": "uuid", "created_at": "timestamptz",
                 "last_message_id": "bigint"},
        unique=(("id",), ("user1_id", "user2_id")),
        references={"user1_id": "profiles", "user2_id": "profiles"},
    ),
    "messages": Table(
        columns={"id": "identity", "sender_id": "uuid", "receiver_id": "uuid", "content": "text",
                 "sent_at": "timestamptz"},
        not_null=("content",),
        references={"sender_id": "profiles", "receiver_id": "profiles"},
    ),
    "reports": Table(
        columns={"id": "identity", "reporter_id": "uuid", "reported_id": "uuid", "reason": "text",
                 "details": "text", "created_at": "timestamptz"},
        not_null=("reported_id", "reason", "details"),
        unique=(("id",), ("reporter_id", "reported_id")),
        references={"reporter_id": "profiles", "reported_id": "profiles"},
        checks={"reason": ("spam", "harassment", "inappropriate", "fake_profile", "other")},
        defaults={"details": ""},
        different=(("reporter_id", "reported_id"),),
    ),
}


# The functions of schema.sql that the app calls, with their parameters
FUNCTIONS = {"suggest_skills": {"typed", "viewer", "kind", "most"}}


class UnsupportedRequest(Exception):
    """The app sent a request that this fake does not implement."""


class PostgrestError(Exception):
    """An error response in the shape PostgREST uses."""

    def __init__(self, status: int, code: str, message: str, details: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details

    def response(self) -> httpx.Response:
        body = {"code": self.code, "details": self.details, "hint": None, "message": self.message}
        return httpx.Response(self.status, json=body)


@dataclass(frozen=True)
class User:
    """A signed-up user: the auth account, its profile and an access token."""

    id: str
    email: str
    username: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


def locked(method):
    """Makes a FakeSupabase method hold the lock while it runs."""

    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return run


class FakeSupabase(httpx.BaseTransport):
    """Serves the Supabase auth and REST APIs from memory."""

    def __init__(self, api_key: str):
        self.api_key = api_key
        # Like PostgREST's db-max-rows, which Supabase sets to 1,000: no read
        # returns more rows than this. None means no limit, PostgREST's default.
        self.max_rows: int | None = None
        # Supabase's gateway answers a request with more than 16 KB in its URL
        # and headers with a 520 error, before PostgREST sees it. Long "in"
        # filters are the usual cause. None means no limit.
        self.max_request_head: int | None = 16 * 1024
        self.tables: dict[str, list[dict]] = {name: [] for name in SCHEMA}
        self.users_by_token: dict[str, dict] = {}
        self._next_identity = {name: 1 for name in SCHEMA}
        self._clock = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self._lock = threading.RLock()
        self.before_answer = None

    # ----- test helpers -------------------------------------------------

    @locked
    def add_user(self, email: str, username: str | None = None, with_profile: bool = True) -> User:
        """Signs a user up, as Supabase Auth plus the handle_new_user trigger would.

        with_profile=False leaves out the profile row, like an account that was
        created before the trigger existed and was never backfilled.
        """
        user_id = str(uuid.uuid4())
        metadata = {"username": username} if username is not None else {}
        profile_name = username if username is not None else email.split("@")[0]
        if with_profile:
            self._insert("profiles", {"id": user_id, "username": profile_name})
        token = f"token-{user_id}"
        self.users_by_token[token] = {
            "id": user_id,
            "aud": "authenticated",
            "role": "authenticated",
            "email": email,
            "app_metadata": {"provider": "email"},
            "user_metadata": metadata,
            "created_at": self._now(),
        }
        return User(id=user_id, email=email, username=profile_name, token=token)

    @locked
    def insert(self, table: str, row: dict) -> dict:
        """Inserts a row directly, with the same checks and triggers as the REST API."""
        return self._insert(table, row)

    @locked
    def update(self, table: str, changes: dict, **equal_to) -> None:
        """Changes the matching rows directly, with the same checks as the REST API."""
        rows = [row for row in self.tables[table] if all(row[name] == value for name, value in equal_to.items())]
        try:
            self._update_rows(table, rows, changes)
        except PostgrestError as error:
            raise AssertionError(f"{error.code}: {error.message}") from error

    @locked
    def pass_time(self, seconds: float) -> None:
        """Moves the database's clock on, as if that many seconds passed before the next write."""
        self._clock += timedelta(seconds=seconds)

    @locked
    def rows(self, table: str, **equal_to) -> list[dict]:
        """Returns copies of the rows whose columns equal the given values."""
        return [dict(row) for row in self.tables[table]
                if all(row[name] == value for name, value in equal_to.items())]

    # ----- HTTP ---------------------------------------------------------

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.before_answer is not None:
            self.before_answer(request)
        if self.max_request_head is not None and request_head_size(request) > self.max_request_head:
            return httpx.Response(520, text="error code: 520")
        return self._answer(request)

    @locked
    def _answer(self, request: httpx.Request) -> httpx.Response:
        try:
            if request.url.path == "/auth/v1/user" and request.method == "GET":
                return self._get_user(request)
            if request.url.path.startswith("/rest/v1/rpc/") and request.method == "POST":
                self._check_service_key(request)
                return self._call(request.url.path[len("/rest/v1/rpc/"):], json.loads(request.content))
            if request.url.path.startswith("/rest/v1/"):
                self._check_service_key(request)
                return self._rest(request, request.url.path[len("/rest/v1/"):])
        except PostgrestError as error:
            return error.response()
        raise UnsupportedRequest(f"{request.method} {request.url.path}")

    def _get_user(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        user = self.users_by_token.get(token)
        if user is None:
            return httpx.Response(403, json={"code": 403, "error_code": "bad_jwt", "msg": "invalid JWT"})
        return httpx.Response(200, json=user)

    def _check_service_key(self, request: httpx.Request) -> None:
        # The backend must use the secret key. Row level security blocks every
        # table for the publishable key, so any other key would see nothing.
        if (request.headers.get("apikey") != self.api_key
                or request.headers.get("authorization") != f"Bearer {self.api_key}"):
            raise PostgrestError(401, "42501", "permission denied: the request did not use the secret key")

    def _rest(self, request: httpx.Request, table_name: str) -> httpx.Response:
        if table_name not in SCHEMA:
            raise PostgrestError(404, "PGRST205", f"Could not find the table 'public.{table_name}' in the schema cache")
        preferences = {option.strip() for option in request.headers.get("prefer", "").split(",") if option.strip()}
        if preferences - SUPPORTED_PREFERENCES:
            raise UnsupportedRequest(f"Prefer: {', '.join(sorted(preferences - SUPPORTED_PREFERENCES))}")
        parameters = parse_qsl(request.url.query.decode(), keep_blank_values=True)
        options = {name: value for name, value in parameters if name in RESERVED_PARAMETERS}
        joined = [relation for relation, _ in INNER_JOIN.findall(options.get("select", ""))]
        if joined and request.method != "GET":
            raise UnsupportedRequest(f"{request.method} with an inner join")
        # How many of the rows that refer to a row are added
        limits = {name: int(value) for name, value in parameters if name in [f"{other}.limit" for other in joined]}
        for name, _ in parameters:
            # A dotted name is a negated logic tree (not.and, not.or), which would
            # need three-valued logic, or another option for an embedded table
            if ("." in name and name not in limits) or (name in INSERT_PARAMETERS and request.method != "POST"):
                raise UnsupportedRequest(f"query parameter {name}")
        predicates = [self._parse_filter(table_name, name, value)
                      for name, value in parameters if name not in RESERVED_PARAMETERS | limits.keys()]

        def selected(row: dict) -> bool:
            return all(predicate(row) for predicate in predicates)

        if request.method == "GET":
            rows = [row for row in self.tables[table_name] if selected(row)]
            for relation in joined:
                column = self._referring_column(table_name, relation)
                referred_to = {row[column] for row in self.tables[relation]}
                rows = [row for row in rows if row["id"] in referred_to]
            rows = self._order(table_name, rows, options.get("order"))
            offset = int(options.get("offset", 0))
            if "limit" in options:
                rows = rows[offset:offset + int(options["limit"])]
            else:
                rows = rows[offset:]
            if self.max_rows is not None:
                rows = rows[:self.max_rows]
            return self._respond(request, 200, self._project(table_name, rows, options.get("select", "*"), limits))

        if request.method == "POST":
            if predicates:
                raise UnsupportedRequest("only plain inserts are supported")
            if (SKIP_DUPLICATES in preferences) != ("on_conflict" in options):
                raise UnsupportedRequest("on_conflict and skipping duplicates are only supported together")
            body = json.loads(request.content)
            if isinstance(body, list) and "columns" not in options:
                raise UnsupportedRequest("a bulk insert without its columns")
            new_rows = body if isinstance(body, list) else [body]
            if "columns" in options:
                # Only these columns are read from the rows. One that a row does
                # not have is null there, even if the column has a default.
                columns = [_unquote(name) for name in _split_top_level(options["columns"])]
                new_rows = [{column: row.get(column) for column in columns} for row in new_rows]
            if "on_conflict" in options:
                new_rows = self._without_taken(table_name, new_rows, tuple(options["on_conflict"].split(",")))
            inserted = self._insert_all(table_name, new_rows)
            return self._respond(request, 201, self._project(table_name, inserted, options.get("select", "*")))

        if request.method == "PATCH":
            rows = [row for row in self.tables[table_name] if selected(row)]
            self._update_rows(table_name, rows, json.loads(request.content))
            return self._respond(request, 200, self._project(table_name, rows, options.get("select", "*")))

        if request.method == "DELETE":
            referenced = {target for other in SCHEMA.values() for target in other.references.values()}
            if table_name in referenced:
                raise UnsupportedRequest(f"deleting from {table_name} would need the on delete cascade rules")
            deleted = [row for row in self.tables[table_name] if selected(row)]
            self.tables[table_name] = [row for row in self.tables[table_name] if not selected(row)]
            self._after_delete(table_name, deleted)
            return self._respond(request, 200, self._project(table_name, deleted, options.get("select", "*")))

        raise UnsupportedRequest(f"{request.method} {request.url.path}")

    def _respond(self, request: httpx.Request, status: int, rows: list[dict]) -> httpx.Response:
        if request.headers.get("accept") == OBJECT_MEDIA_TYPE:
            if len(rows) != 1:
                raise PostgrestError(406, "PGRST116", "JSON object requested, multiple (or no) rows returned",
                                     f"The result contains {len(rows)} rows")
            return httpx.Response(200, json=rows[0])
        prefer = request.headers.get("prefer", "")
        if request.method != "GET" and "return=representation" not in prefer:
            return httpx.Response(204 if request.method != "POST" else 201)
        return httpx.Response(status, json=rows)

    # ----- functions ----------------------------------------------------

    def _call(self, function: str, arguments: dict) -> httpx.Response:
        if FUNCTIONS.get(function) != set(arguments):
            raise PostgrestError(404, "PGRST202", f"Could not find the function public.{function}"
                                 f"({', '.join(sorted(arguments))}) in the schema cache")
        return httpx.Response(200, json=getattr(self, f"_{function}")(**arguments))

    def _suggest_skills(self, typed: str, viewer: str, kind: str, most: int) -> list[dict]:
        # Mirrors suggest_skills() in schema.sql. The schema tests expect the
        # same from that function as test_suggestions.py does from this one.
        text = match_name(typed)
        links_by_name = {}
        for link in self.tables["user_skills"]:
            skill = self._linked_row("skills", link["skill_id"])
            if not text or skill is None or link["user_id"] in (None, viewer) or len(skill["name"].strip(" ")) > 100:
                continue
            name = skill["match_name"]
            if f" {text}" in f" {name}" or (len(text) > 2 and text in name):
                links_by_name.setdefault(name, []).append(link)
        found = []
        for name, links in links_by_name.items():
            lists = Counter(link["skill_id"] for link in links)
            spelling = min(lists, key=lambda skill_id: (-lists[skill_id], skill_id))
            teachers = len({link["user_id"] for link in links if link["type"] == "teach"})
            learners = len({link["user_id"] for link in links if link["type"] == "learn"})
            place = (name != text, not name.startswith(text), f" {text}" not in name,
                     -(learners if kind == "teach" else teachers), -(teachers + learners), name)
            found.append((place, {"name": with_single_spaces(self._linked_row("skills", spelling)["name"]),
                                  "teachers": teachers, "learners": learners}))
        return [suggestion for _, suggestion in sorted(found, key=lambda item: item[0])[:most]]

    # ----- reading ------------------------------------------------------

    def _linked_row(self, relation: str, row_id) -> dict | None:
        return next((row for row in self.tables[relation] if row["id"] == row_id), None)

    def _parse_filter(self, table_name: str, name: str, expression: str):
        if name in ("or", "and"):
            return self._logic_tree(table_name, name, expression)
        return self._column_filter(table_name, name, expression)

    def _logic_tree(self, table_name: str, operator: str, expression: str):
        # Without negation a NULL comparison can count as false, since only a
        # true result selects a row. A negated tree would need three-valued logic.
        if not (expression.startswith("(") and expression.endswith(")")):
            raise PostgrestError(400, "PGRST100", f"failed to parse logic tree ({expression})")
        parts = [self._logic_item(table_name, item) for item in _split_top_level(expression[1:-1])]
        combine = all if operator == "and" else any

        def predicate(row: dict) -> bool:
            return combine(part(row) for part in parts)

        return predicate

    def _logic_item(self, table_name: str, item: str):
        if item.startswith(("not.and(", "not.or(")):
            raise UnsupportedRequest(f"negated logic tree {item}")
        for operator in ("and", "or"):
            if item.startswith(operator + "("):
                return self._logic_tree(table_name, operator, item[len(operator):])
        column, _, expression = item.partition(".")
        return self._column_filter(table_name, column, expression, quoted_values=True)

    def _column_filter(self, table_name: str, column: str, expression: str, quoted_values: bool = False):
        self._require_column(table_name, column)
        if "\x00" in expression:
            raise UnsupportedRequest("a NUL character in a filter value")
        column_type = SCHEMA[table_name].columns[column]
        negate = expression.startswith("not.")
        operator, _, operand = expression.removeprefix("not.").partition(".")
        if operator == "in":
            if not (operand.startswith("(") and operand.endswith(")")):
                raise PostgrestError(400, "PGRST100", f"failed to parse filter (in.{operand})")
            values = {_to_type(column_type, _unquote(value)) for value in _split_top_level(operand[1:-1])}

            def test(value):
                return value in values
        elif operator == "is":
            if operand != "null":
                raise UnsupportedRequest(f"is.{operand}")

            def test(value):
                return value is None
        elif operator in COMPARISONS:
            wanted = _to_type(column_type, _unquote(operand) if quoted_values else operand)
            compare = COMPARISONS[operator]

            def test(value):
                return compare(value, wanted)
        else:
            raise UnsupportedRequest(f"filter operator {operator}")

        def predicate(row: dict) -> bool:
            value = row[column]
            # SQL comparisons with NULL are never true, negated or not.
            if value is None and operator != "is":
                return False
            return test(value) != negate

        return predicate

    def _order(self, table_name: str, rows: list[dict], order: str | None) -> list[dict]:
        if not order:
            return rows
        for term in reversed(order.split(",")):
            column, *modifiers = term.split(".")
            self._require_column(table_name, column)
            descending = "desc" in modifiers
            nulls_first = "nullsfirst" in modifiers or (descending and "nullslast" not in modifiers)
            present = sorted((row for row in rows if row[column] is not None),
                             key=lambda row: row[column], reverse=descending)
            missing = [row for row in rows if row[column] is None]
            rows = missing + present if nulls_first else present + missing
        return rows

    def _referring_column(self, table_name: str, relation: str) -> str:
        """The column of the relation that refers to the table."""
        references = SCHEMA[relation].references if relation in SCHEMA else {}
        for column, target in references.items():
            if target == table_name:
                return column
        raise UnsupportedRequest(f"an inner join of {table_name} with {relation}")

    def _project(self, table_name: str, rows: list[dict], select: str, limits: dict | None = None) -> list[dict]:
        result = [{} for _ in rows]
        for item in _split_top_level(select):
            item = item.strip()
            if join := INNER_JOIN.fullmatch(item):
                relation, columns = join.groups()
                column = self._referring_column(table_name, relation)
                limit = (limits or {}).get(f"{relation}.limit")
                for output, row in zip(result, rows):
                    referring = [other for other in self.tables[relation] if other[column] == row["id"]]
                    output[relation] = self._project(relation, referring[:limit], columns)
            elif any(marker in item for marker in UNSUPPORTED_SELECT_MARKERS):
                raise UnsupportedRequest(f"select item {item}")
            elif item == "*":
                for output, row in zip(result, rows):
                    output.update(row)
            elif "(" in item and item.endswith(")"):
                relation, _, columns = item[:-1].partition("(")
                link = next((column for column, target in SCHEMA[table_name].references.items()
                             if target == relation), None)
                if link is None and relation in SCHEMA and table_name in SCHEMA[relation].references.values():
                    raise UnsupportedRequest(f"one-to-many embedding of {relation} in {table_name}")
                if link is None:
                    raise PostgrestError(400, "PGRST200", f"Could not find a relationship between "
                                         f"'{table_name}' and '{relation}' in the schema cache")
                for output, row in zip(result, rows):
                    target = self._linked_row(relation, row[link])
                    output[relation] = None if target is None else self._project(relation, [target], columns)[0]
            else:
                self._require_column(table_name, item)
                for output, row in zip(result, rows):
                    output[item] = row[item]
        return json.loads(json.dumps(result))

    def _require_column(self, table_name: str, column: str) -> None:
        if column not in SCHEMA[table_name].columns:
            raise PostgrestError(400, "42703", f"column {table_name}.{column} does not exist")

    # ----- writing ------------------------------------------------------

    def _without_taken(self, table_name: str, new_rows: list[dict], key: tuple[str, ...]) -> list[dict]:
        """The new rows without those whose values in the unique key a row before them has already."""
        table = SCHEMA[table_name]
        for column in key:
            self._require_column(table_name, column)
        # The key can name its columns in any order
        if set(key) not in [set(unique) for unique in table.unique]:
            raise PostgrestError(400, "42P10", "there is no unique or exclusion constraint matching the "
                                 "ON CONFLICT specification")
        taken = {tuple(row[column] for column in key) for row in self.tables[table_name]}
        kept = []
        for new_row in new_rows:
            row = {**dict.fromkeys(table.columns), **table.defaults,
                   **self._coerce(table_name, new_row, inserting=True)}
            # PostgreSQL checks the values of a row before it looks for the key,
            # so a row that would be skipped can fail the insert too
            self._check_values(table_name, row)
            values = tuple(row[column] for column in key)
            # A null is equal to nothing, not even to another null
            if None in values or values not in taken:
                taken.add(values)
                kept.append(new_row)
        return kept

    def _insert_all(self, table_name: str, new_rows: list[dict]) -> list[dict]:
        # Check every row before storing any, so a failed insert changes nothing.
        prepared = []
        for new_row in new_rows:
            row = self._with_defaults(table_name, self._coerce(table_name, new_row, inserting=True))
            self._check_row(table_name, row, pending=prepared)
            prepared.append(row)
        for row in prepared:
            self._before_insert(table_name, row)
            self.tables[table_name].append(row)
        for row in prepared:
            self._after_insert(table_name, row)
        return prepared

    def _insert(self, table_name: str, row: dict) -> dict:
        try:
            return dict(self._insert_all(table_name, [row])[0])
        except PostgrestError as error:
            raise AssertionError(f"{error.code}: {error.message}") from error

    def _update_rows(self, table_name: str, rows: list[dict], changes: dict) -> None:
        # Check every changed row before changing any, so a failed update changes nothing.
        values = self._coerce(table_name, changes, inserting=False)
        candidates = [self._with_generated(table_name, {**row, **values}) for row in rows]
        for row, candidate in zip(rows, candidates):
            self._check_row(table_name, candidate, ignore=row)
        for row, candidate in zip(rows, candidates):
            row.update(candidate)

    def _coerce(self, table_name: str, values: dict, inserting: bool) -> dict:
        table = SCHEMA[table_name]
        coerced = {}
        for column, value in values.items():
            if column not in table.columns:
                raise PostgrestError(400, "PGRST204",
                                     f"Could not find the '{column}' column of '{table_name}' in the schema cache")
            column_type = table.columns[column]
            if column_type == "identity" or column in table.generated:
                message = (f'cannot insert a non-DEFAULT value into column "{column}"' if inserting
                           else f'column "{column}" can only be updated to DEFAULT')
                raise PostgrestError(400, "428C9", message)
            coerced[column] = None if value is None else _to_type(column_type, value)
        return coerced

    def _with_defaults(self, table_name: str, row: dict) -> dict:
        table = SCHEMA[table_name]
        complete = {}
        for column, column_type in table.columns.items():
            if column in row:
                complete[column] = row[column]
            elif column_type == "identity":
                complete[column] = self._next_identity[table_name]
                self._next_identity[table_name] += 1
            elif column_type == "timestamptz":
                complete[column] = self._now()
            else:
                complete[column] = table.defaults.get(column)
        return self._with_generated(table_name, complete)

    def _with_generated(self, table_name: str, row: dict) -> dict:
        generated = SCHEMA[table_name].generated
        return {**row, **{column: make(row) for column, make in generated.items()}}

    def _check_values(self, table_name: str, row: dict) -> None:
        """The constraints that need only the row itself"""
        table = SCHEMA[table_name]
        for column in table.not_null:
            if row[column] is None:
                raise PostgrestError(400, "23502", f'null value in column "{column}" of relation "{table_name}" '
                                     "violates not-null constraint")
        for column, allowed in table.checks.items():
            if row[column] is not None and row[column] not in allowed:
                raise PostgrestError(400, "23514", f'new row for relation "{table_name}" violates check '
                                     f'constraint "{table_name}_{column}_check"')
        for first, second in table.different:
            # PostgreSQL names a check on several columns after the table alone
            if row[first] is not None and row[first] == row[second]:
                raise PostgrestError(400, "23514", f'new row for relation "{table_name}" violates check '
                                     f'constraint "{table_name}_check"')

    def _check_row(self, table_name: str, row: dict, ignore: dict | None = None,
                   pending: list[dict] | None = None) -> None:
        self._check_values(table_name, row)
        table = SCHEMA[table_name]
        for column, target in table.references.items():
            if row[column] is not None and not any(other["id"] == row[column] for other in self.tables[target]):
                raise PostgrestError(409, "23503", f'insert or update on table "{table_name}" violates foreign key '
                                     f'constraint "{table_name}_{column}_fkey"')
        others = [other for other in self.tables[table_name] + (pending or []) if other is not ignore]
        for key in table.unique:
            values = tuple(row[column] for column in key)
            if None in values:
                continue
            if any(tuple(other[column] for column in key) == values for other in others):
                name = f"{table_name}_pkey" if key == ("id",) else f"{table_name}_{'_'.join(key)}_key"
                raise PostgrestError(409, "23505", f'duplicate key value violates unique constraint "{name}"')

    def _before_insert(self, table_name: str, row: dict) -> None:
        # Mirrors handle_new_match() in schema.sql: a match starts with the
        # newest message the two have, which they do when it is made again.
        if table_name == "matches" and "last_message_id" in SCHEMA["matches"].columns:
            row["last_message_id"] = self._newest_message_id(row["user1_id"], row["user2_id"])

    def _after_insert(self, table_name: str, row: dict) -> None:
        if table_name == "reports":
            self._after_report(row)
            return
        if table_name == "messages":
            self._after_message(row)
            return
        # Mirrors handle_new_swipe() in schema.sql: a like that is returned
        # creates one match, stored with the smaller user id first.
        if table_name != "swipes" or row["direction"] != "like":
            return
        if row["swiper_id"] is None or row["swiped_id"] is None:
            return
        returned = any(swipe["swiper_id"] == row["swiped_id"] and swipe["swiped_id"] == row["swiper_id"]
                       and swipe["direction"] == "like" for swipe in self.tables["swipes"])
        if not returned:
            return
        user1_id, user2_id = sorted((row["swiper_id"], row["swiped_id"]))
        if not self.rows("matches", user1_id=user1_id, user2_id=user2_id):
            self._insert_all("matches", [{"user1_id": user1_id, "user2_id": user2_id}])

    def _after_report(self, row: dict) -> None:
        # Mirrors handle_new_report() in schema.sql: the reporter's swipe on the
        # reported user becomes a pass, and a match between them ends.
        reporter, reported = row["reporter_id"], row["reported_id"]
        if reporter is None:
            return
        swipe = [swipe for swipe in self.tables["swipes"]
                 if swipe["swiper_id"] == reporter and swipe["swiped_id"] == reported]
        if swipe:
            self._update_rows("swipes", swipe, {"direction": "pass"})
        else:
            self._insert_all("swipes", [{"swiper_id": reporter, "swiped_id": reported, "direction": "pass"}])
        self.tables["matches"] = [match for match in self.tables["matches"]
                                  if {match["user1_id"], match["user2_id"]} != {reporter, reported}]

    def _matches_of_message(self, message: dict) -> list[dict]:
        """The matches between a message's sender and receiver, stored either way round."""
        sender, receiver = message["sender_id"], message["receiver_id"]
        if sender is None or receiver is None:
            return []
        return [match for match in self.tables["matches"]
                if (match["user1_id"], match["user2_id"]) in ((sender, receiver), (receiver, sender))]

    def _newest_message_id(self, first: str | None, second: str | None) -> int | None:
        """The id of the newest message between two users, sent either way, or None without one."""
        if first is None or second is None:
            return None
        return max((message["id"] for message in self.tables["messages"]
                    if (message["sender_id"], message["receiver_id"]) in ((first, second), (second, first))),
                   default=None)

    def _after_message(self, row: dict) -> None:
        # Mirrors handle_new_message() in schema.sql: each match of the two
        # keeps the greatest message id. A database set up with an older
        # schema.sql has neither the column nor the trigger.
        if "last_message_id" not in SCHEMA["matches"].columns:
            return
        for match in self._matches_of_message(row):
            if match["last_message_id"] is None or match["last_message_id"] < row["id"]:
                match["last_message_id"] = row["id"]

    def _after_delete(self, table_name: str, deleted: list[dict]) -> None:
        # Mirrors handle_deleted_message() in schema.sql: a match whose newest
        # message was deleted gets the newest one left.
        if table_name != "messages" or "last_message_id" not in SCHEMA["matches"].columns:
            return
        for row in deleted:
            for match in self._matches_of_message(row):
                if match["last_message_id"] == row["id"]:
                    match["last_message_id"] = self._newest_message_id(row["sender_id"], row["receiver_id"])

    def _now(self) -> str:
        self._clock += timedelta(seconds=1)
        return self._clock.isoformat()


def request_head_size(request: httpx.Request) -> int:
    """Bytes in the request's URL path and query and in its header names and values."""
    return len(request.url.raw_path) + sum(len(name) + len(value) for name, value in request.headers.raw)


def _to_type(column_type: str, value):
    if column_type == "uuid":
        try:
            return str(uuid.UUID(str(value)))
        except ValueError:
            raise PostgrestError(400, "22P02", f'invalid input syntax for type uuid: "{value}"') from None
    if column_type in ("identity", "bigint"):
        # PostgreSQL reads a JSON number such as 1.5 or 2.0 as bigint text, which it refuses
        if isinstance(value, (bool, float)):
            raise PostgrestError(400, "22P02", f'invalid input syntax for type bigint: "{value}"')
        try:
            return int(value)
        except (TypeError, ValueError):
            raise PostgrestError(400, "22P02", f'invalid input syntax for type bigint: "{value}"') from None
    # PostgreSQL stores the JSON text of a non-string value in a text column.
    text = value if isinstance(value, str) else json.dumps(value)
    if "\x00" in text:
        raise PostgrestError(400, "22P05", "unsupported Unicode escape sequence",
                             "\\u0000 cannot be converted to text.")
    return text


def _split_top_level(text: str) -> list[str]:
    """Splits on commas that are outside parentheses and double quotes."""
    parts, current, depth, quoted, escaped = [], [], 0, False, False
    for character in text:
        if escaped:
            escaped = False
        elif quoted and character == "\\":
            escaped = True
        elif character == '"':
            quoted = not quoted
        elif not quoted and character == "(":
            depth += 1
        elif not quoted and character == ")":
            depth -= 1
        elif not quoted and depth == 0 and character == ",":
            parts.append("".join(current))
            current = []
            continue
        current.append(character)
    parts.append("".join(current))
    return parts


def _unquote(value: str) -> str:
    """Removes the double quotes around a value and the backslashes that escape its characters."""
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    return value
