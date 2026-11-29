import { api, requireLogin } from './app.js';

await requireLogin();

let currentId, currentUsername, matchRequest;
// True until a profile is shown and while a swipe is being saved, so a click
// before the first profile does nothing and a double click saves one swipe
let swiping = true;

const card = document.getElementById("swipe-card");
const avatar = document.getElementById("profile-avatar");
const nameEl = document.getElementById("profile-name");
const bioEl = document.getElementById("profile-bio");
const teachSkillsContainer = document.getElementById("teach-skills");
const learnSkillsContainer = document.getElementById("learn-skills");
const passBtn = document.getElementById("btn-pass");
const likeBtn = document.getElementById("btn-like");
const matchOverlay = document.getElementById("match-overlay");
const matchChatLink = document.getElementById("match-chat-link");
const keepSwipingBtn = document.getElementById("btn-keep-swiping");

function createSkillTag(skill, type) {
  const span = document.createElement("span");
  span.textContent = skill;
  span.className = type === "teach"
    ? "skill-tag skill-tag-teach"
    : "skill-tag skill-tag-learn";
  return span;
}

async function loadProfile() {
  avatar.textContent = "";
  nameEl.textContent = "Loading...";
  bioEl.textContent = "";
  teachSkillsContainer.innerHTML = "";
  learnSkillsContainer.innerHTML = "";

  const profile = await api('/swipe');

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

  profile.teach_skills.forEach((skill) => {
    teachSkillsContainer.appendChild(createSkillTag(skill, "teach"));
  });

  profile.learn_skills.forEach((skill) => {
    learnSkillsContainer.appendChild(createSkillTag(skill, "learn"));
  });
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
// buttons are turned off, since there is no profile on the card to swipe on.
async function showNextProfile() {
  try {
    await loadProfile();
    swiping = false;
  } catch (err) {
    nameEl.textContent = "Could not load a profile";
    passBtn.disabled = true;
    likeBtn.disabled = true;
    showAlert(err.message, 'error');
  }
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

// The like was saved before the popup opened, so this only closes it
function closeMatchPopup() {
  matchOverlay.classList.remove("show");
}

passBtn.addEventListener("click", handlePass);
likeBtn.addEventListener("click", handleLike);
keepSwipingBtn.addEventListener("click", closeMatchPopup);

await showNextProfile();