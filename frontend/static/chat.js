import { api, readDatabaseTime, requireLogin } from './app.js';
import { inTime } from './load.js';
import { reportUser } from './report.js';
import { confirmUnmatch, endMatch, focusUnlessMoved } from './unmatch.js';

// When this fails or takes too long, the chat still opens and tries again. That
// can take a minute to work, or a new page, see load.js.
const loginChecked = await inTime(requireLogin).then(() => true, () => false);

const params = new URLSearchParams(window.location.search);
const otherUsername = params.get('username');

const chatAvatar = document.getElementById('chat-avatar');
const chatUsername = document.getElementById('chat-username');
const messageList = document.getElementById('message-list');
const messageInput = document.getElementById('message-input');
const sendButton = document.getElementById('send-btn');

// The position keeps the hidden name of the sender in the bubble. Without it, the
// page would become as long as the whole conversation.
const RECEIVED_STYLE = 'position: relative; align-self: flex-start; max-width: 70%; background: #f3f4f6; padding: 0.75rem; border-radius: 15px; border-bottom-left-radius: 5px;';
const SENT_STYLE = 'position: relative; align-self: flex-end; max-width: 70%; background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 0.75rem; border-radius: 15px; border-bottom-right-radius: 5px;';

// While the page is shown it checks for new messages this often. After a failed
// check it waits twice as long each time, up to MAX_RETRY_DELAY_MS.
const POLL_INTERVAL_MS = 3000;
const MAX_RETRY_DELAY_MS = 60000;
// The database numbers a message when it starts saving it, so when two are
// saved at once, the one with the higher number can appear first. A check
// therefore asks for every message numbered above the highest settled one,
// and messages that are shown already are skipped. Saving a message takes far
// less time than this window, and the database sets the time a message was
// sent when it saves it, as the API has it do. So a message is settled once
// - it was sent at least this long before the newest message a check brought,
//   which shows that the database had saved every message numbered before it
//   by the time of that check, or
// - a check that worked was sent at least this long after the page showed it.
// Only checks count, since each one brings every message that is new to it.
const RECHECK_WINDOW_MS = 60000;
// A check that gets no answer in this time is given up and tried again. The
// server reads a long conversation in several requests to the database, and
// the first rule above needs them close together, so this must stay well
// below RECHECK_WINDOW_MS.
const CHECK_TIMEOUT_MS = 15000;
// Errors that the same request would get again: the session ended, the
// conversation is not open to this user, or the other user is gone
const CONVERSATION_CLOSED = [401, 403, 404];

// The messages on the page by id, with their place in the order and the time
// the page first showed them
const shown = new Map();
// The newest time a message that a check brought was sent at, and the time the
// last check that worked was sent, see RECHECK_WINDOW_MS
let newestChecked = -Infinity;
let lastCheckSent = -Infinity;
let loaded = false;
let stopped = false;
let checking = false;
let sending = false;
let reporting = false;
let reported = false;
let failures = 0;
let timer = null;

// The note in the message list, the status line and the Report and Unmatch
// buttons are made here rather than in chat.html, so that an older copy of the
// page works with this script.
const notice = document.createElement('p');
notice.className = 'chat-notice';
notice.textContent = 'Loading messages...';
messageList.append(notice);

const statusLine = document.createElement('p');
statusLine.id = 'chat-status';
statusLine.className = 'chat-status';
statusLine.setAttribute('role', 'status');
messageList.after(statusLine);

const chatHeader = chatAvatar.parentElement;
const backLink = chatHeader.querySelector('a[href="/matches"]');
const chatActions = document.createElement('div');
chatActions.className = 'chat-actions';
// Report waits for the first answer from the server, which tells whether the
// two are matched, and so what a report changes
const reportButton = document.createElement('button');
reportButton.type = 'button';
reportButton.className = 'report-btn';
reportButton.textContent = 'Report';
reportButton.disabled = true;
const unmatchButton = document.createElement('button');
unmatchButton.type = 'button';
unmatchButton.className = 'unmatch-btn';
unmatchButton.textContent = 'Unmatch';
chatActions.append(reportButton, unmatchButton);
chatHeader.append(chatActions);

chatAvatar.textContent = otherUsername ? otherUsername.slice(0, 2) : '';
chatUsername.textContent = otherUsername || 'Chat';

// Builds a message bubble with textContent so that message bodies are always
// rendered as plain text and never parsed as HTML.
function createMessageBubble(content, timeString, isMine) {
    const messageDiv = document.createElement('div');
    messageDiv.className = isMine ? 'message-sent' : 'message-received';
    messageDiv.style.cssText = isMine ? SENT_STYLE : RECEIVED_STYLE;

    // The side and the colour of a bubble show who wrote the message. This says
    // it to screen readers.
    const senderSpan = document.createElement('span');
    senderSpan.className = 'visually-hidden';
    senderSpan.textContent = isMine ? 'You said: ' : `${otherUsername} said: `;

    const contentDiv = document.createElement('div');
    contentDiv.textContent = content;

    const timeDiv = document.createElement('div');
    timeDiv.style.cssText = 'font-size: 0.7rem; opacity: 0.8; margin-top: 0.25rem;';
    timeDiv.textContent = timeString;

    messageDiv.append(senderSpan, contentDiv, timeDiv);
    return messageDiv;
}

// Where a message goes in the order the server sends messages in: by the time
// they were sent, to the microsecond as the database keeps it, then by id.
// -infinity comes first, then the times the page can read, then the others,
// such as infinity, and messages without a time last. time is in milliseconds
// and NaN unless the page can read it.
function sentOrder(message) {
    const sentAt = message.sent_at;
    if (sentAt === null || sentAt === undefined) return { rank: 3, time: NaN, micros: 0 };
    if (sentAt === '-infinity') return { rank: 0, time: NaN, micros: 0 };
    const moment = readDatabaseTime(sentAt);
    return moment ? { rank: 1, ...moment } : { rank: 2, time: NaN, micros: 0 };
}

function comesBefore(a, b) {
    if (a.rank !== b.rank) return a.rank < b.rank;
    if (a.rank === 1 && a.time !== b.time) return a.time < b.time;
    if (a.rank === 1 && a.micros !== b.micros) return a.micros < b.micros;
    return a.id < b.id;
}

function formatTime(time) {
    if (Number.isNaN(time)) return '';
    return new Date(time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function placeBubble(entry, bubble) {
    // New messages usually go last, so the search starts at the end
    let next = null;
    for (let node = messageList.lastElementChild; node; node = node.previousElementSibling) {
        const other = shown.get(Number(node.dataset.id));
        if (other === undefined) continue;
        if (comesBefore(other, entry)) break;
        next = node;
    }
    messageList.insertBefore(bubble, next);
}

// Adds the messages that are not shown yet, each in its place. The list
// scrolls down to them when asked to, or when it was at the bottom already.
function showMessages(messages, scrollDown) {
    const atBottom = messageList.scrollHeight - messageList.scrollTop - messageList.clientHeight < 40;
    const seenAt = performance.now();
    let added = false;
    for (const message of messages) {
        if (shown.has(message.id)) continue;
        const entry = { id: message.id, ...sentOrder(message), seenAt };
        shown.set(message.id, entry);
        const bubble = createMessageBubble(message.content, formatTime(entry.time), message.you !== 0);
        bubble.dataset.id = message.id;
        placeBubble(entry, bubble);
        added = true;
    }
    if (!added) return;
    notice.remove();
    if (scrollDown || atBottom) {
        messageList.scrollTop = messageList.scrollHeight;
    }
}

// The id at and below which no new message can still appear, see RECHECK_WINDOW_MS
function settledId() {
    let settled = 0;
    for (const entry of shown.values()) {
        const isSettled = entry.time <= newestChecked - RECHECK_WINDOW_MS
            || lastCheckSent - entry.seenAt >= RECHECK_WINDOW_MS;
        if (isSettled && entry.id > settled) settled = entry.id;
    }
    return settled;
}

function setStatus(text, isError = false) {
    statusLine.textContent = text;
    statusLine.classList.toggle('chat-status-error', isError);
}

// Waits before the next check. A hidden page does not check, and checks as
// soon as it is shown again.
function schedule(delay) {
    clearTimeout(timer);
    timer = null;
    if (!stopped && !document.hidden) {
        timer = setTimeout(check, delay);
    }
}

function checkNow() {
    if (stopped || checking || document.hidden) return;
    clearTimeout(timer);
    check();
}

// Says that the messages could not be loaded, and waits before the next check
function retryLater() {
    failures += 1;
    const delay = Math.min(POLL_INTERVAL_MS * 2 ** failures, MAX_RETRY_DELAY_MS);
    const problem = loaded ? 'New messages could not be loaded.' : 'Messages could not be loaded.';
    setStatus(`${problem} Trying again in ${delay / 1000} seconds.`);
    schedule(delay);
}

// Loads the conversation the first time, and after that the messages that are new
async function check() {
    timer = null;
    checking = true;
    const checkSentAt = performance.now();
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), CHECK_TIMEOUT_MS);
    try {
        const path = `/chat?username=${encodeURIComponent(otherUsername)}&after=${settledId()}`;
        const messages = await api(path, 'GET', null, { signal: controller.signal });
        if (stopped) return;
        failures = 0;
        lastCheckSent = checkSentAt;
        for (const message of messages) {
            const { time } = sentOrder(message);
            if (time > newestChecked) newestChecked = time;
        }
        setStatus('');
        showMessages(messages, !loaded);
        if (!loaded) {
            loaded = true;
            reportButton.disabled = false;
            if (shown.size === 0) notice.textContent = 'No messages yet. Say hello!';
            // Screen readers read each message added from now on, but not the
            // whole conversation on the first load
            messageList.setAttribute('role', 'log');
            messageList.setAttribute('aria-label', `Messages with ${otherUsername}`);
            // Not every browser lets the keyboard scroll a list without this
            messageList.tabIndex = 0;
        }
        schedule(POLL_INTERVAL_MS);
    } catch (error) {
        if (stopped) return;
        // A refusal would come again, for example for a closed conversation or
        // a username the server cannot read. Timeouts, rate limits and server
        // errors can pass.
        if (error.status >= 400 && error.status < 500 && error.status !== 408 && error.status !== 429) {
            stop(error.message, { canReport: error.status === 403 });
            return;
        }
        retryLater();
    } finally {
        clearTimeout(timeout);
        checking = false;
    }
}

// Stops checking and sending, and says why. Once the chat has stopped there is
// no match left to end, so the Unmatch button goes. The Report button stays
// when the other user can still be reported, as when the conversation closed
// because the match ended. The user can then report what they were sent.
function stop(reason, { isError = true, canReport = false } = {}) {
    stopped = true;
    clearTimeout(timer);
    timer = null;
    notice.remove();
    setStatus(reason, isError);
    messageInput.disabled = true;
    sendButton.disabled = true;
    const removed = canReport ? [unmatchButton] : [unmatchButton, reportButton];
    if (removed.some((button) => button.contains(document.activeElement))) {
        backLink?.focus();
    }
    for (const button of removed) {
        button.remove();
    }
    if (canReport) reportButton.disabled = false;
}

async function unmatch(event) {
    // The second click of a double click can come from one on the dialog,
    // which has closed under the pointer
    if (event.detail > 1) return;
    const confirmed = await confirmUnmatch(otherUsername);
    // The chat can stop while the dialog is open, when the other user
    // unmatched first. The status says so, and the button is gone.
    if (stopped) {
        if (backLink) focusUnlessMoved(backLink);
        return;
    }
    if (!confirmed) return;
    unmatchButton.disabled = true;
    try {
        const ended = await endMatch(otherUsername);
        // A report sent while the unmatch was on its way has ended the match
        // too, and its status says that the report was sent
        if (!reported) stop(ended, { isError: false, canReport: true });
    } catch (error) {
        // Unless the chat stopped while the unmatch was on its way, which its status says already
        if (!stopped) {
            unmatchButton.disabled = false;
            focusUnlessMoved(unmatchButton);
            showAlert(error.message, 'error');
            return;
        }
    }
    // The button is gone and the message field is off
    if (backLink) focusUnlessMoved(backLink);
}

async function report(event) {
    // The second click of a double click can come from one on the dialog,
    // which has closed under the pointer. A report can also still be on its
    // way after the browser closed its dialog.
    if (event.detail > 1 || reporting) return;
    reporting = true;
    // As far as the page knows, the two are matched while the chat runs
    const matched = !stopped;
    const outcome = await reportUser(otherUsername, matched
        ? 'Your match ends, and you will not see each other in Swipe again.'
        : 'You will not see them in Swipe again.');
    reporting = false;
    if (outcome) {
        reported = true;
        stop(matched ? `${outcome} Your match has ended.` : outcome, { isError: false });
    }
    // The chat can stop while the dialog is open, for example when the other
    // user unmatched first, and the button can be gone then
    if (!reportButton.isConnected && backLink) focusUnlessMoved(backLink);
}

async function sendMessage() {
    const messageText = messageInput.value.trim();

    // A second Enter or click while a message is on its way does not send it again
    if (sending || stopped || messageText === '') {
        return;
    }

    sending = true;
    sendButton.disabled = true;
    try {
        const result = await api('/chat', 'POST', {
            receiver_username: otherUsername,
            content: messageText
        });
        // Text typed while the message was on its way stays in the input
        if (messageInput.value.trim() === messageText) {
            messageInput.value = '';
        }
        if (result && result.message) {
            showMessages([result.message], true);
        }
    } catch (err) {
        if (CONVERSATION_CLOSED.includes(err.status)) {
            // A chat that has stopped already keeps its reason, such as an unmatch
            if (!stopped) stop(err.message, { canReport: err.status === 403 });
        } else {
            showAlert(err.status ? err.message : 'The message could not be sent. Check your connection and try again.', 'error');
        }
    } finally {
        sending = false;
        if (!stopped) {
            sendButton.disabled = false;
        }
    }

    // A disabled button loses the focus, so typing goes on in the input
    if (!stopped && (document.activeElement === sendButton || document.activeElement === document.body)) {
        messageInput.focus();
    }
}

if (!otherUsername) {
    stop('Choose someone to chat with from your matches.');
} else {
    sendButton.addEventListener('click', sendMessage);
    reportButton.setAttribute('aria-label', `Report ${otherUsername}`);
    reportButton.addEventListener('click', report);
    unmatchButton.setAttribute('aria-label', `Unmatch ${otherUsername}`);
    unmatchButton.addEventListener('click', unmatch);

    messageInput.addEventListener('keypress', function (e) {
        if (e.key === 'Enter') {
            e.preventDefault();
            sendMessage();
        }
    });

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            clearTimeout(timer);
            timer = null;
        } else {
            checkNow();
        }
    });
    window.addEventListener('online', checkNow);

    // A check that cannot tell who is logged in fails too
    if (loginChecked) check();
    else retryLater();
}
