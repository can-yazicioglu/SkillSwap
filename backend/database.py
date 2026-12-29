import os
import threading
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote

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
UNDEFINED_COLUMN = "42703"
# PostgREST's own code for a database function that it does not know
UNKNOWN_FUNCTION = "PGRST202"

# Saving a profile takes several requests, and the API routes run in a thread
# pool. Two saves of one profile at once could leave the bio of one with the
# skills of the other, so a save waits for an earlier save of the same profile
# in this process. Profiles share these locks by the hash of their id, which at
# most makes a save wait for another profile's save.
PROFILE_SAVE_LOCKS = [threading.Lock() for _ in range(64)]


class NotFoundError(LookupError):
    """A profile that a request refers to does not exist."""


class NoProfileError(NotFoundError):
    """The signed-in user has no profile row, so there is nothing to save to."""


class AlreadySwipedError(Exception):
    """The user has already swiped on this person."""


class AlreadyReportedError(Exception):
    """The user has already reported this person."""


class OwnProfileError(ValueError):
    """A request names the user's own profile where it needs someone else's."""


def find_profile(column: str, value: str):
    """Returns the profile row whose column equals value, or raises NotFoundError."""
    result = supabase.table("profiles").select("*").eq(column, value).maybe_single().execute()
    if result is None or not result.data:
        raise NotFoundError(value)
    return result.data


def skill_links(user_id: str) -> list:
    """Returns the rows that link the user to skills, each with its skill, in the order of their lists.

    save_profile saves the links in that order, so their ids give it. A link
    without a skill, which the schema allows, is left out. The skill comes with
    all of its columns, since match_name is missing in a database set up with an
    older schema.sql.
    """
    links = supabase.table("user_skills").select("skill_id,type,skills(*)").eq("user_id", user_id)\
        .order("id").execute().data
    return [link for link in links if link["skills"] is not None]


def match_name(skill: dict) -> str:
    """The name that the swipe queue compares, which is the same for every spelling of a skill.

    The database makes it from the name, without capitals and extra spaces. One
    set up with an older schema.sql has none until the upgrade in the README is
    run, and until then only skills with exactly the same name fit.
    """
    return skill.get("match_name", skill["name"])


def match_names(links: list, kind: str) -> set:
    """The names that the swipe queue compares of the skills of this kind (teach or learn) in links."""
    return {match_name(link["skills"]) for link in links if link["type"] == kind}


def profile_with_skills(user_id: str, links: list) -> dict:
    """Returns the user's profile with the names of the skills in links, or raises NotFoundError."""
    profile = find_profile("id", user_id)

    def skill_names(skill_type: str) -> list:
        # Each name once. Older versions of the API could link a skill to a user
        # twice, and a save that failed at its last step leaves the old links
        # next to the new ones.
        return list(dict.fromkeys(link["skills"]["name"] for link in links if link["type"] == skill_type))

    return {
        "username": profile["username"],
        "bio": profile["bio"],
        "teach_skills": skill_names("teach"),
        "learn_skills": skill_names("learn")
    }


def get_profile(user_id: str):
    return profile_with_skills(user_id, skill_links(user_id))


def save_profile(user_id: str, bio: str, teach_skills: list, learn_skills: list):
    """Saves the bio and both skill lists, or raises NoProfileError if the user has no profile.

    The new links to skills are saved in one request before the old ones are
    deleted in another, so a save that fails or is cut off never takes a skill
    away, and nobody sees a list with some of its skills missing. When neither
    list changed, both are left alone.
    """
    lists = [("teach", name) for name in teach_skills] + [("learn", name) for name in learn_skills]
    with PROFILE_SAVE_LOCKS[hash(user_id) % len(PROFILE_SAVE_LOCKS)]:
        updated = supabase.table("profiles").update({
            "bio": bio
        }).eq("id", user_id).execute()
        # The update returns the rows it changed, so no rows means no profile
        if not updated.data:
            raise NoProfileError(user_id)

        links = skill_links(user_id)
        if [(link["type"], link["skills"]["name"]) for link in links] == lists:
            return

        old_links = supabase.table("user_skills").delete().eq("user_id", user_id)
        if lists:
            ids = {link["skills"]["name"]: link["skill_id"] for link in links}
            ids.update(find_or_add_skills({name for _, name in lists} - ids.keys()))
            new_links = supabase.table("user_skills").insert([
                {"user_id": user_id, "skill_id": ids[name], "type": skill_type} for skill_type, name in lists
            ]).execute().data
            # Ids only grow, so the old links are the ones with a smaller id.
            # Another server process can save the same profile at this moment,
            # and its links, if they are newer, must stay.
            old_links = old_links.lt("id", min(link["id"] for link in new_links))
        old_links.execute()


# Supabase fails a request that has more than 16 KB in its URL and headers with
# a 520 error. The skill names that a request looks for go into its URL, so they
# are sent in batches that take at most this many bytes there. A character takes
# up to 12, so any ten names of 100 characters fit into one batch.
NAME_BYTES_PER_REQUEST = 12_500


def name_batches(names):
    """Splits skill names, sorted, into lists that each fit into the URL of one request.

    A name that is too long for any request is left out. Only older versions of
    the API saved such names.
    """
    batch, batch_bytes = [], 0
    for name in sorted(names):
        # A name can have quotes around it and backslashes before some of its
        # characters, and a comma goes before it
        in_filter = ',"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
        name_bytes = len(quote(in_filter, safe=""))
        if name_bytes > NAME_BYTES_PER_REQUEST:
            continue
        if batch and batch_bytes + name_bytes > NAME_BYTES_PER_REQUEST:
            yield batch
            batch, batch_bytes = [], 0
        batch.append(name)
        batch_bytes += name_bytes
    if batch:
        yield batch


def find_skills(names: set) -> dict:
    """Maps the names among these that a skill has to the id of that skill."""
    ids = {}
    for batch in name_batches(names):
        skills = supabase.table("skills").select("id,name").in_("name", batch).execute().data
        ids.update((skill["name"], skill["id"]) for skill in skills)
    return ids


def find_or_add_skills(names: set) -> dict:
    """Maps each of these names to the id of the skill that has it, and adds the skills that nobody has yet."""
    ids = find_skills(names)
    missing = names - ids.keys()
    if missing:
        # In the same order in every save. Two saves that add the same skills
        # in another order could each wait for the other, which PostgreSQL ends
        # with an error. A skill that someone else added after the lookup is
        # not added again and is not in the answer, so it is looked up.
        added = supabase.table("skills").upsert([{"name": name} for name in sorted(missing)],
                                                on_conflict="name", ignore_duplicates=True).execute().data
        ids.update((skill["name"], skill["id"]) for skill in added)
        ids.update(find_skills(missing - ids.keys()))
    return ids


# The profile setup page shows fewer, since it leaves out the skills that are in
# the list already
MAX_SUGGESTIONS = 20


def suggest_skills(user_id: str, typed: str, kind: str) -> list:
    """Returns the skills in other people's lists that fit what the user has typed, the best fit first.

    Each has its name and the number of people who teach it and who want to
    learn it. The kind is the list that the skill is for, teach or learn. The
    suggest_skills function in schema.sql finds them. A database set up with
    an older schema.sql does not have it until the upgrade in the README is
    run, and until then there are no suggestions.
    """
    try:
        return supabase.rpc("suggest_skills", {
            "typed": typed,
            "viewer": user_id,
            "kind": kind,
            "most": MAX_SUGGESTIONS
        }).execute().data
    except APIError as error:
        if error.code != UNKNOWN_FUNCTION:
            raise
        return []


# Supabase answers a request with at most its max rows setting, 1,000 by default.
# Lists that can grow past that are read in pages of this size, and a shorter
# page ends them, so that setting must not be lower than this.
PAGE_SIZE = 1000

# A list of ids in a filter goes into the URL too, at 39 bytes per user id, so
# lists that grow with use, such as everyone a user has swiped on, are never
# sent whole. 200 user ids take about 8 KB.
IDS_PER_REQUEST = 200


def rows_in_pages(query, after=None, size=None):
    """Yields every row that query() selects, in id order, reading size rows (PAGE_SIZE by default) at a time.

    query must build a new query each time it is called. Pages go by id, so rows
    saved in the meantime cannot shift them. With after, only rows with a
    greater id are read.
    """
    size = size or PAGE_SIZE
    while True:
        page = query() if after is None else query().gt("id", after)
        rows = page.order("id").limit(size).execute().data
        yield from rows
        if len(rows) < size:
            return
        after = rows[-1]["id"]


def every_spelling(links: list) -> dict:
    """Maps the ids of the skills in links and of all other spellings of them to the names that the queue compares.

    Spellings that are in nobody's list are left out. The skills table keeps
    every one that was ever saved, so there can be very many of those.
    """
    names = {link["skill_id"]: match_name(link["skills"]) for link in links}
    if any("match_name" in link["skills"] for link in links):
        for batch in name_batches(set(names.values())):
            # One entry is enough to see that a skill is in someone's list. No id
            # is null, but without nullsfirst PostgreSQL may read the whole skills
            # table by its primary key instead of using the index on match_name
            skills = rows_in_pages(lambda: supabase.table("skills").select("id,match_name,user_skills!inner(id)")
                                   .limit(1, foreign_table="user_skills").in_("match_name", batch)
                                   .order("id", nullsfirst=True))
            names.update((skill["id"], skill["match_name"]) for skill in skills)
    return names


def people_linked_to(skills: dict, kind: str, excluded_ids: set) -> dict:
    """Maps each person who teaches or learns (kind) any of these skills to the names of the ones they do.

    skills maps the ids of skills to their names, which are the same for every
    spelling of a skill. People in excluded_ids and links without a user are
    left out.
    """
    people = {}
    skill_ids = sorted(skills)
    for start in range(0, len(skill_ids), IDS_PER_REQUEST):
        batch = skill_ids[start:start + IDS_PER_REQUEST]
        links = rows_in_pages(lambda: supabase.table("user_skills").select("id,user_id,skill_id").eq("type", kind)
                              .in_("skill_id", batch))
        for row in links:
            # Left out here rather than in the query, whose URL cannot hold a long list
            if row["user_id"] is None or row["user_id"] in excluded_ids:
                continue
            # A set, since someone can list two spellings of a skill, and older
            # versions of the API could link a skill to a user twice
            people.setdefault(row["user_id"], set()).add(skills[row["skill_id"]])
    return people


def best_skill_fit(links: list, excluded_ids: set):
    """Returns the id of the person whose skills fit best with the skills in links, or None.

    links are the rows that link one user to skills. A two-way swap, someone who
    teaches a skill the user wants to learn and wants to learn a skill the user
    teaches, comes first. Then more fitting skills rank higher, counting both
    directions. For an equal count, whoever can teach the user more comes first,
    then the smaller id. People in excluded_ids and people with no fitting skill
    are left out.
    """
    skills = every_spelling(links)

    def people_who(kind: str, my_kind: str) -> dict:
        my_names = match_names(links, my_kind)
        return people_linked_to({skill_id: name for skill_id, name in skills.items() if name in my_names},
                                kind, excluded_ids)

    can_teach = people_who("teach", my_kind="learn")
    wants_to_learn = people_who("learn", my_kind="teach")

    def fit(person: str):
        teach_count = len(can_teach.get(person, ()))
        learn_count = len(wants_to_learn.get(person, ()))
        return (teach_count > 0 and learn_count > 0, teach_count + learn_count, teach_count)

    # max() keeps the first of equal fits, which is the smallest id
    return max(sorted(can_teach.keys() | wants_to_learn.keys()), key=fit, default=None)


def fitting_skills(links: list, kind: str, names: set) -> list:
    """Returns the skills of this kind in links that match any of the names, once each, as they are written there."""
    fitting = {}
    for link in links:
        name = match_name(link["skills"])
        if link["type"] == kind and name in names:
            fitting.setdefault(name, link["skills"]["name"])
    return list(fitting.values())


def swiped_ids(user_id: str) -> set:
    """Returns the ids of everyone the user has swiped on."""
    swipes = rows_in_pages(lambda: supabase.table("swipes").select("id,swiped_id").eq("swiper_id", user_id))
    # Earlier versions of the API saved a swipe without a user when the id was missing
    return {row["swiped_id"] for row in swipes if row["swiped_id"] is not None}


def first_profile_not_in(excluded_ids: set):
    """Returns the smallest profile id that is not in excluded_ids, or None if there is none."""
    # Any len(excluded_ids) + 1 profiles hold one that is not left out, so one
    # page of that size is enough when it is not larger than PAGE_SIZE
    size = min(PAGE_SIZE, len(excluded_ids) + 1)
    for row in rows_in_pages(lambda: supabase.table("profiles").select("id"), size=size):
        if row["id"] not in excluded_ids:
            return row["id"]
    return None


def get_next_swipe(user_id: str):
    # The user and everyone they have swiped on. They are left out of the rows
    # that the queries return, since a list of them would not fit in a URL.
    excluded_ids = swiped_ids(user_id) | {user_id}

    # A link to a blank name, which older versions saved, never fits
    my_skills = [link for link in skill_links(user_id) if link["skills"]["name"].strip()]
    # People whose skills fit come first. After them, everyone else in id order.
    new_id = best_skill_fit(my_skills, excluded_ids)
    if new_id is None:
        new_id = first_profile_not_in(excluded_ids)
    if new_id is None:
        return None

    match_data = supabase.table("swipes").select("*").eq("swiper_id", new_id).eq("swiped_id", user_id)\
        .eq("direction", "like").execute()
    is_match = len(match_data.data) > 0
    their_skills = skill_links(new_id)
    return {
        "id": new_id,
        "is_match": is_match,
        **profile_with_skills(new_id, their_skills),
        "can_teach_you": fitting_skills(their_skills, "teach", match_names(my_skills, "learn")),
        "wants_to_learn_from_you": fitting_skills(their_skills, "learn", match_names(my_skills, "teach")),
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


def match_between(user_a: str, user_b: str) -> str:
    """The filter for the matches between two users. The schema allows a pair stored either way round."""
    return (f"and(user1_id.eq.{user_a},user2_id.eq.{user_b}),"
            f"and(user1_id.eq.{user_b},user2_id.eq.{user_a})")


def are_matched(user_a: str, user_b: str) -> bool:
    """Return True only if the two users have an existing match."""
    result = supabase.table("matches").select("id").or_(match_between(user_a, user_b)).execute()
    return len(result.data) > 0


def unmatch(user_id: str, other_username: str) -> bool:
    """Ends the match between the user and the other user, for both of them, and returns whether there was one.

    Their swipes stay, so neither is shown to the other in the swipe queue
    again and they cannot match again. Their messages stay too, but neither
    can read them, since reading a conversation needs a match.
    """
    other_id = find_profile("username", other_username)["id"]
    ended = supabase.table("matches").delete().or_(match_between(user_id, other_id)).execute()
    return len(ended.data) > 0


def report_user(reporter_id: str, reported_username: str, reason: str, details: str) -> None:
    """Saves a report about the user with this username.

    The handle_new_report trigger in schema.sql then makes the reporter's swipe
    on that user a pass and ends a match between them, in the same transaction
    as the report, so the two cannot match again. Raises OwnProfileError when
    the username is the reporter's own and AlreadyReportedError when the
    reporter has reported this user before.
    """
    reported_id = find_profile("username", reported_username)["id"]
    if reported_id == reporter_id:
        raise OwnProfileError(reported_username)
    try:
        supabase.table("reports").insert({
            "reporter_id": reporter_id,
            "reported_id": reported_id,
            "reason": reason,
            "details": details
        }).execute()
    except APIError as error:
        if error.code == UNIQUE_VIOLATION:
            raise AlreadyReportedError(reported_username) from error
        if error.code == FOREIGN_KEY_VIOLATION:
            # The message names the constraint, which tells whose profile is missing
            if "reports_reporter_id_fkey" in (error.message or ""):
                raise NoProfileError(reporter_id) from error
            raise NotFoundError(reported_username) from error
        raise


# The matches list shows at most this many characters of each conversation's
# last message, which can have up to 2,000, on one line
PREVIEW_LENGTH = 100
# Puts matches without a time after the others
NO_TIME = (False, datetime.min.replace(tzinfo=timezone.utc))


def is_regional_indicator(character: str) -> bool:
    """Whether the character is one of the letters that make a flag in pairs."""
    return "\U0001f1e6" <= character <= "\U0001f1ff"


def splits_a_character(text: str, end: int) -> bool:
    """Whether the cut text[:end] would show only a part of what people see as one character.

    Accents, emoji skin tones, emoji joined with a zero width joiner, such as
    families, and flags are made of several characters.
    """
    before, after = text[end - 1], text[end]
    if (before == "\u200d" or after == "\u200d" or unicodedata.category(after).startswith("M")
            or "\U0001f3fb" <= after <= "\U0001f3ff" or "\U000e0020" <= after <= "\U000e007f"):
        return True
    if not is_regional_indicator(after):
        return False
    letters = 0
    while letters < end and is_regional_indicator(text[end - 1 - letters]):
        letters += 1
    return letters % 2 == 1


def message_preview(content: str) -> str:
    """The message on one line, cut after at most PREVIEW_LENGTH characters with an ellipsis.

    Every run of white space becomes one space. A cut comes at a space when one
    keeps at least half of the length, so it does not end in the middle of a
    word. Any other cut keeps emoji, flags and letters with accents whole.
    """
    text = " ".join(content.split())
    if len(text) <= PREVIEW_LENGTH:
        return text
    cut = text.rfind(" ", 0, PREVIEW_LENGTH + 1)
    if cut < PREVIEW_LENGTH // 2:
        cut = PREVIEW_LENGTH
        while cut > 1 and splits_a_character(text, cut):
            cut -= 1
    return text[:cut] + "\u2026"


def moment(time):
    """The moment a time from the database stands for, or None for no time and times Python cannot read.

    -infinity and infinity are among the times it cannot read.
    """
    try:
        parsed = datetime.fromisoformat(time)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def last_activity(match: dict) -> tuple:
    """Sort key for the later of a match's own time and its last message's, matches without either last."""
    times = [moment(match["matched_at"])]
    if match.get("last_message"):
        times.append(moment(match["last_message"]["sent_at"]))
    known = [time for time in times if time is not None]
    return (True, max(known)) if known else NO_TIME


def last_message(message, user_id: str, partner: str):
    """The last message of a conversation as the matches list shows it, or None if there is none.

    The id kept on the match can name a message that was deleted in the
    meantime, or one from another conversation in data changed by hand. Neither
    is shown.
    """
    if message is None or {message["sender_id"], message["receiver_id"]} != {user_id, partner}:
        return None
    return {
        "id": message["id"],
        "preview": message_preview(message["content"]),
        "sent_at": message["sent_at"],
        "you": 1 if message["sender_id"] == user_id else 0,
    }


def get_matches(user_id: str):
    """Returns everyone the user has matched with, or None if there are none.

    "usernames" lists their usernames, newest match first. "matches" lists each
    of them with the time of the match and the last message of the
    conversation, or None when it has none. It comes most recent conversation
    first, by the later of the two times. A database set up with an older
    schema.sql has no last_message_id column until the upgrade in the README
    is run. Until then the entries have no last message and come newest match first.
    """
    either = f"user1_id.eq.{user_id},user2_id.eq.{user_id}"

    def read_matches(columns):
        return list(rows_in_pages(lambda: supabase.table("matches").select(columns).or_(either)))

    try:
        matches = read_matches("id,user1_id,user2_id,created_at,last_message_id")
        knows_last_messages = True
    except APIError as error:
        if error.code != UNDEFINED_COLUMN:
            raise
        matches = read_matches("id,user1_id,user2_id,created_at")
        knows_last_messages = False

    # Each partner once, from the newest match. A match without a partner, which
    # the schema allows, is left out. So is a self-match, which older versions
    # made when someone liked their own profile.
    newest_match = {}
    last_message_ids = {}
    for row in reversed(matches):
        partner = row["user2_id"] if row["user1_id"] == user_id else row["user1_id"]
        if partner is None or partner == user_id:
            continue
        newest_match.setdefault(partner, row)
        # The schema allows a pair stored both ways, and the triggers keep the
        # newest message on both rows
        if row.get("last_message_id") is not None:
            last_message_ids[partner] = max(row["last_message_id"], last_message_ids.get(partner, 0))
    partners = list(newest_match)
    if not partners:
        return None

    # In batches, since the URL of one request cannot hold a long list of ids
    batch_size = min(IDS_PER_REQUEST, PAGE_SIZE)
    usernames = {}
    for start in range(0, len(partners), batch_size):
        batch = partners[start:start + batch_size]
        rows = supabase.table("profiles").select("id,username").in_("id", batch).execute().data
        usernames.update((row["id"], row["username"]) for row in rows)
    partners = [partner for partner in partners if partner in usernames]

    messages = {}
    message_ids = sorted(set(last_message_ids.values()))
    for start in range(0, len(message_ids), batch_size):
        batch = message_ids[start:start + batch_size]
        rows = (supabase.table("messages").select("id,sender_id,receiver_id,content,sent_at")
                .in_("id", batch).execute().data)
        messages.update((row["id"], row) for row in rows)

    entries = []
    for partner in partners:
        entry = {"username": usernames[partner], "matched_at": newest_match[partner]["created_at"]}
        if knows_last_messages:
            entry["last_message"] = last_message(messages.get(last_message_ids.get(partner)), user_id, partner)
        entries.append(entry)
    # The sort keeps the newest match first among equal times
    entries.sort(key=last_activity, reverse=True)
    return {"usernames": [usernames[partner] for partner in partners], "matches": entries}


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
    messages = list(rows_in_pages(lambda: supabase.table("messages").select("*").or_(conversation), after=after))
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
