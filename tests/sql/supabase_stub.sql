-- The parts of a Supabase database that schema.sql relies on, so the schema
-- can be loaded into plain PostgreSQL for tests. Supabase already has these.
create schema if not exists auth;

create table if not exists auth.users (
    id uuid primary key default gen_random_uuid(),
    email text,
    raw_user_meta_data jsonb default '{}'::jsonb
);
