import { api, requireLogin } from './app.js';

await requireLogin();

const profile = await api('/profile');

document.getElementById('bio').value = profile.bio ?? '';

const teachContainer = document.getElementById('teach-skills-container');
const learnContainer = document.getElementById('learn-skills-container');

let teachSkills = profile.teach_skills ?? [];
let learnSkills = profile.learn_skills ?? [];

function createSkillTag(skill, type) {
  const span = document.createElement('span');
  span.className = `skill-tag skill-tag-${type}`;
  span.textContent = `${skill} `;

  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'tag-remove';
  button.dataset.skill = skill;
  button.dataset.type = type;
  button.textContent = '×';

  span.appendChild(button);
  return span;
}

function renderTags() {
  teachContainer.replaceChildren(...teachSkills.map(s => createSkillTag(s, 'teach')));
  learnContainer.replaceChildren(...learnSkills.map(s => createSkillTag(s, 'learn')));
}

renderTags();

document.addEventListener('click', (e) => {
  if (!e.target.classList.contains('tag-remove')) return;
  const skill = e.target.dataset.skill;
  const type = e.target.dataset.type;

  if (type === 'teach') teachSkills = teachSkills.filter(s => s !== skill);
  if (type === 'learn') learnSkills = learnSkills.filter(s => s !== skill);

  renderTags();
})

document.getElementById('add-teach-btn').addEventListener('click', () => {
  const input = document.getElementById('teach-skill-input');
  const value = input.value.trim();
  if (!value) return;
  if (teachSkills.includes(value)) return;
  teachSkills.push(value);
  renderTags();
  input.value = '';
})

document.getElementById('add-learn-btn').addEventListener('click', () => {
  const input = document.getElementById('learn-skill-input');
  const value = input.value.trim();
  if (!value) return;
  if (learnSkills.includes(value)) return;
  learnSkills.push(value);
  renderTags();
  input.value = '';
})

document.getElementById('save-btn').addEventListener('click', async (e) => {
  e.preventDefault();

  const bio = document.getElementById('bio').value.trim();

  try {
    await api('/profile', 'POST', {
      bio,
      teach_skills: teachSkills,
      learn_skills: learnSkills
    });

    showAlert('Profile saved!', 'success');
    setTimeout(() => window.location.href = '/swipe', 1000);
  } catch (err) {
    showAlert(err.message, 'error');
  }
})
