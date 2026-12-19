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

notify pgrst, 'reload schema';
