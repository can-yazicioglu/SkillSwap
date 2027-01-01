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
const matchOverlay = document.getElementById("match-overlay");
const matchChatLink = document.getElementById("match-chat-link");
const keepSwipingBtn = document.getElementById("btn-keep-swiping");

// The Report button on the card and a status that tells screen readers how a
// report went are made here rather than in swipe.html, so that an older copy
// of the page works with this script. The status is on the page before it
// says anything, since screen readers can miss a status that appears with its
// text.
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
  card.innerHTML = `
    <div style="text-align: center;">
      <h2>No more profiles for now</h2>
      <p>Check back later!</p>
    </div>
  `;
  passBtn.disabled = true;
  likeBtn.disabled = true;
}

// Loads the next profile, after which clicks count again. If loading fails, the
// buttons are turned off, since there is no profile on the card to swipe on,
// and the card gets a button that tries again.
async function showNextProfile() {
  retryBtn.remove();
  try {
    await loadProfile();
    swiping = false;
  } catch (err) {
    nameEl.textContent = "Could not load a profile";
    passBtn.disabled = true;
    likeBtn.disabled = true;
    nameEl.after(retryBtn);
    // The focus can be on a button that is turned off now. The match popup
    // covers the card, so it must not go there while that is open.
    if (!matchOverlay.classList.contains("show")) focusUnlessMoved(retryBtn);
    // An error without a status is no answer from the server
    showAlert(err.status ? err.message : 'Check your connection and try again.', 'error');
  }
}

async function handleRetry() {
  await showNextProfile();
  // The focus was on the button. Unless it is there again, it goes to the card.
  card.tabIndex = -1;
  focusUnlessMoved(card);
}

// Saves the swipe and shows the next profile. matchedUsername is set when this
// like completes a match, which is announced once the like has been saved.
async function goToNextProfile(swiped_id, direction, matchedUsername = null) {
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
  if (saved && matchedUsername) showMatch(matchedUsername);
  await showNextProfile();
}

function showMatch(username) {
  const matchDesc = document.getElementById("match-desc");
  matchDesc.textContent = `You and ${username} can now message each other`;
  matchChatLink.href = `/chat?username=${encodeURIComponent(username)}`;
  matchOverlay.classList.add("show");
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
  matchOverlay.classList.remove("show");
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
  // The focus goes back to the button, which now reports the next person
  if (reportBtn.isConnected && !reportBtn.disabled) focusUnlessMoved(reportBtn);
}

passBtn.addEventListener("click", handlePass);
likeBtn.addEventListener("click", handleLike);
keepSwipingBtn.addEventListener("click", closeMatchPopup);
reportBtn.addEventListener("click", handleReport);
retryBtn.addEventListener("click", handleRetry);

await showNextProfile();