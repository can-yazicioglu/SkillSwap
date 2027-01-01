import { api } from './app.js';
import { load } from './load.js';
import { ignoreNextSecondClick, reportUser } from './report.js';
import { focusUnlessMoved } from './unmatch.js';

let currentId, currentUsername, matchRequest;
// True until a profile is shown and while a swipe is being saved, so a click
// before the first profile does nothing and a double click saves one swipe
let swiping = true;

const card = document.getElementById("swipe-card");
const avatar = document.getElementById("profile-avatar");
const nameEl = document.getElementById("profile-name");
const bioEl = document.getElementById("profile-bio");
// Missing only when the browser still has an older copy of swipe.html
const fitEl = document.getElementById("profile-fit");
const teachSkillsContainer = document.getElementById("teach-skills");
const learnSkillsContainer = document.getElementById("learn-skills");
const passBtn = document.getElementById("btn-pass");
const likeBtn = document.getElementById("btn-like");
const matchDialog = findMatchDialog();
const matchChatLink = document.getElementById("match-chat-link");
const keepSwipingBtn = document.getElementById("btn-keep-swiping");

// The Report button on the card and a status that tells screen readers how a
// report went and who is on the card next are made here rather than in
// swipe.html, so that an older copy of the page works with this script. The
// status is on the page before it says anything, since screen readers can miss a
// status that appears with its text.
const reportBtn = document.createElement("button");
reportBtn.type = "button";
reportBtn.className = "report-btn";
reportBtn.textContent = "Report";
reportBtn.disabled = true;
card.append(reportBtn);

// Goes on the card when a profile could not be loaded
const retryBtn = document.createElement("button");
retryBtn.type = "button";
retryBtn.className = "btn btn-secondary";
retryBtn.textContent = "Try again";

const swipeStatus = document.createElement("p");
swipeStatus.className = "visually-hidden";
swipeStatus.setAttribute("role", "status");
card.before(swipeStatus);

// The popup that says that a like made a match. In an older copy of swipe.html it
// is not a dialog yet, so its content moves to one.
function findMatchDialog() {
  const popup = document.getElementById("match-overlay");
  if (popup instanceof HTMLDialogElement) return popup;
  const dialog = document.createElement("dialog");
  dialog.id = popup.id;
  dialog.className = "match-popup";
  dialog.setAttribute("aria-label", "It's a Match!");
  dialog.append(...popup.firstElementChild.childNodes);
  popup.replaceWith(dialog);
  return dialog;
}

// shared marks a skill that fits one of yours
function createSkillTag(skill, type, shared) {
  const span = document.createElement("span");
  span.textContent = skill;
  span.className = type === "teach"
    ? "skill-tag skill-tag-teach"
    : "skill-tag skill-tag-learn";
  if (shared) span.classList.add("skill-tag-shared");
  return span;
}

// "Go", "Go and Python", "Go, Python and Rust"
function listText(items) {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

// Says what the person on the card can teach you and wants to learn from you,
// for example "Can teach you Go and Python, and wants to learn Guitar from you"
function describeFit(canTeachYou, wantsToLearnFromYou) {
  const parts = [];
  if (canTeachYou.length) parts.push(`can teach you ${listText(canTeachYou)}`);
  if (wantsToLearnFromYou.length) parts.push(`wants to learn ${listText(wantsToLearnFromYou)} from you`);
  const sentence = parts.join(", and ");
  return sentence.charAt(0).toUpperCase() + sentence.slice(1);
}

function showFit(text) {
  if (!fitEl) return;
  fitEl.textContent = text;
  fitEl.hidden = text === "";
}

async function loadProfile() {
  reportBtn.disabled = true;
  avatar.textContent = "";
  nameEl.textContent = "Loading...";
  bioEl.textContent = "";
  showFit("");
  teachSkillsContainer.innerHTML = "";
  learnSkillsContainer.innerHTML = "";

  const profile = await load('/swipe');

  if (!profile) {
    showNoMoreProfiles();
    return;
  }

  currentId = profile.id;
  currentUsername = profile.username;
  matchRequest = profile.is_match;
  avatar.textContent = profile.username.slice(0, 2);
  nameEl.textContent = profile.username;
  bioEl.textContent = profile.bio;

  const canTeachYou = profile.can_teach_you ?? [];
  const wantsToLearnFromYou = profile.wants_to_learn_from_you ?? [];
  showFit(describeFit(canTeachYou, wantsToLearnFromYou));

  profile.teach_skills.forEach((skill) => {
    teachSkillsContainer.appendChild(createSkillTag(skill, "teach", canTeachYou.includes(skill)));
  });

  profile.learn_skills.forEach((skill) => {
    learnSkillsContainer.appendChild(createSkillTag(skill, "learn", wantsToLearnFromYou.includes(skill)));
  });

  reportBtn.setAttribute("aria-label", `Report ${profile.username}`);
  reportBtn.disabled = false;
  // A failure to load the profile before turned these off
  passBtn.disabled = false;
  likeBtn.disabled = false;
}

function showNoMoreProfiles() {
  // The card takes its name from the heading
  card.innerHTML = `
    <div style="text-align: center;">
      <h2 id="profile-name">No more profiles for now</h2>
      <p>Check back later!</p>
    </div>
  `;
  passBtn.disabled = true;
  likeBtn.disabled = true;
}

// Loads the next profile, after which clicks count again. If loading fails, the
// buttons are turned off, since there is no profile on the card to swipe on,
// and the card gets a button that tries again. matchSeen resolves when the match
// popup closes, if the swipe before this opened it.
async function showNextProfile(matchSeen = null) {
  retryBtn.remove();
  try {
    await loadProfile();
    swiping = false;
  } catch (err) {
    nameEl.textContent = "Could not load a profile";
    passBtn.disabled = true;
    likeBtn.disabled = true;
    nameEl.after(retryBtn);
    // Nothing behind the popup can be read or take the focus
    await matchSeen;
    // The focus can be on a button that is turned off now
    focusUnlessMoved(retryBtn);
    // An error without a status is no answer from the server
    showAlert(err.status ? err.message : 'Check your connection and try again.', 'error');
  }
}

function focusCard() {
  card.tabIndex = -1;
  focusUnlessMoved(card);
}

// After a swipe the focus stays on Like or Pass, so this tells screen readers who
// is on the card now. When nobody is left, these buttons are off and the focus goes
// to the card, which says so. After a failure it is on Try again already.
function announceCard(swipedId) {
  if (likeBtn.disabled) {
    focusCard();
  } else if (currentId !== swipedId) {
    // The same person is on the card again when the swipe could not be saved
    swipeStatus.textContent = [`Next: ${nameEl.textContent}`, fitEl?.textContent].filter(Boolean).join(". ");
  }
}

async function handleRetry() {
  clearAllErrors();
  await showNextProfile();
  // The focus was on the button. Unless it is there again, it goes to the card.
  focusCard();
}

// Saves the swipe and shows the next profile. matchedUsername is set when this
// like completes a match, which is announced once the like has been saved.
async function goToNextProfile(swiped_id, direction, matchedUsername = null) {
  swipeStatus.textContent = "";
  let saved = false;
  try {
    await api('/swipe', 'POST', {
      swiped_id,
      direction
    });
    saved = true;
  } catch (err) {
    showAlert(err.message, 'error');
  }
  const matchSeen = saved && matchedUsername ? showMatch(matchedUsername) : null;
  await showNextProfile(matchSeen);
  // Nothing on the page behind the popup can be read or used until it closes
  await matchSeen;
  announceCard(swiped_id);
}

// Resolves once the user has closed the popup
function showMatch(username) {
  const matchDesc = document.getElementById("match-desc");
  matchDesc.textContent = `You and ${username} can now message each other`;
  matchChatLink.href = `/chat?username=${encodeURIComponent(username)}`;
  // The focus starts on this text, so that screen readers read it. On the first
  // button, an Enter that is still held down from the like would press it.
  matchDesc.tabIndex = -1;
  // The second click of a slow double click on Like comes after the popup has
  // opened and would press the button that is under the pointer then
  ignoreNextSecondClick();
  matchDialog.showModal();
  matchDesc.focus();
  return new Promise((resolve) => {
    matchDialog.addEventListener("close", () => {
      // The focus goes back to Like. When that is off now, the browser can leave it
      // on the popup, where nobody sees it.
      if (matchDialog.contains(document.activeElement)) document.activeElement.blur();
      resolve();
    }, { once: true });
  });
}

function handlePass() {
  if (swiping) return;
  swiping = true;
  card.classList.add("swipe-left");

  setTimeout(() => {
    card.classList.remove("swipe-left");
    goToNextProfile(currentId, "pass");
  }, 300);
}

function handleLike() {
  if (swiping) return;
  swiping = true;
  card.classList.add("swipe-right");

  setTimeout(() => {
    card.classList.remove("swipe-right");
    goToNextProfile(currentId, "like", matchRequest ? currentUsername : null);
  }, 300);
}

// The like was saved before the popup opened, so this only closes it. The
// second click of a double click on Keep swiping would land on Like or Pass.
function closeMatchPopup() {
  ignoreNextSecondClick();
  matchDialog.close();
}

// Asks why the user reports the person on the card and sends the report. The
// server saves it as a pass too, so the card then shows the next profile.
async function handleReport(event) {
  // The second click of a double click can come from one on the dialog,
  // which has closed under the pointer
  if (event.detail > 1 || swiping) return;
  swiping = true;
  const outcome = await reportUser(currentUsername, "You will not see them in Swipe again.");
  if (!outcome) {
    swiping = false;
    return;
  }
  const message = `${outcome} You will not see them in Swipe again.`;
  swipeStatus.textContent = message;
  showAlert(message, "success", { announced: true });
  await showNextProfile();
  // The focus goes back to the button, which now reports the next person. When
  // nobody is left, the button went with the card's content.
  if (!reportBtn.isConnected) focusCard();
  else if (!reportBtn.disabled) focusUnlessMoved(reportBtn);
}

passBtn.addEventListener("click", handlePass);
likeBtn.addEventListener("click", handleLike);
keepSwipingBtn.addEventListener("click", closeMatchPopup);
reportBtn.addEventListener("click", handleReport);
retryBtn.addEventListener("click", handleRetry);

await showNextProfile();