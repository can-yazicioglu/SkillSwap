import { api } from './app.js';
import { inTime, loadOrRetry } from './load.js';
import { suggestSkills } from './skill-suggestions.js';

// The most characters a bio can have and the most skills a list can have.
// The server refuses more too.
const MAX_BIO_LENGTH = 1000;
const MAX_SKILLS = 50;
// How soon a second click can follow the first one of a double click. This is what
// Windows allows unless someone has changed it.
const DOUBLE_CLICK_MS = 500;

const card = document.querySelector('.page-container > .card');
const bioInput = document.getElementById('bio');
const saveButton = document.getElementById('save-btn');
const saveLabel = saveButton.textContent;

// Tells screen readers which skill was added or removed. It is on the page
// before it says anything, since screen readers can miss a status that appears
// with its text.
const skillStatus = document.createElement('p');
skillStatus.className = 'visually-hidden';
skillStatus.setAttribute('role', 'status');
card.before(skillStatus);

// The same for every way to write a skill that differs only in capitals and
// spaces. For the server those are one skill, so a list has each of them once.
function matchName(skill) {
  return skill.trim().replace(/\s+/g, ' ').toLowerCase();
}

// One of the two skill lists: its skills, shown as tags, and the field and the
// Add button for the next one. type is "teach" or "learn".
function createSkillList(type) {
  const input = document.getElementById(`${type}-skill-input`);
  const addButton = document.getElementById(`add-${type}-btn`);
  const container = document.getElementById(`${type}-skills-container`);
  let skills = [];
  // When a click last took a skill off the list, on the clock of the events
  let removedAt = -Infinity;

  function createTag(skill) {
    const tag = document.createElement('span');
    tag.className = `skill-tag skill-tag-${type}`;
    tag.textContent = `${skill} `;

    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'tag-remove';
    button.dataset.skill = skill;
    button.textContent = '×';
    button.setAttribute('aria-label', `Remove ${skill}`);
    // The next skill can take the place of a removed one, where the second click
    // of a double click would remove it as well. A key that presses the button
    // sends a click with a detail of 0.
    button.addEventListener('click', (event) => {
      if (event.detail > 0 && event.timeStamp - removedAt < DOUBLE_CLICK_MS) return;
      removedAt = event.timeStamp;
      remove(skill);
    });

    tag.append(button);
    return tag;
  }

  function show(newSkills) {
    skills = newSkills;
    container.replaceChildren(...skills.map(createTag));
  }

  // The focus goes to the tag that takes the place of the removed one, or else
  // to the last one, or to the Add button when there is none left
  function remove(skill) {
    const index = skills.indexOf(skill);
    show(skills.filter((other) => other !== skill));
    skillStatus.textContent = `${skill} removed`;
    const buttons = container.querySelectorAll('button');
    (buttons[index] ?? buttons[buttons.length - 1] ?? addButton).focus();
  }

  // The skill in the list that is the same as this one, as it is written in the
  // list, or undefined. An empty field is no skill, not even next to a blank
  // name that an older version saved.
  function findListed(skill) {
    const name = matchName(skill);
    return name ? skills.find((listed) => matchName(listed) === name) : undefined;
  }

  const suggestions = suggestSkills(input, type, {
    isListed: (skill) => findListed(skill) !== undefined,
    pick: (skill) => {
      input.value = skill;
      addTypedNow();
    },
    status: skillStatus
  });

  // Moves the skill in the field to the list. Returns false, and leaves the
  // skill in the field, when the list has no room for it.
  function addTyped() {
    suggestions.close();
    const skill = input.value.trim();
    if (skill && !findListed(skill)) {
      if (skills.length >= MAX_SKILLS) {
        showAlert(`You can list at most ${MAX_SKILLS} skills to ${type}`, 'error');
        input.focus();
        return false;
      }
      show([...skills, skill]);
      skillStatus.textContent = `${skill} added`;
    }
    input.value = '';
    return true;
  }

  function handleAdd() {
    const listed = findListed(input.value);
    if (listed) {
      skillStatus.textContent = `${listed} is already in this list`;
      showAlert(skillStatus.textContent, 'info', { announced: true });
    }
    addTyped();
    // Ready for the next skill
    input.focus();
  }

  // Until the profile has loaded, the skill stays in the field
  function addTypedNow() {
    if (!addButton.disabled) handleAdd();
  }

  addButton.addEventListener('click', handleAdd);
  input.addEventListener('keydown', (event) => {
    // An input method, as for Japanese, uses Enter to end a word and the arrow
    // keys to choose one. Safari sends that Enter after the word has ended,
    // with the key code 229.
    if (event.isComposing || event.keyCode === 229) return;
    if (suggestions.handleKey(event) || event.key !== 'Enter') return;
    event.preventDefault();
    addTypedNow();
  });

  return { addButton, addTyped, show, get skills() { return skills; } };
}

const teach = createSkillList('teach');
const learn = createSkillList('learn');

function setReady(ready) {
  for (const button of [teach.addButton, learn.addButton, saveButton]) button.disabled = !ready;
}

// The timer that moves on to the swipe page once the profile is saved
let leaveTimer = null;

// While the profile is on its way to the server, it cannot be changed, since
// the page then moves on without the change, and Save takes no second click
function setSaving(on) {
  card.inert = on;
  saveButton.disabled = on;
  saveButton.textContent = on ? 'Saving...' : saveLabel;
}

async function save() {
  clearError('bio');

  const bio = bioInput.value.trim();
  // A string's length counts an emoji as two, the server counts it as one
  const bioLength = Array.from(bio).length;
  if (bioLength > MAX_BIO_LENGTH) {
    showError('bio', `A bio can have at most ${MAX_BIO_LENGTH.toLocaleString('en-US')} characters. ` +
      `Yours has ${bioLength.toLocaleString('en-US')}.`);
    bioInput.focus();
    return;
  }
  // A skill that is still in its field is saved too
  if (!teach.addTyped() || !learn.addTyped()) return;

  setSaving(true);
  try {
    await inTime((signal) => api('/profile', 'POST', {
      bio,
      teach_skills: teach.skills,
      learn_skills: learn.skills
    }, { signal }));
  } catch (error) {
    setSaving(false);
    // The focus was on the button, which lost it
    if (document.activeElement === document.body) saveButton.focus();
    // An answer from the server has a status. An error without one says
    // nothing that the user could act on.
    showAlert(error.status ? error.message
      : error.name === 'AbortError' ? 'There was no answer in time. Save again to make sure that your profile is saved.'
        : 'Your profile could not be saved. Check your connection and try again.', 'error');
    return;
  }
  showAlert('Profile saved!', 'success');
  leaveTimer = setTimeout(() => window.location.href = '/swipe', 1000);
}

setReady(false);
const profile = await loadOrRetry('/profile', 'Your profile could not be loaded.', card);

// Someone may have started to write before the page was ready. That text stays,
// after the bio that was saved before.
const typedBio = bioInput.value;
if (profile.bio && typedBio.trim() !== profile.bio) {
  bioInput.value = typedBio.trim() ? `${profile.bio}\n${typedBio}` : profile.bio;
}
teach.show(profile.teach_skills ?? []);
learn.show(profile.learn_skills ?? []);

saveButton.addEventListener('click', (event) => {
  // In an older copy of the page the button would send the form itself
  event.preventDefault();
  save();
});
// When the user comes back, the browser can show the page as it was left. After
// a save it can then be changed again and does not move on. While a save is
// still on its way, it goes on waiting for the answer. The event also comes
// when a new page has loaded with all its pictures, which can be after a save.
window.addEventListener('pageshow', (event) => {
  if (!event.persisted || leaveTimer === null) return;
  clearTimeout(leaveTimer);
  leaveTimer = null;
  setSaving(false);
});
setReady(true);
