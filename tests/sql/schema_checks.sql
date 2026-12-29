-- Checks for schema.sql on PostgreSQL. tests/test_schema.py loads
-- supabase_stub.sql, before_schema.sql and schema.sql into an empty database
-- and then runs this file. Every failed check raises an error, which stops psql.
--
-- User ids: ...0001 early.bird, ...00a1 alice, ...00b2 bob, ...00c3 carol, ...00d4 dan

-- The backfill gave the account that existed before the schema a profile
do $$
begin
    assert (select username from profiles where id = '00000000-0000-4000-8000-000000000001') = 'early.bird',
        'the backfill did not create a profile for an existing account';
end $$;

-- Signing up creates a profile named after the chosen username, or else the email
insert into auth.users (id, email, raw_user_meta_data) values
    ('00000000-0000-4000-8000-0000000000a1', 'alice@example.com', '{"username": "alice"}'),
    ('00000000-0000-4000-8000-0000000000b2', 'bob.smith@example.com', '{}'),
    ('00000000-0000-4000-8000-0000000000c3', 'carol@example.com', '{"username": "carol"}');

do $$
begin
    assert (select username from profiles where id = '00000000-0000-4000-8000-0000000000a1') = 'alice',
        'signing up did not use the chosen username';
    assert (select username from profiles where id = '00000000-0000-4000-8000-0000000000b2') = 'bob.smith',
        'signing up without a username did not use the name from the email';
    assert (select bio from profiles where id = '00000000-0000-4000-8000-0000000000a1') = '',
        'a new profile does not start with an empty bio';
end $$;

-- A like becomes a match only when it is returned. Each pair is stored once,
-- with the smaller id first, whoever liked first.
insert into swipes (swiper_id, swiped_id, direction)
values ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000a1', 'like');

do $$
begin
    assert (select count(*) from matches) = 0, 'a like that was not returned created a match';
end $$;

insert into swipes (swiper_id, swiped_id, direction) values
    ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'like'),
    ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000c3', 'like'),
    ('00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-0000000000a1', 'like');

do $$
begin
    assert (select count(*) from matches) = 2, 'two returned likes did not create exactly two matches';
    assert exists (select 1 from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
                   and user2_id = '00000000-0000-4000-8000-0000000000b2'), 'the alice and bob match is missing';
    assert exists (select 1 from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
                   and user2_id = '00000000-0000-4000-8000-0000000000c3'), 'the alice and carol match is missing';
end $$;

-- A pass is never part of a match, before or after the like
insert into swipes (swiper_id, swiped_id, direction) values
    ('00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-0000000000b2', 'like'),
    ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-000000000001', 'pass'),
    ('00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-0000000000b2', 'pass'),
    ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000c3', 'like');

do $$
begin
    assert (select count(*) from matches) = 2, 'a like answered with a pass created a match';
end $$;

-- Each user can swipe on someone once, only with like or pass, and skills are
-- stored once by name and linked as teach or learn
insert into skills (name) values ('Guitar');

do $$
begin
    begin
        insert into swipes (swiper_id, swiped_id, direction)
        values ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'pass');
        raise exception 'a second swipe on the same user was accepted';
    exception when unique_violation then
        null;
    end;
    begin
        insert into swipes (swiper_id, swiped_id, direction)
        values ('00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-000000000001', 'maybe');
        raise exception 'a swipe direction other than like or pass was accepted';
    exception when check_violation then
        null;
    end;
    begin
        insert into skills (name) values ('Guitar');
        raise exception 'the same skill name was stored twice';
    exception when unique_violation then
        null;
    end;
    begin
        insert into user_skills (user_id, skill_id, type)
        select '00000000-0000-4000-8000-0000000000a1', id, 'master' from skills where name = 'Guitar';
        raise exception 'a skill type other than teach or learn was accepted';
    exception when check_violation then
        null;
    end;
end $$;

-- A report makes its sender's swipe on the reported user a pass and ends a
-- match between the two. The match of carol and alice is stored with alice
-- first, the other way round from carol's report about her.
insert into reports (reporter_id, reported_id, reason)
values ('00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-0000000000a1', 'harassment');

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    carol constant uuid := '00000000-0000-4000-8000-0000000000c3';
begin
    assert not exists (select 1 from matches where carol in (user1_id, user2_id)),
        'a report did not end a match stored with the reported user first';
    assert (select direction from swipes where swiper_id = carol and swiped_id = alice) = 'pass',
        'a report did not turn the like of its sender into a pass';
    assert (select direction from swipes where swiper_id = alice and swiped_id = carol) = 'like',
        'a report changed the swipe of the user it is about';
end $$;

-- A report has one of the known reasons, and a user reports someone else, and
-- each person at most once
insert into reports (reporter_id, reported_id, reason)
values ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000c3', 'spam');

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    bob constant uuid := '00000000-0000-4000-8000-0000000000b2';
    carol constant uuid := '00000000-0000-4000-8000-0000000000c3';
begin
    assert (select count(*) from reports where details = '' and created_at is not null) = 2,
        'a new report does not start with empty details and the time it was sent';
    assert (select direction from swipes where swiper_id = alice and swiped_id = carol) = 'pass',
        'a report did not turn the like of its sender into a pass';
    assert exists (select 1 from matches where user1_id = alice and user2_id = bob),
        'a report ended a match with someone else';
    assert obj_description('public.reports'::regclass, 'pg_class') = 'Reports that users send about other users '
        'from the swipe card or a chat. The reported user is not told about them.',
        'the reports table does not say what it holds';
    begin
        insert into reports (reporter_id, reported_id, reason) values (carol, alice, 'spam');
        raise exception 'a second report about the same user was accepted';
    exception when unique_violation then
        null;
    end;
    begin
        insert into reports (reporter_id, reported_id, reason) values (bob, alice, 'rude');
        raise exception 'a report reason other than the known ones was accepted';
    exception when check_violation then
        null;
    end;
    begin
        insert into reports (reporter_id, reported_id, reason) values (bob, bob, 'spam');
        raise exception 'a user could report themselves';
    exception when check_violation then
        null;
    end;
    begin
        insert into reports (reporter_id, reason) values (bob, 'spam');
        raise exception 'a report without the user it is about was accepted';
    exception when not_null_violation then
        null;
    end;
end $$;

-- A report about someone the reporter never swiped on saves a pass, and a
-- report saved by hand without a reporter changes no swipe
insert into reports (reporter_id, reported_id, reason) values
    ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-000000000001', 'fake_profile'),
    (null, '00000000-0000-4000-8000-0000000000b2', 'other');

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    early_bird constant uuid := '00000000-0000-4000-8000-000000000001';
    failed_constraint text;
begin
    assert (select direction from swipes where swiper_id = alice and swiped_id = early_bird) = 'pass',
        'a report about someone the reporter never swiped on did not save a pass';
    assert not exists (select 1 from swipes where swiper_id is null), 'a report without a reporter saved a swipe';
    assert (select count(*) from swipes) = 9, 'the reports changed the swipes in another way';
    -- The API tells from the constraint's name that the reporter has no profile
    begin
        insert into reports (reporter_id, reported_id, reason)
        values ('00000000-0000-4000-8000-0000000000e5', alice, 'spam');
        raise exception 'a report from an account without a profile was accepted';
    exception when foreign_key_violation then
        get stacked diagnostics failed_constraint = constraint_name;
        assert failed_constraint = 'reports_reporter_id_fkey',
            'a report from an account without a profile names the constraint ' || failed_constraint;
    end;
end $$;

-- Each match keeps the id of the newest message between its two users, sent
-- either way. Messages without a sender or a receiver belong to no match.
insert into messages (sender_id, receiver_id, content)
values ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'Alice to Bob');
insert into messages (sender_id, receiver_id, content) values
    ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000a1', 'Bob to Alice'),
    ('00000000-0000-4000-8000-0000000000b2', null, 'Bob to nobody');
insert into messages (sender_id, receiver_id, content)
values (null, '00000000-0000-4000-8000-0000000000a1', 'Nobody to Alice');

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    bob constant uuid := '00000000-0000-4000-8000-0000000000b2';
begin
    assert (select last_message_id from matches where user1_id = alice and user2_id = bob)
        = (select id from messages where content = 'Bob to Alice'),
        'a match does not keep the newest message between its users';
    assert col_description('public.matches'::regclass,
                           (select attnum from pg_attribute
                            where attrelid = 'public.matches'::regclass and attname = 'last_message_id'))
        = 'The id of the newest message between the two users, kept up to date by the on_match_created, '
          'on_message_created, on_message_deleted and on_messages_truncated triggers. Null when they have none.',
        'the last_message_id column does not say what it holds';
end $$;

-- Deleting an older message changes nothing, and deleting the newest one
-- gives the match the newest message left, or none
delete from messages where content = 'Nobody to Alice';
delete from messages where content = 'Alice to Bob';

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    bob constant uuid := '00000000-0000-4000-8000-0000000000b2';
begin
    assert (select last_message_id from matches where user1_id = alice and user2_id = bob)
        = (select id from messages where content = 'Bob to Alice'),
        'deleting an older message changed the last message of a match';
end $$;

insert into messages (sender_id, receiver_id, content)
values ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'Alice to Bob again');
delete from messages where content = 'Alice to Bob again';

do $$
declare
    alice constant uuid := '00000000-0000-4000-8000-0000000000a1';
    bob constant uuid := '00000000-0000-4000-8000-0000000000b2';
begin
    assert (select last_message_id from matches where user1_id = alice and user2_id = bob)
        = (select id from messages where content = 'Bob to Alice'),
        'deleting the newest message did not give the match the one before it';
end $$;

delete from messages where content = 'Bob to Alice';

do $$
begin
    assert (select last_message_id from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
            and user2_id = '00000000-0000-4000-8000-0000000000b2') is null,
        'deleting the only message left the match with a last message';
end $$;

-- One statement can delete several messages, the newest among them
insert into messages (sender_id, receiver_id, content) values
    ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'First'),
    ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000a1', 'Second'),
    ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2', 'Third');
delete from messages where content in ('Second', 'Third');

do $$
begin
    assert (select last_message_id from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
            and user2_id = '00000000-0000-4000-8000-0000000000b2') = (select id from messages where content = 'First'),
        'deleting the two newest messages at once did not give the match the one before them';
end $$;

-- Emptying the table leaves no match with a last message, and a message saved
-- after it becomes the last one, also when its id starts again from 1
truncate messages restart identity;

do $$
begin
    assert not exists (select 1 from matches where last_message_id is not null),
        'a match kept a last message after all messages were deleted';
end $$;

insert into messages (sender_id, receiver_id, content)
values ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000a1', 'Bob to Alice again');

do $$
begin
    assert (select last_message_id from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
            and user2_id = '00000000-0000-4000-8000-0000000000b2')
        = (select id from messages where content = 'Bob to Alice again'),
        'a message saved after all others were deleted is not the last one of its match';
end $$;

-- A match made again by hand starts with the newest message the two have
delete from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
    and user2_id = '00000000-0000-4000-8000-0000000000b2';
insert into matches (user1_id, user2_id)
values ('00000000-0000-4000-8000-0000000000a1', '00000000-0000-4000-8000-0000000000b2');

do $$
begin
    assert (select last_message_id from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
            and user2_id = '00000000-0000-4000-8000-0000000000b2')
        = (select id from messages where content = 'Bob to Alice again'),
        'a match made again does not start with the newest message of the two';
end $$;

-- Deleting an account removes its profile and everything that refers to it,
-- except the reports it sent, which stay without the account
insert into user_skills (user_id, skill_id, type)
select '00000000-0000-4000-8000-0000000000c3', id, 'teach' from skills where name = 'Guitar';
insert into messages (sender_id, receiver_id, content)
values ('00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-0000000000a1', 'Hi Alice');
delete from auth.users where id = '00000000-0000-4000-8000-0000000000c3';

do $$
declare
    carol constant uuid := '00000000-0000-4000-8000-0000000000c3';
begin
    assert not exists (select 1 from profiles where id = carol), 'the deleted account kept its profile';
    assert not exists (select 1 from user_skills where user_id = carol), 'the deleted account kept its skills';
    assert not exists (select 1 from swipes where carol in (swiper_id, swiped_id)), 'swipes outlived the account';
    assert not exists (select 1 from matches where carol in (user1_id, user2_id)), 'a match outlived the account';
    assert not exists (select 1 from messages where carol in (sender_id, receiver_id)),
        'messages outlived the account';
    assert exists (select 1 from skills where name = 'Guitar'), 'a shared skill was deleted with one account';
    assert not exists (select 1 from reports where reported_id = carol), 'a report outlived the account it was about';
    assert (select count(*) from reports where reporter_id is null
            and reported_id = '00000000-0000-4000-8000-0000000000a1' and reason = 'harassment') = 1,
        'a report was deleted with the account that sent it';
end $$;

-- Row level security is on for every table and no policy opens one up. So
-- roles that may read and write every table, like the role behind Supabase's
-- publishable key, still see and change no rows. Only the secret key, which
-- bypasses row level security, reaches the data.
do $$
begin
    assert (select count(*) from pg_class
            where relnamespace = 'public'::regnamespace and relrowsecurity
              and relname in ('profiles', 'skills', 'user_skills', 'swipes', 'matches', 'messages', 'reports')) = 7,
        'row level security is not enabled on every table';
    assert not exists (select 1 from pg_policies where schemaname = 'public'),
        'a row level security policy opens a table';
end $$;

set role pg_read_all_data;

do $$
begin
    assert (select count(*) from profiles) = 0, 'a role without a policy can read profiles';
    assert (select count(*) from messages) = 0, 'a role without a policy can read messages';
    assert (select count(*) from reports) = 0, 'a role without a policy can read reports';
end $$;

reset role;
set role pg_write_all_data;

do $$
begin
    insert into skills (name) values ('Lockpicking');
    raise exception 'a role without a policy can insert rows';
exception when insufficient_privilege then
    if sqlerrm not like '%row-level security%' then
        raise;
    end if;
end $$;

-- An update or delete that row level security blocks changes no rows and raises no error
do $$
declare
    changed integer;
begin
    update profiles set bio = 'changed';
    get diagnostics changed = row_count;
    assert changed = 0, 'a role without a policy can update profiles';
    delete from swipes;
    get diagnostics changed = row_count;
    assert changed = 0, 'a role without a policy can delete swipes';
end $$;

reset role;

do $$
begin
    assert not exists (select 1 from profiles where bio = 'changed'), 'a blocked update changed a profile';
    assert (select count(*) from swipes) = 5, 'a blocked delete removed swipes';
end $$;

-- schema.sql can be run again: it keeps the data and does not add a second
-- copy of any trigger
\ir ../../schema.sql

do $$
begin
    assert (select count(*) from profiles) = 3, 'running schema.sql again changed the profiles';
    assert (select count(*) from swipes) = 5, 'running schema.sql again changed the swipes';
    assert (select count(*) from matches) = 1, 'running schema.sql again changed the matches';
    assert (select count(*) from reports) = 3, 'running schema.sql again changed the reports';
    assert (select count(*) from pg_indexes where schemaname = 'public' and tablename = 'reports') = 3,
        'running schema.sql again duplicated an index of the reports';
    assert (select count(*) from pg_indexes where schemaname = 'public' and tablename = 'messages') = 2,
        'running schema.sql again duplicated an index of the messages';
    assert (select count(*) from pg_indexes where schemaname = 'public' and tablename = 'user_skills') = 3,
        'the skill lists do not have the indexes on their id, their user and their skill and type once each';
    assert (select count(*) from pg_indexes where schemaname = 'public' and tablename = 'skills') = 3,
        'the skills do not have the indexes on their id, name and match_name once each';
    assert (select count(*) from pg_trigger
            where tgname in ('on_auth_user_created', 'on_swipe_created', 'on_report_created', 'on_match_created',
                             'on_message_created', 'on_message_deleted', 'on_messages_truncated')) = 7,
        'running schema.sql again duplicated a trigger';
    assert (select last_message_id from matches where user1_id = '00000000-0000-4000-8000-0000000000a1'
            and user2_id = '00000000-0000-4000-8000-0000000000b2')
        = (select id from messages where content = 'Bob to Alice again'),
        'running schema.sql again changed the last message of a match';
end $$;

insert into auth.users (id, email, raw_user_meta_data)
values ('00000000-0000-4000-8000-0000000000d4', 'dan@example.com', '{"username": "dan"}');
insert into swipes (swiper_id, swiped_id, direction) values
    ('00000000-0000-4000-8000-0000000000d4', '00000000-0000-4000-8000-0000000000b2', 'like'),
    ('00000000-0000-4000-8000-0000000000b2', '00000000-0000-4000-8000-0000000000d4', 'like');

do $$
begin
    assert (select username from profiles where id = '00000000-0000-4000-8000-0000000000d4') = 'dan',
        'signing up stopped working after running schema.sql again';
    assert exists (select 1 from matches where user1_id = '00000000-0000-4000-8000-0000000000b2'
                   and user2_id = '00000000-0000-4000-8000-0000000000d4'),
        'matching stopped working after running schema.sql again';
end $$;

-- Ending a match deletes it, either way round as the API does. The likes and
-- messages stay, and since neither user can swipe on the other again, nothing
-- makes the match again.
insert into messages (sender_id, receiver_id, content)
values ('00000000-0000-4000-8000-0000000000d4', '00000000-0000-4000-8000-0000000000b2', 'Hi Bob');
delete from matches
where (user1_id = '00000000-0000-4000-8000-0000000000d4' and user2_id = '00000000-0000-4000-8000-0000000000b2')
   or (user1_id = '00000000-0000-4000-8000-0000000000b2' and user2_id = '00000000-0000-4000-8000-0000000000d4');

do $$
declare
    bob constant uuid := '00000000-0000-4000-8000-0000000000b2';
    dan constant uuid := '00000000-0000-4000-8000-0000000000d4';
begin
    assert not exists (select 1 from matches where bob in (user1_id, user2_id) and dan in (user1_id, user2_id)),
        'the ended match is still there';
    assert (select count(*) from swipes where swiper_id in (bob, dan) and swiped_id in (bob, dan)) = 2,
        'ending a match changed the likes';
    assert (select count(*) from messages where sender_id = dan and receiver_id = bob) = 1,
        'ending a match deleted the messages';
    begin
        insert into swipes (swiper_id, swiped_id, direction) values (dan, bob, 'like');
        raise exception 'a user could swipe again on someone they had unmatched';
    exception when unique_violation then
        null;
    end;
    begin
        insert into swipes (swiper_id, swiped_id, direction) values (bob, dan, 'like');
        raise exception 'a user could swipe again on someone who had unmatched them';
    exception when unique_violation then
        null;
    end;
    assert not exists (select 1 from matches where bob in (user1_id, user2_id) and dan in (user1_id, user2_id)),
        'the ended match came back';
end $$;
