import { loadOrRetry } from './load.js';

const cards = document.querySelectorAll('.page-container > .card');
const profile = await loadOrRetry('/profile', 'Your profile could not be loaded.', cards[0], cards);

document.getElementById('avatar').textContent = profile.username.slice(0, 2);
document.getElementById('username').textContent = profile.username;
document.getElementById('email').textContent = profile.email;
document.getElementById('bio').textContent = profile.bio ?? '';

const teachContainer = document.getElementById('teach-tags-container');
const learnContainer = document.getElementById('learn-tags-container');

const teachSkills = profile.teach_skills ?? [];
const learnSkills = profile.learn_skills ?? [];

function createSkillTag(skill, type) {
  const span = document.createElement('span');
  span.className = `skill-tag skill-tag-${type}`;
  span.textContent = skill;
  return span;
}

function renderTags() {
  teachContainer.replaceChildren(...teachSkills.map(s => createSkillTag(s, 'teach')));
  learnContainer.replaceChildren(...learnSkills.map(s => createSkillTag(s, 'learn')));
}

renderTags();
