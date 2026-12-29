/* =============================================
   SKILLSWAP - Skill suggestions (skill-suggestions.js)
   Used by the skill fields of the profile setup page
   ============================================= */

import { api } from './app.js';

// How long the typing has to pause before the server is asked
const PAUSE_MS = 200;
// The server sends more than this, so that enough are left without the skills
// that are in the list already
const MAX_SHOWN = 6;
// How soon and how near a tap can follow another to be part of a double tap
const DOUBLE_TAP_MS = 500;
const DOUBLE_TAP_PIXELS = 50;

// How many people a suggested skill would connect the user with. type is the
// list that the skill is for, "teach" or "learn".
function describePeople(type, { teachers, learners }) {
  const count = type === 'teach' ? learners : teachers;
  if (count === 0) return '';
  const people = `${count.toLocaleString('en-US')} ${count === 1 ? 'person' : 'people'}`;
  if (type === 'teach') return `${people} ${count === 1 ? 'wants' : 'want'} to learn it`;
  return `${people} ${count === 1 ? 'teaches' : 'teach'} it`;
}

// The first click of a double click on a suggestion closes the list. The others
// must not press what was under it, such as the Save button. The browser counts
// them in detail, which is 1 for the first, 2 for the second and so on. On a
// phone every tap can be a first one, so the time and the place tell there.
function ignoreRestOfDoubleClick(first) {
  let last = first;

  function handle(event) {
    const isDoubleTap = event.timeStamp - last.timeStamp < DOUBLE_TAP_MS
      && Math.hypot(event.clientX - last.clientX, event.clientY - last.clientY) < DOUBLE_TAP_PIXELS;
    // A key that presses a button also sends a click, with a detail of 0
    if (event.detail > 1 || (event.detail === 1 && isDoubleTap)) {
      event.preventDefault();
      event.stopPropagation();
      last = event;
    } else {
      document.removeEventListener('mousedown', handle, true);
      document.removeEventListener('click', handle, true);
    }
  }

  document.addEventListener('mousedown', handle, true);
  document.addEventListener('click', handle, true);
}

// Shows skills from other people's lists under a skill field while someone
// types into it. The arrow keys move through them, and Enter or a click picks
// one. Whatever is typed can still be added as it is.
//
// isListed says whether a skill is in the user's list already, which is then
// not suggested. pick gets the name of the skill that was picked. status is the
// element that tells screen readers how many suggestions there are.
//
// Returns close, which takes the suggestions away, and handleKey, which gets
// the keydown events of the field and returns true for a key that it has used.
function suggestSkills(input, type, { isListed, pick, status }) {
  const list = document.createElement('ul');
  list.id = `${input.id}-suggestions`;
  list.className = 'skill-suggestions';
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Suggested skills');
  list.hidden = true;
  input.after(list);

  // The browser would show what was typed here before on top of the suggestions.
  // With this it also forgets the text when someone leaves the page and comes
  // back, so it is taken off while the page goes away.
  input.autocomplete = 'off';
  window.addEventListener('pagehide', () => input.removeAttribute('autocomplete'));
  window.addEventListener('pageshow', () => { input.autocomplete = 'off'; });

  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-controls', list.id);
  input.setAttribute('aria-expanded', 'false');

  // The place of the suggestion that Enter picks, or -1 for none
  let active = -1;
  let pause = null;
  let request = null;
  let announced = '';

  function setActive(index) {
    active = index;
    for (const [place, option] of [...list.children].entries()) {
      option.setAttribute('aria-selected', String(place === active));
    }
    const option = list.children[active];
    if (option) {
      input.setAttribute('aria-activedescendant', option.id);
      option.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  }

  // An empty text takes back what this has said, but not what the page has said
  // since then, such as "Guitar added"
  function announce(text) {
    if (text || status.textContent === announced) status.textContent = text;
    announced = text;
  }

  function createOption(suggestion, place) {
    const option = document.createElement('li');
    option.id = `${list.id}-${place}`;
    option.className = 'skill-suggestion';
    option.setAttribute('role', 'option');
    const name = document.createElement('span');
    name.dir = 'auto';
    name.textContent = suggestion.name;
    const people = document.createElement('span');
    people.className = 'skill-suggestion-people';
    people.textContent = describePeople(type, suggestion);
    // The space keeps the two apart for screen readers
    option.append(name, ' ', people);
    option.addEventListener('click', (event) => {
      ignoreRestOfDoubleClick(event);
      close();
      pick(suggestion.name);
    });
    return option;
  }

  function show(suggestions) {
    list.replaceChildren(...suggestions.map(createOption));
    list.hidden = suggestions.length === 0;
    input.setAttribute('aria-expanded', String(!list.hidden));
    setActive(-1);
    announce(list.hidden ? '' : `${suggestions.length} ${suggestions.length === 1 ? 'suggestion' : 'suggestions'}`);
  }

  // The suggestions that are shown then stay as they are
  function stopAsking() {
    clearTimeout(pause);
    request?.abort();
  }

  function close() {
    stopAsking();
    show([]);
  }

  async function ask() {
    stopAsking();
    request = new AbortController();
    const { signal } = request;
    let suggestions = [];
    try {
      const query = new URLSearchParams({ search: input.value.trim(), kind: type });
      suggestions = await api(`/skills?${query}`, 'GET', null, { signal, quiet: true });
    } catch {
      // Whatever went wrong, the field works without suggestions
    }
    // The user has typed on, or has left the field
    if (signal.aborted) return;
    show(suggestions.filter(({ name }) => !isListed(name)).slice(0, MAX_SHOWN));
  }

  function handleKey(event) {
    // Together with these, the arrow keys move or select text
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return false;
    const count = list.children.length;
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && count > 0) {
      // Suggestions for the last letters must not take the place of the one that the user goes to
      stopAsking();
      if (event.key === 'ArrowDown') setActive((active + 1) % count);
      else setActive(active <= 0 ? count - 1 : active - 1);
    } else if (event.key === 'ArrowDown' && input.value.trim()) {
      // Opens the list again. A key that is held down asks once.
      if (!event.repeat) ask();
    } else if (event.key === 'Enter' && active >= 0) {
      list.children[active].click();
    } else if (event.key === 'Escape' && count > 0) {
      close();
    } else {
      // Nor does a list open that is still on its way
      if (event.key === 'Escape') stopAsking();
      // These go back to the text
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) setActive(-1);
      return false;
    }
    event.preventDefault();
    return true;
  }

  input.addEventListener('input', () => {
    stopAsking();
    setActive(-1);
    if (input.value.trim()) pause = setTimeout(ask, PAUSE_MS);
    else close();
  });
  input.addEventListener('blur', close);
  // A press on the list must not take the focus from the field, which would
  // close the list, and the list must not change before the click that follows
  list.addEventListener('pointerdown', stopAsking);
  list.addEventListener('mousedown', (event) => event.preventDefault());

  return { close, handleKey };
}

export { suggestSkills };
