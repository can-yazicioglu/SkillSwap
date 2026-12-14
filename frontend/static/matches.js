import { api, requireLogin } from './app.js';
import { confirmUnmatch, endMatch, focusUnlessMoved } from './unmatch.js';

await requireLogin();

const matchContainer = document.getElementById('match-container');
const matchCount = document.getElementById('match-count');
const searchInput = document.getElementById('search-matches');

// Tells screen readers how an unmatch went. It is on the page before it says
// anything, since screen readers can miss a status that appears with its text.
const matchStatus = document.createElement('p');
matchStatus.className = 'visually-hidden';
matchStatus.setAttribute('role', 'status');
matchContainer.before(matchStatus);

// The rows on the page, newest match first
const matchItems = [];

// Shows the rows whose username has the search text in it, and how many there are
function showMatches() {
    const searchTerm = searchInput.value.toLowerCase();
    let count = 0;
    for (const item of matchItems) {
        const shown = item.dataset.name.toLowerCase().includes(searchTerm);
        item.style.display = shown ? 'flex' : 'none';
        if (shown) count += 1;
    }
    matchCount.textContent = `(${count})`;
    if (matchItems.length === 0) {
        matchContainer.innerHTML = '<p class="text-white">No matches for now. Swipe more!</p>';
    }
}

// Shows a toast. An error toast is an alert, which screen readers read at
// once, and other news goes to the status for them.
function say(message, type) {
    if (type !== 'error') {
        matchStatus.textContent = message;
    }
    showAlert(message, type);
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
        const heading = matchCount.closest('h2');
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

// Each row is built with createElement and textContent so that a username
// can never be interpreted as markup.
function createMatchItem(username) {
    const item = document.createElement('div');
    item.className = 'match-item';
    item.dataset.name = username;

    const avatar = document.createElement('div');
    avatar.className = 'avatar';
    avatar.setAttribute('aria-hidden', 'true');
    avatar.textContent = username.slice(0, 2);

    const details = document.createElement('div');
    details.style.flex = '1';

    // The name is a link, so the chat can also be opened with the keyboard
    const name = document.createElement('a');
    name.className = 'match-username';
    name.href = `/chat?username=${encodeURIComponent(username)}`;
    name.textContent = username;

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

    details.appendChild(name);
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

const matches = await api('/matches');

if (matches) {
    matchContainer.innerHTML = '';
    for (const username of matches.usernames) {
        const item = createMatchItem(username);
        matchContainer.appendChild(item);
        matchItems.push(item);
    }
}

searchInput.addEventListener('input', showMatches);
showMatches();
