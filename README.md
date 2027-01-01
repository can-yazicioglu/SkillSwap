# SkillSwap

[![Tests](https://github.com/can-yazicioglu/SkillSwap/actions/workflows/tests.yml/badge.svg)](https://github.com/can-yazicioglu/SkillSwap/actions/workflows/tests.yml)

A university team project that matches people who want to teach a skill with people who want to learn one. Built with FastAPI, Supabase and vanilla JavaScript.

[Features](#features) · [Setup](#setup) · [Tests](#tests) · [Security work](#security-review-and-remediation) · [My contribution](#what-i-worked-on)

![SkillSwap demo](docs/demo.gif)

## The idea

Someone who plays guitar but wants to learn Python, and someone who codes but wants to play guitar, should be able to find each other in two swipes. SkillSwap builds a profile from the skills you offer and the skills you want, then surfaces mutual matches and opens a chat between the two people.

## Features

**Accounts and profiles**

- Email and password sign up and login through Supabase Auth, with client side validation on both forms
- Sign up says when a username is already taken instead of showing a database error, and tells new users when Supabase wants them to confirm their email address before the first login
- Profile setup where a user writes a bio and builds two separate skill lists, one for what they can teach and one for what they want to learn, managed as add and remove tags. Enter adds the skill in the field, and a skill that is still in its field is saved with the rest
- While you type a skill, the page suggests skills from other people's lists. For a skill you can teach it says how many people want to learn it, and for one you want to learn how many people teach it, when there are any. The arrow keys and Enter pick a suggestion as well as the mouse, and screen readers read how many there are. Whatever you type can still be added as it is
- Skills are stored in a normalised `skills` table and linked through a `user_skills` join table, so a skill is reused across users rather than duplicated

**Swiping and matching**

- One profile card at a time, with like and pass buttons and directional swipe animations
- The queue ranks people by how well their skills fit yours. Two-way swaps come first: people who teach a skill you want to learn and want to learn a skill you teach. Then come people with more fitting skills, counting both what they can teach you and what they want to learn from you, and for equal counts whoever can teach you more. Everyone else follows. Capitals and extra spaces in the name of a skill make no difference, so `python` matches `Python`
- Each card says what the person can teach you and what they want to learn from you, and highlights those skills
- The queue automatically excludes you and anyone you have already swiped on, so no profile is shown twice, however many people you have swiped on
- Mutual match detection, so liking someone who has already liked you triggers a match overlay
- An empty state for when there is nobody left to swipe on

**Matches and messaging**

- A matches page listing everyone you have matched with, most recent conversation first, with live client side search and a running match count. Each name is a link to the chat with that person, so the page also works with the keyboard
- Under each name the last message of the conversation, on one line, with "You:" before a message you sent, and when it was sent: the time for a message from today, the day and month for one from this year and the full date for older ones. A match without messages says so, and counts from when it was made, so a new match comes first. Screen readers read the last message and its time with the name
- Unmatching from the matches page or the chat, after a confirmation dialog. The match ends for both people and their chat closes for both. Both have already swiped on each other, so neither sees the other in Swipe again and they cannot match again. Their messages stay in the database, but neither can open the conversation any more, and a chat that is open on the other side stops at its next check
- One to one chat per match, with messages ordered chronologically and rendered as sent and received bubbles with timestamps
- An open chat checks for new messages every three seconds, so replies appear without reloading the page. It stops checking while the tab is hidden and checks at once when the tab is shown again or the connection returns. When the server cannot be reached or gives no answer within 15 seconds, the chat says so under the messages and waits longer between tries, up to a minute
- Screen readers read new messages as they arrive, and an empty or unavailable conversation says so

**Reporting**

- A Report button on the swipe card and in the chat. A report gives one of five reasons, spam or scam, harassment or hate, inappropriate content, a fake profile or something else, and can add details of up to 1,000 characters. It is saved in the `reports` table for the people who run the app to review, and the person reported is not told about it
- After a report the two cannot match. The report counts as a pass, so the reporter never sees that person in Swipe again, and a match between them ends for both, which closes their chat. A chat that closed because the match ended keeps its Report button, so what was said there can still be reported
- When a report cannot be sent or gets no answer within 15 seconds, the dialog says why and keeps the reason and details for another try

**Accessibility**

- The pages are made to work with a screen reader, with the keyboard alone and with weaker eyesight. The yardstick is level AA of the [Web Content Accessibility Guidelines 2.2](https://www.w3.org/TR/WCAG22/). The tests check a part of it on every page, which does not prove that the pages meet all of it
- Each page has a main region and one main heading, and a page with a menu starts with a link that skips it. The menu marks the page that is open. On a phone its button tells screen readers whether the menu is open, and Escape closes it
- After a swipe, screen readers read who is on the card now and how their skills fit yours. The match popup keeps the keyboard until it closes, and an Enter that is held down presses a button only once
- In the chat, screen readers read who wrote each message, and on the matches page how many matches a search found. When something is missing or wrong in the login or signup form, the focus goes to the first field with an error
- Text has a contrast of at least 4.5:1 with what is behind it, or 3:1 when it is large, and fields stand out from the page with at least 3:1. Buttons, cards and messages have borders in high contrast modes, animations end at once for people who ask their system for less motion, and at a zoom of 400 percent no page scrolls sideways

**Under the hood**

- A FastAPI REST API where every `/api` route is guarded by a dependency that validates the caller's Supabase JWT via `HTTPBearer`, and answers 503 rather than 401 when Supabase Auth is down, busy or out of reach
- The `/api` routes run in FastAPI's thread pool, since the Supabase client blocks while it waits for an answer. A slow answer then holds up only its own request. The pool's 40 threads also serve pages and files, so when 40 requests wait for Supabase at once, the next ones wait for a free thread
- The threads share one Supabase client that uses HTTP/1.1, since httpx's HTTP/2 connections are not safe to share between threads. A Supabase request gives up when connecting takes 5 seconds or the answer stalls for 10 seconds
- Writes stay correct when they overlap: saves of one profile run one after the other in each server process, two people can add the same new skill at once, and two likes saved at the same moment still make a match
- A profile save that fails or is cut off loses no skill, since it adds the new skill lists in one request before it removes the old ones in another. At worst a removed skill is still on the list afterwards. Skills are looked up and added many at a time, so saving two full lists of new skills usually takes 6 database requests. When neither list changed, both are left alone
- Request bodies are validated with Pydantic models, and malformed input, unknown users, missing profiles and repeated swipes get a clear 4xx error instead of a server error
- Request bodies have a limit of 256 KiB, and a body over it gets a 413 answer before the sign-in check: before any route runs when the request declares the size, and as soon as the limit is passed when a route reads a body sent in chunks. None of the rest of such a body is kept in memory. Bios can have at most 1,000 characters, messages 2,000 and each skill list 50 skills, and an API request over one of these limits gets a 422 answer that names it. The profile page checks the bio and both skill lists against the same limits
- The swipe queue and the matches list read swipes and matches in pages, so they keep working past the 1,000 rows that Supabase returns for one request by default. Supabase also fails a request with more than 16 KB in its URL and headers, so they never send a long list of user ids: the queue leaves out the people you have swiped on itself, and the matches list asks for profiles and last messages 200 at a time
- Each skill has a `match_name` next to its name, in small letters and with single spaces, which PostgreSQL fills in. The swipe queue compares those, and every list shows the capitals that its owner wrote. A list takes a skill once, whatever its spelling, and the API saves names without extra spaces
- `GET /api/skills?search=gui&kind=learn` returns up to 20 skills from other people's lists that fit the text, each with its `name` and the number of `teachers` and `learners`. `kind` is the list that the skill is for, `teach` or `learn`. The skill with that name comes first, then names that start with the text, then names with a later word that starts with it and then, from three characters on, names that have it inside a word. In each of these groups skills to learn are sorted by their teachers and skills to teach by their learners. All spellings of a skill count as one, and the one in most lists is shown. The `suggest_skills` function in the database finds them, and only the API may run it
- `GET /api/matches` returns `usernames`, newest match first, and `matches`, most recent conversation first. Each entry of `matches` has the `username`, `matched_at` and `last_message`, which is null before the two have written and left out on a database that has not been upgraded yet. Otherwise it has the message `id`, `sent_at`, `you`, which is 1 for a message the caller sent and 0 for one they received as in `GET /api/chat`, and a `preview`, the text on one line. Text over 100 characters is cut to at most 100 and an ellipsis, at a space when that keeps at least 50. Each match keeps the id of its newest message in its `last_message_id` column, so the list reads no conversations. Triggers in the database keep it up to date when messages are saved or deleted and when a match is made, with an index on the messages that finds the newest one between two people. The list shows only a message between the two people of the match
- `GET /api/chat` reads a conversation in pages, so it returns all of it even past the 1,000 rows that Supabase returns for one request by default, and with an `after` message id it returns only the messages with a greater id. `POST /api/chat` returns the saved message
- `DELETE /api/matches?username=` ends a match for both people, whichever way round the pair is stored, and answers 404 when the user is unknown or the two are not matched
- `POST /api/reports` saves a report about the user with a given `username`, with a `reason` and optional `details`. It answers 400 for the caller's own username, 404 when the user is unknown, and 409 when the caller has reported this user before. A trigger in the database makes the reporter's swipe on that user a pass and ends a match between them in the same transaction as the report, so a report is never saved without them. It takes the same lock as the match trigger, so a like saved at the same moment cannot match the two either
- Supabase (PostgreSQL) backing auth, profiles, skills, swipes, matches, messages and reports
- A frontend written in plain JavaScript ES modules with no framework, plus a shared `app.js` that provides the authenticated fetch wrapper, toast alerts, inline form errors, initials based avatars and a responsive hamburger navbar
- When the data of the profile, profile setup or matches page cannot be loaded or does not come within 15 seconds, the page says so in place of its content and has a button to try again. The swipe card gets the same button when the next profile cannot be loaded. When a profile save fails or gets no answer in that time, the page says so and keeps what was written for another try. When the session has ended, the login page opens instead
- Long words that people write, such as a link in a bio or a long username, break at the edge of their box, so they do not make a page wider than the screen
- Static pages served directly by FastAPI, including a custom 404 page
- Every answer from the app tells the browser how to keep it. Pages and files carry `Cache-Control: no-cache`, so a browser asks the server before each use of its copy, and a file under `/static` that has not changed gets a short 304 answer without the file. The server tells that a file changed by its modification time and size. So after an update a browser loads the new scripts and styles instead of running a new page with an old script. API answers and `/config` carry `Cache-Control: no-store`, so the profiles and messages in them are never stored
- Every answer from the app also carries security headers. `X-Frame-Options: DENY` and a `Content-Security-Policy` with `frame-ancestors 'none'` keep other sites from showing the pages in a frame, where a page of theirs could hide buttons such as Like, Unmatch or Report under its own content. Recent browsers start a frame from another site signed out, since they keep its storage apart, but older browsers and pages on the same site, such as another subdomain, do not. The policy also has `base-uri 'none'`, `form-action 'self'` and `object-src 'none'`. It does not limit scripts, styles or connections. A policy that does would have to allow supabase-js from esm.sh, the Supabase project and the inline style attributes in the pages. `X-Content-Type-Options: nosniff` lets a browser run a script or apply a stylesheet only when it was sent as one. `Referrer-Policy: strict-origin-when-cross-origin` sends other sites only the app's origin, never paths and queries such as `/chat?username=`, as current browsers do by default and older ones did not

## Security review and remediation

After delivery, I reviewed the application and remediated two security issues:

| Finding | Remediation |
| --- | --- |
| Stored XSS in chat, matches and profile views | Replaced unsafe user-content HTML insertion with explicit text-node rendering. |
| Messaging without a mutual match | Added API-layer authorisation checks instead of relying on interface restrictions. |

This work is a focused review of those behaviours, not a claim that the entire application has been independently audited.

## Tech stack

| Layer    | Tech                                       |
|----------|--------------------------------------------|
| Backend  | Python 3.11+, FastAPI, Uvicorn             |
| Database | Supabase (PostgreSQL)                      |
| Auth     | Supabase Auth (JWT)                        |
| Frontend | HTML, CSS, vanilla JavaScript (ES modules) |
| Tests    | pytest, Playwright, axe-core, PostgreSQL 16 |

## Project structure

```
main.py                 FastAPI entry point, routes and page handlers
schema.sql              database schema for the Supabase project
backend/
  database.py           all Supabase queries and matching logic
frontend/
  templates/            HTML pages
  static/               JavaScript modules, styles and assets
tests/                  API, browser, accessibility and database schema tests
requirements.txt        direct runtime dependencies, pinned
requirements-dev.txt    test dependencies
```

## Setup

**1. Set up the database**

Create a project at [supabase.com](https://supabase.com), open the SQL editor and run the contents of `schema.sql`.

New Supabase projects ask users to confirm their email address before the first login. The link in that email leads to the Site URL in the project's authentication settings, so set it to the address where the app runs, or turn the confirmation off there.

The API reads long lists, such as a user's swipes or a conversation, in pages of 1,000 rows. Keep the Max Rows setting in the project's API settings at its default of 1,000 or higher, or those lists stop after the first page.

Reports that users send are in the `reports` table, which the Table Editor shows. The app has no page for them. This query in the SQL editor lists them newest first, with the usernames:

```sql
select reports.created_at, reporter.username as reporter, reported.username as reported,
       reports.reason, reports.details
from reports
left join profiles as reporter on reporter.id = reports.reporter_id
join profiles as reported on reported.id = reports.reported_id
order by reports.created_at desc;
```

A report stays when the account that sent it is deleted, and then has no reporter. Reports about an account are deleted with it.

To bring a project that was set up with an older `schema.sql` up to date, run the part of `schema.sql` from the "Create a match when a like is reciprocated" heading to the end of the file in the SQL editor. It adds reporting, the last message of each match and the suggestions for skills, finds the last message of every conversation so far and lets skills match whatever their capitals and spaces. It also brings the match trigger up to date, since its lock keeps a like and a report saved at the same moment from matching the two. Until it has run, the matches page shows the names without the last messages, skills match only when their names are exactly the same, and none are suggested.

The same part opens the tables to the role behind the secret key, which the API uses. [Since 2026 Supabase no longer does that by default](https://supabase.com/changelog/45329-breaking-change-tables-not-exposed-to-data-and-graphql-api-automatically) for new tables. In a project made since then with an older `schema.sql`, every page that needs data from the API fails to load it, and the server logs `permission denied for table`.

**2. Configure environment variables**

Copy `.env.example` to `.env` and fill in the values from your Supabase project settings.

```
SUPABASE_URL=
SUPABASE_PUBLISHABLE_KEY=
SUPABASE_SECRET_KEY=
```

**3. Install and run**

You need Python 3.11 or newer.

```bash
git clone https://github.com/can-yazicioglu/SkillSwap.git
cd SkillSwap

python -m venv venv
source venv/bin/activate

pip install -r requirements.txt
uvicorn main:app --reload
```

On Windows, activate the virtual environment with `venv\Scripts\activate` instead.

The app is then available at http://127.0.0.1:8000

## Tests

The tests run the real app against an in-memory stand-in for Supabase, so they need no Supabase project, `.env` file or internet connection. Like Supabase, the stand-in fails a request with more than 16 KB in its URL and headers.

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest
```

- `tests/test_matching.py`, `tests/test_messages.py` and `tests/test_profiles.py` cover the swipe queue and its skill ranking, mutual matches, unmatching and the matches list with the last message of each conversation, including people with hundreds of swipes and matches and a database that has not been upgraded yet, chat access, long conversations, new messages and profiles through the API, also when two saves of one profile overlap or a save fails at any step, how many requests a save and a swipe card make, and the limits on bios, messages and skill lists
- `tests/test_suggestions.py` covers the skill suggestions through the API: which skills fit a text, in which order and with which counts, and that a database that has not been upgraded yet gives none
- `tests/test_reports.py` covers reports through the API: what is saved, that the two users cannot match afterwards, repeated reports, reports that cannot be saved and the limits on what a report can hold
- `tests/test_api.py` covers authentication, also while Supabase Auth is down, the pages, the 404 page, what `/config` shares, the caching and security headers on pages, files and API answers, including 304, 401, 404, 413, 422 and 500 answers, the limit on request bodies, also for a client that never sends the rest of a body, that a request waiting for Supabase holds up no other request or page, and that the Supabase client uses HTTP/1.1, against a local TLS server with a throwaway certificate from the `openssl` command
- `tests/test_browser.py` drives the pages in Chromium: the swipe buttons, the skill fit on the swipe card, the match popup, the matches page with the last message of each conversation, unmatching and reporting, also with the keyboard and on a narrow phone screen, chat with new messages arriving, retries and hidden tabs, the signup and login forms, the profile page with the keyboard, double clicks and failed saves, the skill suggestions with the mouse and the keyboard, while someone types on and without an answer, pages that cannot load and try again, the limits on the profile page and in the chat, error messages, safe display of user content, that another site cannot show a page in a frame and long words that must wrap on a phone and a desktop screen
- `tests/test_accessibility.py` looks at every page, also with its dialogs, toasts and errors, at the size of a phone and of a desktop screen. [axe-core](https://github.com/dequelabs/axe-core) checks the structure and the names of the buttons and fields, and a script measures the contrast of every text and field with the pixels around it, since axe-core cannot judge text on a gradient or the edge of a field. Other tests use the pages with the keyboard alone, such as skipping the menu, swiping, closing the match popup and scrolling a long conversation, and cover what the pages tell screen readers, less motion, a high contrast mode and a zoom of 400 percent. Programs find only some of the problems, so this does not replace trying a change with a screen reader
- `tests/test_schema.py` loads `schema.sql` into PostgreSQL and checks the signup, match, report and message triggers, also with two likes, a like and a report or two messages saved or deleted at the same moment, the upgrade of a project set up with an older `schema.sql`, also when it already has messages, that an ended match stays ended, constraints, cascading deletes, row level security, that it opens every table to the secret key and none to the publishable key, that every spelling of a skill gets the same `match_name`, that PostgreSQL makes the same skill suggestions as the API tests expect, and that a database superuser can run the script twice

The schema test needs `psql` and a PostgreSQL server where it may create a throwaway database. It also adds the roles `anon`, `authenticated` and `service_role`, which every Supabase database has, to the server when they are missing, and leaves them there. It is skipped unless `SKILLSWAP_TEST_POSTGRES=1` is set, with the standard `PG*` variables pointing at the server:

```bash
SKILLSWAP_TEST_POSTGRES=1 PGHOST=localhost PGUSER=postgres PGPASSWORD=postgres python -m pytest tests/test_schema.py
```

GitHub Actions runs every test, including the schema test, on Python 3.11 to 3.14 for every push to main and every pull request.

## Roadmap

- [x] Chat updates while a conversation is open, by checking for new messages every few seconds
- [ ] Push based chat updates, so that new messages arrive without the page checking for them
- [x] Skill based ranking of the swipe queue rather than returning the first available profile
- [x] An environment aware API base URL so the app can be deployed
- [x] Automated tests for the matching logic

## What I worked on

I set up and led this project, organising the site structure and assigning roles across the team. My own implementation work covered the authentication pages and the shared layer used by every page, the navbar, the background and the common styling. After the project was delivered I audited our own codebase and fixed two vulnerabilities I found, a stored XSS across the chat, matches and profile views where user supplied content was inserted with innerHTML, and a missing server side authorisation check that allowed any authenticated user to message someone they had never matched with.

## Team

Contributors include Can Yazıcıoğlu, Henry Li, Isaac Chung, Yusuf Hussein and Shivam Babbar.

## License

Released under the MIT License. See [LICENSE](LICENSE) for details.


## Author and current profile

[Can Yazıcıoğlu](https://canyazicioglu.com) · [Research](https://canyazicioglu.com/research.html) · [LinkedIn](https://www.linkedin.com/in/canyaziciogluln/) · [ORCID](https://orcid.org/0009-0002-5685-7479)
