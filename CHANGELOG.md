# Changelog

## Unreleased

### Added

- Automated tests. API tests run the app against an in-memory stand-in for Supabase and cover the swipe queue, matching, chat and profiles. Browser tests drive the pages in Chromium, and schema tests run `schema.sql` on PostgreSQL (version 16 in CI).
- A GitHub Actions workflow that runs every test on Python 3.11 to 3.14.
- `requirements-dev.txt` for the test tools. `requirements.txt` now pins the direct dependencies to exact versions, which need Python 3.11 or newer.
- The swipe queue ranks people by how well their skills fit yours, instead of showing whoever comes first. Two-way swaps come first: people who teach a skill you want to learn and want to learn a skill you teach. Then come people with more fitting skills, counting both what they can teach you and what they want to learn from you, and for equal counts whoever can teach you more. Everyone else follows in the order of their user ids. Skills match when their names are exactly the same, and blank names that older versions saved never match.
- The swipe card says what the person can teach you and what they want to learn from you, and highlights those skills. `GET /api/swipe` returns them in two new fields, `can_teach_you` and `wants_to_learn_from_you`.
- The chat checks for new messages every three seconds while it is open, so replies appear without reloading the page. It stops checking while the tab is hidden and checks at once when the tab is shown again or the connection returns. When the server cannot be reached or gives no answer within 15 seconds, the chat says so under the messages and waits longer between tries, up to a minute. `GET /api/chat` takes a new optional `after` parameter, a message id, and then returns only messages with a greater id.
- `POST /api/chat` returns the saved message in a new `message` field, in the same form as `GET /api/chat` returns messages.
- The chat says when a conversation has no messages yet, and why it cannot be used when the other user is not found or the session has ended.
- Unmatching. The matches page and the chat have an Unmatch button, which asks for confirmation in a dialog. The match then ends for both people and their chat closes for both. Both have already swiped on each other, so neither appears in the other's swipe queue again and they cannot match again. Their messages stay in the database, but neither can read them. A chat that is open on the other side stops at its next check and says why. The new `DELETE /api/matches?username=` route ends a match, and answers 404 when the user is unknown or the two are not matched.

### Changed

- Skill names can have at most 100 characters, and the profile page stops at that length.
- Screen readers read form errors with their fields on the signup and login pages, and fields with an error are marked as invalid. After a failed signup the focus goes to the username field when the name is taken and otherwise back to the button. The notice about confirming the email address takes the focus, so screen readers read it.
- Screen readers read new chat messages as they arrive, and the chat's back link, message field and heading have names. After a click on Send the focus goes back to the message field.
- Sending a message no longer shows a "Message sent!" toast, since the message appears in the conversation at once, with the time the server saved it.
- When Supabase Auth is down, busy or cannot be reached, `/api` routes answer 503 with "Sign-in could not be checked. Try again in a moment." instead of 401 "Not authenticated", since the token may well be good. Tokens that Supabase Auth refuses still get 401.
- The server talks to Supabase over HTTP/1.1 instead of HTTP/2, since the `/api` routes now share one Supabase client between threads and httpx's HTTP/2 connections are not safe for that. A Supabase request gives up when connecting takes 5 seconds or the answer stalls for 10 seconds. Before, Supabase Auth requests gave up after 5 seconds and database requests could wait 2 minutes. `requirements.txt` now also pins httpx, which the app uses directly.
- The matches page lists the newest match first. Before, it had no set order.
- On the matches page each name is a link to the chat, so the chat can also be opened with the keyboard, and screen readers no longer read the two letters in the avatar before each name.
- Error toasts have the alert role, so screen readers read them as soon as they appear, on every page.
- Bios can have at most 1,000 characters, messages 2,000 and each skill list 50 skills. The API answers a request over one of these limits with a 422 response that names it. The profile page says next to the bio when it is too long and by how much, and says so when a 51st skill is added. Profiles and messages saved before still load, and a profile over a limit saves again once it is within them.
- Request bodies can be at most 256 KiB. A request that declares a larger body gets a 413 response before any route runs, and a route that reads a body sent in chunks answers 413 once it passes the limit. The pages show this as "This is too long to send. Shorten it and try again."

### Fixed

- From about 400 swipes on, the swipe page could not load the next profile. The API sent the id of everyone the user had swiped on in the URL of its Supabase requests, and Supabase fails a request with more than 16 KB in its URL and headers. The queue now leaves those people out itself and reads swipes in pages, so it keeps working past the 1,000 rows that Supabase returns for one request by default.
- The matches page failed in the same way from about 400 matches. It now reads matches in pages and the matched profiles 200 at a time. A match saved without a partner, which the schema allows, no longer breaks the list, and the list leaves out a self-match, which older versions made when someone liked their own profile.
- Every `/api` route waited for Supabase on the server's event loop, so while one request waited for an answer, every other request, page and file waited too. The routes now run in FastAPI's thread pool. In a local test where 20 clients checked a chat back to back and Supabase took 50 ms per request, the server answered about 77 chat checks a second instead of 4.8, and the login page loaded in a median of 9 ms instead of about 14 seconds. In Chromium the chat page showed its messages after about half a second instead of two minutes. As before, two saves of one profile in the same server process run one after the other and cannot mix up the skill lists.
- Two people who liked each other at the same moment could end up without a match, since each like looked for the other before the other was saved. The match trigger now makes the second like wait for the first. To fix an existing project, run the `create or replace function public.handle_new_swipe()` statement from `schema.sql` in the SQL editor.
- When two people added the same new skill at the same moment, one of their profile saves failed with a server error. It now uses the skill that the other save added.
- A conversation with more than 1,000 messages never showed its newest ones, since Supabase returns at most 1,000 rows for one request by default. The API now reads a conversation in pages.
- A quick double Enter or double click on Send sent a message twice.
- When a session had expired and could not be renewed because Supabase Auth was out of reach, for example while offline, the next API request sent the user to the login page. It now fails like any request without a connection, and a later try can renew the session.
- The chat kept showing "Loading..." when the conversation could not be loaded, and failed with an error when opened without a username. A message that could not be sent for lack of a connection showed "Failed to fetch", and now asks to check the connection.
- Signing up with a username that someone already had failed with "Database error saving new user". The signup form now says that the name is taken and asks for another one.
- When Supabase asks new users to confirm their email address, as new projects do, the signup page said "Account created!" and went on to profile setup, which sent the user to the login page without saying why. The page now asks them to confirm their address and then log in.
- A double click on Create Account sent the signup twice.
- A link from a user to no skill, which the schema allows, made that user's profile and swipe card fail with a server error. Such links are now left out.
- After a match, Keep Swiping sent an empty swipe and showed an error, and Send a Message opened the chat page without the matched user, so it could not load.
- The match popup opened before the like was saved, so a like that failed could still announce a match.
- A double click on Like or Pass sent the swipe twice, and the second one showed an error. A click before the first profile appeared sent a swipe without a user.
- A swipe saved without a user, which the old API allowed, broke the swipe queue for that user. The queue now ignores such swipes.
- When the next profile could not be loaded, the card kept showing "Loading..." with no message. It now shows the error.
- A like sent after the session had ended could open the match popup while the page went to the login page.
- Unknown usernames, swipes on unknown users, repeated swipes and accounts without a profile caused a server error. They now get a 404 or 409 response with a clear message.
- The API saved malformed requests: a swipe without a user, a skill list sent as one string, which was saved letter by letter, and an empty message. A swipe without a direction, text with a NUL character, a skill name too long for the database index and NaN in a request body caused a server error. All of these now get a 422 response.
- A user could swipe on themselves through the API and match with themselves.
- Skill names are trimmed, and blank or repeated ones are dropped.
- Unknown pages showed a JSON error instead of the custom 404 page.
- The signup form showed the error for a short username under the password field and submitted anyway.
- Some API errors were shown as "[object Object]" or as a JSON parsing error.
- The app only started when run from the repository folder.
- The server read a request body of any size into memory before it checked anything, the sign-in included. In a local test a 100 MB body without a token raised the server's peak memory from 67 MB to 354 MB before it got a 401 response, and a client that announced a 50 MB body without sending it kept the server waiting. A body over the limit is now refused at once when its declared size shows it, and after 256 KiB when it comes in chunks. In the same test the peak memory now stays at 68 MB.
- A profile save with tens of thousands of skill names held up the whole server. Checking the names for repeats took time that grew with the square of their number, about 6 seconds for 40,000 names, and every other request and page waited meanwhile. The save then went on to make at least two database requests for each name. Repeated names are now found at once, and a list stops at 50 skills.
- Long words, such as links, in bios, skill names and usernames made pages wider than the screen, and in chat messages and notices they ran out of their boxes. A 300 character link in a bio made the profile and swipe pages about 2,700 pixels wide on a 390 pixel phone screen. Such words now break at the edge of their box.
