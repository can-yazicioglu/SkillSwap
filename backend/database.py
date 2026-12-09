import os
import threading
from datetime import datetime, timezone

import httpx
from dotenv import load_dotenv
from postgrest.exceptions import APIError
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

load_dotenv()

# The API routes run in a thread pool and share this client. httpx's HTTP/2
# connections are not safe to share between threads, so the client uses
# HTTP/1.1, where each connection carries one request at a time. A request
# gives up when connecting takes 5 seconds or the answer stalls for 10.
supabase = create_client(
    os.getenv("SUPABASE_URL"),
    os.getenv("SUPABASE_SECRET_KEY"),
    options=SyncClientOptions(
        httpx_client=httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True)
    ),
)

# PostgreSQL error codes that PostgREST passes on in its error responses
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"

# Saving a profile takes several requests, and the API routes run in a thread
# pool. Two saves of one profile at once, as after a double click on Save, could
# mix up their skill lists, so a save waits for an earlier save of the same
# profile in this process. Profiles share these locks by the hash of their id,
# which at most makes a save wait for another profile's save.
PROFILE_SAVE_LOCKS = [threading.Lock() for _ in range(64)]


class NotFoundError(LookupError):
    """A profile that a request refers to does not exist."""


class NoProfileError(NotFoundError):
    """The signed-in user has no profile row, so there is nothing to save to."""


class AlreadySwipedError(Exception):
    """The user has already swiped on this person."""


def find_profile(column: str, value: str):
    """Returns the profile row whose column equals value, or raises NotFoundError."""
    result = supabase.table("profiles").select("*").eq(column, value).maybe_single().execute()
    if result is None or not result.data:
        raise NotFoundError(value)
    return result.data


def get_profile(user_id: str):
    profile = find_profile("id", user_id)
    skills = supabase.table("user_skills").select("*, skills(name)").eq("user_id", user_id).execute()
    # A link without a skill, which the schema allows, has no name to show
    linked = [s for s in skills.data if s["skills"] is not None]

    teach_skills = [s["skills"]["name"] for s in linked if s["type"] == "teach"]
    learn_skills = [s["skills"]["name"] for s in linked if s["type"] == "learn"]

    return {
        "username": profile["username"],
        "bio": profile["bio"],
        "teach_skills": teach_skills,
        "learn_skills": learn_skills
    }


def save_profile(user_id: str, bio: str, teach_skills: list, learn_skills: list):
    with PROFILE_SAVE_LOCKS[hash(user_id) % len(PROFILE_SAVE_LOCKS)]:
        updated = supabase.table("profiles").update({
            "bio": bio
        }).eq("id", user_id).execute()
        # The update returns the rows it changed, so no rows means no profile
        if not updated.data:
            raise NoProfileError(user_id)

        supabase.table("user_skills").delete().eq("user_id", user_id).execute()

        for skill_type, skill_names in (("teach", teach_skills), ("learn", learn_skills)):
            for skill_name in skill_names:
                supabase.table("user_skills").insert({
                    "user_id": user_id,
                    "skill_id": find_or_add_skill(skill_name),
                    "type": skill_type
                }).execute()


def find_or_add_skill(name: str) -> int:
    """Returns the id of the skill with this name, and adds the skill if nobody has it yet."""
    found = supabase.table("skills").select("id").eq("name", name).execute()
    if found.data:
        return found.data[0]["id"]
    try:
        return supabase.table("skills").insert({"name": name}).execute().data[0]["id"]
    except APIError as error:
        if error.code != UNIQUE_VIOLATION:
            raise
    # Someone else added it after the lookup
    return supabase.table("skills").select("id").eq("name", name).execute().data[0]["id"]


# Supabase answers a request with at most its max rows setting, 1,000 by default.
# The ranking and the chat read rows in pages of this size and stop at a shorter
# page, so that setting must not be lower than this.
PAGE_SIZE = 1000


def people_linked_to(skill_ids: list, kind: str, excluded_ids: list) -> dict:
    """Maps each person who teaches or learns (kind) any of these skills to the ones they do.

    People in excluded_ids are left out, and so are links without a user, since
    a null is never "not in" a list.
    """
    people = {}
    if not skill_ids:
        return people
    last_id = 0
    while True:
        # Pages go by link id, so links saved in the meantime cannot shift them
        rows = supabase.table("user_skills").select("id,user_id,skill_id").eq("type", kind)\
            .in_("skill_id", skill_ids).not_.in_("user_id", excluded_ids).gt("id", last_id)\
            .order("id").limit(PAGE_SIZE).execute().data
        for row in rows:
            # A set, since older versions of the API could link a skill to a user twice
            people.setdefault(row["user_id"], set()).add(row["skill_id"])
        if len(rows) < PAGE_SIZE:
            return people
        last_id = rows[-1]["id"]


def best_skill_fit(skill_rows: list, excluded_ids: list):
    """Returns the id of the person whose skills fit best with these skill rows, or None.

    skill_rows are the user_skills rows that link one user to a skill. A two-way
    swap, someone who teaches a skill the user wants to learn and wants to learn
    a skill the user teaches, comes first. Then more fitting skills rank higher,
    counting both directions. For an equal count, whoever can teach the user more
    comes first, then the smaller id. People in excluded_ids and people with no
    fitting skill are left out.
    """
    wanted = sorted({row["skill_id"] for row in skill_rows if row["type"] == "learn"})
    offered = sorted({row["skill_id"] for row in skill_rows if row["type"] == "teach"})
    can_teach = people_linked_to(wanted, "teach", excluded_ids)
    wants_to_learn = people_linked_to(offered, "learn", excluded_ids)

    def fit(person: str):
        teach_count = len(can_teach.get(person, ()))
        learn_count = len(wants_to_learn.get(person, ()))
        return (teach_count > 0 and learn_count > 0, teach_count + learn_count, teach_count)

    # max() keeps the first of equal fits, which is the smallest id
    return max(sorted(can_teach.keys() | wants_to_learn.keys()), key=fit, default=None)


def skills_in_common(theirs: list, mine: set) -> list:
    """Returns the skill names in theirs that are also in mine, once each, in their order."""
    return list(dict.fromkeys(name for name in theirs if name in mine))


def get_next_swipe(user_id: str):
    swiped = supabase.table("swipes").select("swiped_id").eq("swiper_id", user_id).execute()
    # Earlier versions of the API saved a swipe without a user when the id was
    # missing. A null in this list would make the queries below fail.
    swiped_ids = [s["swiped_id"] for s in swiped.data if s["swiped_id"] is not None]
    swiped_ids.append(user_id)

    my_links = supabase.table("user_skills").select("skill_id,type,skills(name)").eq("user_id", user_id)\
        .execute().data
    # A link without a skill, which the schema allows, or to a blank name, which
    # older versions saved, never fits
    my_skills = [row for row in my_links if row["skills"] is not None and row["skills"]["name"].strip()]
    # People whose skills fit come first. After them, everyone else in the
    # order the database returns them.
    new_id = best_skill_fit(my_skills, swiped_ids)
    if new_id is None:
        new_id_data = supabase.table("profiles").select("id").not_.in_("id", swiped_ids).limit(1).execute()
        if not new_id_data.data:
            return None
        new_id = new_id_data.data[0]["id"]

    match_data = supabase.table("swipes").select("*").eq("swiper_id", new_id).eq("swiped_id", user_id)\
        .eq("direction", "like").execute()
    is_match = len(match_data.data) > 0
    card = get_profile(new_id)
    my_names = {"teach": set(), "learn": set()}
    for row in my_skills:
        my_names[row["type"]].add(row["skills"]["name"])
    return {
        "id": new_id,
        "is_match": is_match,
        **card,
        "can_teach_you": skills_in_common(card["teach_skills"], my_names["learn"]),
        "wants_to_learn_from_you": skills_in_common(card["learn_skills"], my_names["teach"]),
    }


def record_swipe(swiper_id: str, swiped_id: str, direction: str):
    try:
        supabase.table("swipes").insert({
            "swiper_id": swiper_id,
            "swiped_id": swiped_id,
            "direction": direction
        }).execute()
    except APIError as error:
        if error.code == UNIQUE_VIOLATION:
            raise AlreadySwipedError(swiped_id) from error
        if error.code == FOREIGN_KEY_VIOLATION:
            # The message names the constraint, which tells whose profile is missing
            if "swipes_swiper_id_fkey" in (error.message or ""):
                raise NoProfileError(swiper_id) from error
            raise NotFoundError(swiped_id) from error
        raise


def are_matched(user_a: str, user_b: str) -> bool:
    """Return True only if the two users have an existing match."""
    result = supabase.table("matches").select("id").or_(
        f"and(user1_id.eq.{user_a},user2_id.eq.{user_b}),"
        f"and(user1_id.eq.{user_b},user2_id.eq.{user_a})"
    ).execute()
    return len(result.data) > 0


def get_matches(user_id: str):
    match_data = supabase.table("matches").select("*").or_(f"user1_id.eq.{user_id},user2_id.eq.{user_id}").execute().data
    if not match_data:
        return None

    match_ids = []
    for row in match_data:
        if row["user1_id"] == user_id:
            match_ids.append(row["user2_id"])
        else:
            match_ids.append(row["user1_id"])

    profiles = supabase.table("profiles").select("*").in_("id", match_ids).execute()
    usernames = [s["username"] for s in profiles.data]
    return {"usernames": usernames}


def sent_order(message: dict) -> tuple:
    """Sort key that puts messages in the order ORDER BY sent_at, id gives in PostgreSQL.

    Times are compared as moments, to the microsecond, so it does not matter
    which UTC offset the database writes them with. -infinity comes first and
    messages without a time come last. Times that Python cannot read come after
    the others, as infinity does in PostgreSQL. Dates outside the years 1 to
    9999 are among them, so those can come in another order than PostgreSQL's.
    """
    sent_at = message["sent_at"]
    if sent_at is None:
        return (3, None, message["id"])
    if sent_at == "-infinity":
        return (0, None, message["id"])
    try:
        moment = datetime.fromisoformat(sent_at)
    except (TypeError, ValueError):
        return (2, None, message["id"])
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (1, moment, message["id"])


def get_messages(user_id: str, other_username: str, after: int = 0):
    """Returns the conversation between the user and the other user, or None if they have not matched.

    Messages come in the order they were sent, and "you" is 1 on those the user
    sent and 0 on the others. With after, only messages whose id is greater are
    returned, so a page that shows the conversation can ask for new ones.
    """
    other_id = find_profile("username", other_username)["id"]

    if not are_matched(user_id, other_id):
        return None

    conversation = (f"and(sender_id.eq.{user_id},receiver_id.eq.{other_id}),"
                    f"and(sender_id.eq.{other_id},receiver_id.eq.{user_id})")
    messages = []
    last_id = after
    while True:
        # Pages go by message id, so messages sent in the meantime cannot shift them
        rows = supabase.table("messages").select("*").or_(conversation).gt("id", last_id)\
            .order("id").limit(PAGE_SIZE).execute().data
        messages.extend(rows)
        if len(rows) < PAGE_SIZE:
            break
        last_id = rows[-1]["id"]

    messages.sort(key=sent_order)
    for message in messages:
        message["you"] = 1 if message["sender_id"] == user_id else 0
    return messages


def save_message(sender_id: str, receiver_username: str, content: str):
    """Saves a message and returns it as get_messages does, or None if the two have not matched."""
    receiver_id = find_profile("username", receiver_username)["id"]

    if not are_matched(sender_id, receiver_id):
        return None

    saved = supabase.table("messages").insert({
        "sender_id": sender_id,
        "receiver_id": receiver_id,
        "content": content
    }).execute()
    return {**saved.data[0], "you": 1}
