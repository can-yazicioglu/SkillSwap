-- The parts of a Supabase database that schema.sql relies on, so the schema
-- can be loaded into plain PostgreSQL for tests. Supabase already has these.
create schema if not exists auth;

-- The roles behind the publishable key, signed-in users and the secret key.
-- They belong to the whole server, so they stay when the test database is
-- gone, and two tests that start at once can both try to add them.
do $$
begin
    if not exists (select from pg_roles where rolname = 'anon') then
        create role anon nologin noinherit;
    end if;
exception when duplicate_object or unique_violation then null;
end $$;

do $$
begin
    if not exists (select from pg_roles where rolname = 'authenticated') then
        create role authenticated nologin noinherit;
    end if;
exception when duplicate_object or unique_violation then null;
end $$;

do $$
begin
    if not exists (select from pg_roles where rolname = 'service_role') then
        create role service_role nologin noinherit bypassrls;
    end if;
exception when duplicate_object or unique_violation then null;
end $$;

create table if not exists auth.users (
    id uuid primary key default gen_random_uuid(),
    email text,
    raw_user_meta_data jsonb default '{}'::jsonb
);
