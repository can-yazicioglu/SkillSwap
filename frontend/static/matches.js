import { readDatabaseTime } from './app.js';
import { loadOrRetry } from './load.js';
import { confirmUnmatch, endMatch, focusUnlessMoved } from './unmatch.js';

const matchContainer = document.getElementById('match-container');
const matchCount = document.getElementById('match-count');
const searchInput = document.getElementById('search-matches');

// How long the typing in the search has to pause before screen readers are told
// how many matches it found
const SEARCH_PAUSE_MS = 500;

// Tells screen readers how an unmatch went and how many matches a search found.
// It is on the page before it says anything, since screen readers can miss a
// status that appears with its text.
const matchStatus = document.createElement('p');
matchStatus.className = 'visually-hidden';
matchStatus.setAttribute('role', 'status');
matchContainer.before(matchStatus);

// The rows on the page, most recent conversation first
const matchItems = [];
// Numbers the elements that describe each row's link
let rowCount = 0;

// Read between a last message and its time in the description of a row's
// link, so that screen readers do not run the two together
const sentLabel = document.createElement('span');
sentLabel.id = 'match-sent-label';
sentLabel.hidden = true;
sentLabel.textContent = ', sent';
matchContainer.after(sentLabel);

// Takes the place of the rows when a search finds none
const noneFound = document.createElement('p');
noneFound.className = 'text-white';
noneFound.textContent = 'No matches found.';
noneFound.hidden = true;
matchContainer.after(noneFound);

// Shows the rows whose username has the search text in it, and how many there
// are, and returns that number
function showMatches() {
    const searchTerm = searchInput.value.toLowerCase();
    let count = 0;
    for (const item of matchItems) {
        const shown = item.dataset.name.toLowerCase().includes(searchTerm);
        item.style.display = shown ? 'flex' : 'none';
        if (shown) count += 1;
    }
    matchCount.textContent = `(${count})`;
    noneFound.hidden = count > 0 || matchItems.length === 0;
    // Screen readers should not come across a list with nothing in it
    matchContainer.hidden = !noneFound.hidden;
    if (matchItems.length === 0) {
        matchContainer.removeAttribute('role');
        matchContainer.innerHTML = '<p class="text-white">No matches for now. Swipe more!</p>';
    }
    return count;
}

let searchPause = null;

function search() {
    const count = showMatches();
    clearTimeout(searchPause);
    searchPause = setTimeout(() => {
        matchStatus.textContent = `${count} ${count === 1 ? 'match' : 'matches'} found`;
    }, SEARCH_PAUSE_MS);
}

// Shows a toast. An error toast is an alert, which screen readers read at
// once, and other news goes to the status for them.
function say(message, type) {
    const announced = type !== 'error';
    if (announced) matchStatus.textContent = message;
    showAlert(message, type, { announced });
}

// Takes the row off the list. If the focus was on it, it goes to the row that
// takes its place, or else the one before it, or else the heading.
function removeMatch(item) {
    const index = matchItems.indexOf(item);
    const hadFocus = item.contains(document.activeElement) || document.activeElement === document.body;
    matchItems.splice(index, 1);
    item.remove();
    showMatches();
    if (!hadFocus) return;
    const shown = matchItems.filter((other) => other.style.display !== 'none');
    const next = shown.find((other) => matchItems.indexOf(other) >= index) ?? shown.at(-1);
    if (next) {
        next.querySelector('.match-username').focus();
    } else {
        const heading = matchCount.closest('h1, h2');
        heading.tabIndex = -1;
        heading.focus();
    }
}

async function unmatch(item, button) {
    const username = item.dataset.name;
    if (!await confirmUnmatch(username)) return;
    button.disabled = true;
    try {
        const message = await endMatch(username);
        removeMatch(item);
        say(message, 'success');
    } catch (error) {
        button.disabled = false;
        focusUnlessMoved(button);
        say(error.message, 'error');
    }
}

// When a message was sent: the time for a message from today, the day and
// month for one from earlier this year, and the full date for older ones. It
// returns null for a message without a time and a time the page cannot read.
function createSentTime(sentAt) {
    const moment = readDatabaseTime(sentAt);
    if (!moment) return null;
    const sent = new Date(moment.time);
    const now = new Date();
    const time = document.createElement('time');
    time.className = 'match-last-time';
    time.dateTime = sent.toISOString();
    time.title = sent.toLocaleString();
    if (sent.toDateString() === now.toDateString()) {
        time.textContent = sent.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } else if (sent.getFullYear() === now.getFullYear()) {
        time.textContent = sent.toLocaleDateString([], { day: 'numeric', month: 'short' });
    } else {
        time.textContent = sent.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' });
    }
    return time;
}

// The line under the name with the last message of the conversation
function createLastMessage(lastMessage) {
    const line = document.createElement('p');
    line.className = 'match-last-message';
    if (lastMessage?.you) {
        const sender = document.createElement('span');
        sender.className = 'match-last-sender';
        sender.textContent = 'You: ';
        line.appendChild(sender);
    }
    const text = document.createElement('span');
    text.className = 'match-last-text';
    if (lastMessage?.preview) {
        // The text sets its own direction, so a message in a right-to-left
        // script cannot reorder the rest of the line, and is cut off at its end
        text.dir = 'auto';
        text.textContent = lastMessage.preview;
    } else {
        // Older versions of the app could save a message without text
        text.classList.add('match-last-note');
        text.textContent = lastMessage ? 'Empty message' : 'No messages yet';
    }
    line.appendChild(text);
    return line;
}

// Each row is built with createElement and textContent so that a username
// or a message can never be interpreted as markup. A match comes from the
// API with its username and, unless the database has not been upgraded yet,
// its last message.
function createMatchItem(match) {
    const username = match.username;
    const item = document.createElement('div');
    item.className = 'match-item';
    item.setAttribute('role', 'listitem');
    item.dataset.name = username;

    const avatar = document.createElement('div');
    avatar.className = 'avatar';
    avatar.setAttribute('aria-hidden', 'true');
    avatar.textContent = username.slice(0, 2);

    const details = document.createElement('div');
    details.className = 'match-item-info';

    const heading = document.createElement('div');
    heading.className = 'match-item-heading';

    // The name is a link, so the chat can also be opened with the keyboard
    const name = document.createElement('a');
    name.className = 'match-username';
    name.href = `/chat?username=${encodeURIComponent(username)}`;
    name.textContent = username;
    heading.appendChild(name);
    details.appendChild(heading);

    if (match.last_message !== undefined) {
        // Screen readers read the last message and its time with the link
        rowCount += 1;
        const described = [];
        const line = createLastMessage(match.last_message);
        line.id = `match-last-message-${rowCount}`;
        described.push(line.id);
        details.appendChild(line);
        const time = match.last_message && createSentTime(match.last_message.sent_at);
        if (time) {
            time.id = `match-last-time-${rowCount}`;
            described.push(sentLabel.id, time.id);
            heading.appendChild(time);
        }
        name.setAttribute('aria-describedby', described.join(' '));
    }

    const unmatchButton = document.createElement('button');
    unmatchButton.type = 'button';
    unmatchButton.className = 'unmatch-btn';
    unmatchButton.textContent = 'Unmatch';
    unmatchButton.setAttribute('aria-label', `Unmatch ${username}`);
    // The second click of a double click can come from one on the dialog,
    // which has closed under the pointer, so it is ignored here and on the row
    unmatchButton.addEventListener('click', (event) => {
        if (event.detail < 2) unmatch(item, unmatchButton);
    });

    item.append(avatar, details, unmatchButton);

    // A click anywhere else on the row opens the chat too
    item.addEventListener('click', (event) => {
        if (event.detail > 1) {
            event.preventDefault();
        } else if (!event.target.closest('a, button')) {
            window.location.href = name.href;
        }
    });
    return item;
}

const matches = await loadOrRetry('/matches', 'Your matches could not be loaded.',
    matchContainer, [matchContainer, matchCount, searchInput]);

if (matches) {
    matchContainer.innerHTML = '';
    matchContainer.setAttribute('role', 'list');
    // An older server sends only the usernames, newest match first
    const list = matches.matches ?? matches.usernames.map((username) => ({ username }));
    for (const match of list) {
        const item = createMatchItem(match);
        matchContainer.appendChild(item);
        matchItems.push(item);
    }
}

searchInput.addEventListener('input', search);
showMatches();
