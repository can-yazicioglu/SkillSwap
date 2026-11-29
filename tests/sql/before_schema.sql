-- An account that already exists when schema.sql is first run. The schema's
-- backfill step should give it a profile.
insert into auth.users (id, email, raw_user_meta_data)
values ('00000000-0000-4000-8000-000000000001', 'early.bird@example.com', '{}');
