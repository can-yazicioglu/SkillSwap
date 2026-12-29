-- ============================================================
-- SkillSwap database schema
-- Run once in the Supabase SQL editor.
-- ============================================================

-- One profile row per authenticated user
create table if not exists profiles (
    id uuid primary key references auth.users on delete cascade,
    username text unique not null,
    bio text default ''
);

-- Every distinct skill in the system, stored once
create table if not exists skills (
    id bigint generated always as identity primary key,
    name text unique not null
);

-- Links a user to a skill, either as something they teach or want to learn
create table if not exists user_skills (
    id bigint generated always as identity primary key,
    user_id uuid references profiles(id) on delete cascade,
    skill_id bigint references skills(id) on delete cascade,
    type text not null check (type in ('teach', 'learn'))
);

-- One row per swipe action
create table if not exists swipes (
    id bigint generated always as identity primary key,
    swiper_id uuid references profiles(id) on delete cascade,
    swiped_id uuid references profiles(id) on delete cascade,
    direction text not null check (direction in ('like', 'pass')),
    created_at timestamptz default now(),
    unique (swiper_id, swiped_id)
);

-- Created automatically when two users like each other
create table if not exists matches (
    id bigint generated always as identity primary key,
    user1_id uuid references profiles(id) on delete cascade,
    user2_id uuid references profiles(id) on delete cascade,
    created_at timestamptz default now(),
    unique (user1_id, user2_id)
);

create table if not exists messages (
    id bigint generated always as identity primary key,
    sender_id uuid references profiles(id) on delete cascade,
    receiver_id uuid references profiles(id) on delete cascade,
    content text not null,
    sent_at timestamptz default now()
);

-- ------------------------------------------------------------
-- Create a profile row whenever a new auth user signs up
-- ------------------------------------------------------------
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    insert into public.profiles (id, username)
    values (
        new.id,
        coalesce(new.raw_user_meta_data->>'username', split_part(new.email, '@', 1))
    );
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function public.handle_new_user();

-- ------------------------------------------------------------
-- Create a match when a like is reciprocated
-- ------------------------------------------------------------
create or replace function public.handle_new_swipe()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    if new.direction = 'like' then
        -- Two likes saved at the same moment cannot see each other until both
        -- commit, so neither would make the match. This lock on the pair makes
        -- the second like wait until the first commits. Under READ COMMITTED,
        -- the default in PostgreSQL and Supabase, the check below then sees
        -- the first like.
        perform pg_advisory_xact_lock(hashtextextended(
            'skillswap match ' || least(new.swiper_id, new.swiped_id)::text
            || ' ' || greatest(new.swiper_id, new.swiped_id)::text, 0));
        if exists (
            select 1 from public.swipes
            where swiper_id = new.swiped_id
              and swiped_id = new.swiper_id
              and direction = 'like'
        ) then
            insert into public.matches (user1_id, user2_id)
            values (
                least(new.swiper_id, new.swiped_id),
                greatest(new.swiper_id, new.swiped_id)
            )
            on conflict do nothing;
        end if;
    end if;
    return new;
end;
$$;

drop trigger if exists on_swipe_created on public.swipes;
create trigger on_swipe_created
    after insert on public.swipes
    for each row execute function public.handle_new_swipe();

-- ------------------------------------------------------------
-- Backfill profiles for accounts created before the trigger
-- ------------------------------------------------------------
insert into public.profiles (id, username)
select
    id,
    coalesce(raw_user_meta_data->>'username', split_part(email, '@', 1))
from auth.users
on conflict (id) do nothing;

-- ------------------------------------------------------------
-- Lock the tables down. The frontend only uses Supabase for auth
-- and reaches all data through the API, which authenticates with
-- the secret key. Enabling RLS with no policies means the
-- publishable key cannot read or write any of these tables.
-- ------------------------------------------------------------
alter table profiles enable row level security;
alter table skills enable row level security;
alter table user_skills enable row level security;
alter table swipes enable row level security;
alter table matches enable row level security;
alter table messages enable row level security;

-- ------------------------------------------------------------
-- Reports
-- Users can report other users, for the people who run the app
-- to review in the Supabase dashboard. A project made with an
-- older version of this file gets reports when the part from
-- the "Create a match when a like is reciprocated" heading to
-- the end of the file is run in the SQL editor. That part also
-- brings the match trigger up to date, since older versions of
-- it lack the lock that the report trigger relies on.
-- ------------------------------------------------------------
create table if not exists reports (
    id bigint generated always as identity primary key,
    -- A report stays when the account that sent it is deleted
    reporter_id uuid references profiles(id) on delete set null,
    reported_id uuid not null references profiles(id) on delete cascade,
    reason text not null check (reason in ('spam', 'harassment', 'inappropriate', 'fake_profile', 'other')),
    details text not null default '',
    created_at timestamptz not null default now(),
    unique (reporter_id, reported_id),
    check (reporter_id <> reported_id)
);

create index if not exists reports_reported_id_idx on reports (reported_id);

comment on table reports is 'Reports that users send about other users from the swipe card or a chat. '
    'The reported user is not told about them.';

alter table reports enable row level security;

-- A report also makes the reporter's swipe on the reported user a pass and
-- ends a match between them, in the same transaction as the report. The swipe
-- queue then never shows the reported user to the reporter again, and since a
-- match needs a like from each, the two cannot match again.
create or replace function public.handle_new_report()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    -- A report saved by hand without a reporter has no swipe to change
    if new.reporter_id is null then
        return new;
    end if;
    insert into public.swipes (swiper_id, swiped_id, direction)
    values (new.reporter_id, new.reported_id, 'pass')
    on conflict (swiper_id, swiped_id) do update set direction = 'pass';
    -- The lock that handle_new_swipe takes for the pair. A like saved at the
    -- same moment either took it first, and the delete below then waits until
    -- that like has committed and sees its match, or it waits until this
    -- report has committed and then sees the pass. The pass is saved before
    -- the lock is taken: a like that the reporter saves at the same moment
    -- holds its new swipe while it waits for the lock, and the pass waits for
    -- that swipe, so taking the lock first could make each wait for the other.
    perform pg_advisory_xact_lock(hashtextextended(
        'skillswap match ' || least(new.reporter_id, new.reported_id)::text
        || ' ' || greatest(new.reporter_id, new.reported_id)::text, 0));
    delete from public.matches
    where (user1_id = new.reporter_id and user2_id = new.reported_id)
       or (user1_id = new.reported_id and user2_id = new.reporter_id);
    return new;
end;
$$;

drop trigger if exists on_report_created on public.reports;
create trigger on_report_created
    after insert on public.reports
    for each row execute function public.handle_new_report();

-- ------------------------------------------------------------
-- The last message of each match
-- The matches page shows the last message of every
-- conversation. Each match keeps the id of the newest message
-- between its two users, so the page does not have to read the
-- conversations. Triggers keep it up to date when a match is
-- made and when messages are saved or deleted. A project made
-- with an older version of this file gets it, and the ids for
-- the messages it already has, when the part from the "Create a
-- match when a like is reciprocated" heading to the end of the
-- file is run.
-- ------------------------------------------------------------
alter table matches add column if not exists last_message_id bigint;

comment on column matches.last_message_id is 'The id of the newest message between the two users, '
    'kept up to date by the on_match_created, on_message_created, on_message_deleted and '
    'on_messages_truncated triggers. Null when they have none.';

-- Finds the newest message from one user to another at once, however many
-- messages others have saved since
create index if not exists messages_sender_id_receiver_id_id_idx on messages (sender_id, receiver_id, id);

-- The newest message is the one saved last, which has the greatest id. Of two
-- messages saved at the same moment in the same conversation, the second waits
-- until the first is committed, and then keeps the greater id of the two.
create or replace function public.handle_new_message()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    update public.matches
    set last_message_id = new.id
    where ((user1_id = new.sender_id and user2_id = new.receiver_id)
        or (user1_id = new.receiver_id and user2_id = new.sender_id))
      and (last_message_id is null or last_message_id < new.id);
    return new;
end;
$$;

drop trigger if exists on_message_created on public.messages;
create trigger on_message_created
    after insert on public.messages
    for each row execute function public.handle_new_message();

-- The app never deletes messages, but they can be deleted in the dashboard or
-- with an account. When the newest message of a match goes, the one before it
-- takes its place. The match is locked first, so that a message saved or
-- deleted at the same moment in the same conversation is committed before this
-- looks for the newest one left.
create or replace function public.handle_deleted_message()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    perform 1 from public.matches
    where (user1_id = old.sender_id and user2_id = old.receiver_id)
       or (user1_id = old.receiver_id and user2_id = old.sender_id)
    for update;
    update public.matches
    set last_message_id = greatest(
        (select max(id) from public.messages where sender_id = old.sender_id and receiver_id = old.receiver_id),
        (select max(id) from public.messages where sender_id = old.receiver_id and receiver_id = old.sender_id))
    where last_message_id = old.id
      and ((user1_id = old.sender_id and user2_id = old.receiver_id)
        or (user1_id = old.receiver_id and user2_id = old.sender_id));
    return old;
end;
$$;

drop trigger if exists on_message_deleted on public.messages;
create trigger on_message_deleted
    after delete on public.messages
    for each row execute function public.handle_deleted_message();

-- Emptying the whole messages table runs no trigger for each row, and can
-- start the ids again from 1
create or replace function public.handle_truncated_messages()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    update public.matches set last_message_id = null where last_message_id is not null;
    return null;
end;
$$;

drop trigger if exists on_messages_truncated on public.messages;
create trigger on_messages_truncated
    after truncate on public.messages
    for each statement execute function public.handle_truncated_messages();

-- Two people can have messages from before their match, when it was ended and
-- then made again in the dashboard, so a match starts with the newest of them
create or replace function public.handle_new_match()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    new.last_message_id = greatest(
        (select max(id) from public.messages where sender_id = new.user1_id and receiver_id = new.user2_id),
        (select max(id) from public.messages where sender_id = new.user2_id and receiver_id = new.user1_id));
    return new;
end;
$$;

drop trigger if exists on_match_created on public.matches;
create trigger on_match_created
    before insert on public.matches
    for each row execute function public.handle_new_match();

-- Gives matches the newest of the messages saved before the triggers existed.
-- It only ever raises an id, so running it again changes nothing, also while
-- new messages are being saved.
update matches
set last_message_id = newest.id
from (
    select least(sender_id, receiver_id) as first_id, greatest(sender_id, receiver_id) as second_id,
           max(id) as id
    from messages
    where sender_id is not null and receiver_id is not null
    group by 1, 2
) as newest
where ((matches.user1_id = newest.first_id and matches.user2_id = newest.second_id)
    or (matches.user1_id = newest.second_id and matches.user2_id = newest.first_id))
  and (matches.last_message_id is null or matches.last_message_id < newest.id);

-- ------------------------------------------------------------
-- Find the skill lists of a person and the people with a skill
-- Each swipe card needs both. Without these indexes PostgreSQL
-- reads the whole table for them. The same part of this file as
-- above adds them to a project made with an older version of it.
-- ------------------------------------------------------------
create index if not exists user_skills_user_id_idx on user_skills (user_id);
create index if not exists user_skills_skill_id_type_idx on user_skills (skill_id, type);

-- ------------------------------------------------------------
-- The same skill in any spelling
-- People write one skill in different ways, such as "python"
-- and "Python". The skills table keeps every spelling, so each
-- list shows what its owner wrote, and match_name is the same
-- for all that differ only in capitals and spaces. The swipe
-- queue finds people by it. A project made with an older
-- version of this file gets it, also for the skills it has
-- already, when the part from the "Create a match when a like
-- is reciprocated" heading to the end of the file is run.
-- ------------------------------------------------------------
alter table skills add column if not exists match_name text
    generated always as (lower(btrim(regexp_replace(name, '\s+', ' ', 'g')))) stored;

comment on column skills.match_name is 'The name in small letters with single spaces, which the database '
    'fills in itself. Skills with the same match_name are the same skill for the swipe queue.';

-- Older versions of the API saved long names too, and the small letters of one
-- can take more room than the usual kind of index has. A hash index takes any.
create index if not exists skills_match_name_idx on skills using hash (match_name);

-- ------------------------------------------------------------
-- Skill suggestions
-- The profile setup page suggests skills while someone types
-- one. They come from the lists of other people, each with the
-- number of people who teach it and who want to learn it. All
-- spellings of a skill count as one, which is shown the way
-- most lists have it. kind is the list that the skill is for,
-- 'teach' or 'learn'. The same part of this file as above adds
-- this to a project made with an older version of it.
-- ------------------------------------------------------------
create or replace function public.suggest_skills(typed text, viewer uuid, kind text, most integer)
returns table (name text, teachers bigint, learners bigint)
language sql
stable
set search_path = public
as $$
    with wanted as (
        -- In the form of skills.match_name
        select lower(btrim(regexp_replace(typed, '\s+', ' ', 'g'))) as text
    ),
    found as (
        select skills.match_name,
               -- The spelling in most lists, and the oldest of equally common ones
               mode() within group (order by skills.id) as skill_id,
               count(distinct user_skills.user_id) filter (where user_skills.type = 'teach') as teachers,
               count(distinct user_skills.user_id) filter (where user_skills.type = 'learn') as learners
        from wanted
        -- A word of the skill starts with the text. Three characters or more
        -- can also be inside a word, such as "script" in "JavaScript".
        join skills on strpos(' ' || skills.match_name, ' ' || wanted.text) > 0
                    or (char_length(wanted.text) > 2 and strpos(skills.match_name, wanted.text) > 0)
        join user_skills on user_skills.skill_id = skills.id
        where wanted.text <> ''
          and user_skills.user_id <> viewer
          -- Older versions of the API saved longer names, which it now refuses
          and char_length(btrim(skills.name)) <= 100
        group by skills.match_name
    )
    select btrim(regexp_replace(skills.name, '\s+', ' ', 'g')), found.teachers, found.learners
    from found
    cross join wanted
    join skills on skills.id = found.skill_id
    order by found.match_name = wanted.text desc,
             starts_with(found.match_name, wanted.text) desc,
             strpos(found.match_name, ' ' || wanted.text) > 0 desc,
             -- What more people would be a match for comes first
             case kind when 'teach' then found.learners else found.teachers end desc,
             found.teachers + found.learners desc,
             found.match_name
    limit most;
$$;

-- PostgreSQL lets everyone run a new function, and the Data API offers it to
-- the publishable key. Only the API may ask for suggestions.
revoke execute on function public.suggest_skills(text, uuid, text, integer) from public, anon, authenticated;
grant execute on function public.suggest_skills(text, uuid, text, integer) to service_role;

-- ------------------------------------------------------------
-- Let the API reach the tables
-- The API reads and writes them with the secret key, whose role
-- is service_role. Supabase used to open every new table to that
-- role by itself. Since 2026 it no longer does so by default, and
-- without this every request of the API in a new project would
-- fail with "permission denied for table". The roles of the
-- publishable key, anon and authenticated, get nothing here.
-- ------------------------------------------------------------
grant select, insert, update, delete
    on profiles, skills, user_skills, swipes, matches, messages, reports
    to service_role;

notify pgrst, 'reload schema';
