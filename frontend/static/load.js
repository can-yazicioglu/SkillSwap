/* =============================================
   SKILLSWAP - Loading what a page shows (load.js)
   Used by the profile, matches, swipe and chat pages
   ============================================= */

import { api, requireLogin } from './app.js';

// How long the server has to answer, as in the chat and the report dialog.
// Without a limit, a lost connection can keep a page waiting for minutes.
const ANSWER_TIMEOUT_MS = 15000;

// True once the login could not be checked. supabase-js then gives the same
// answer for a minute, or still waits for one, but a new page asks again at once.
let needsNewPage = false;

// Resolves to what send(signal) gives. When no answer has come in time, the
// signal cancels the request, which then fails with an AbortError.
async function inTime(send) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), ANSWER_TIMEOUT_MS);
  try {
    return await send(controller.signal);
  } finally {
    clearTimeout(timeout);
  }
}

// Resolves to the answer to GET endpoint. A visitor who is not logged in goes
// to the login page instead. The time limit counts for both.
async function load(endpoint) {
  // While offline, the browser would show its own error page instead
  if (needsNewPage && navigator.onLine) {
    window.location.reload();
    // The browser is leaving the page, so its script goes no further
    await new Promise(() => {});
  }
  return inTime(async (signal) => {
    try {
      await requireLogin(signal);
    } catch (error) {
      needsNewPage = true;
      throw error;
    }
    return api(endpoint, 'GET', null, { signal });
  });
}

// Resolves to the answer to GET endpoint, like load(). When that fails, a
// message in front of place says so, with the reason and a button that tries
// again, and the elements in hidden, which are of no use without the answer,
// are not shown. So this resolves only once the answer is there. problem says
// what could not be loaded.
async function loadOrRetry(endpoint, problem, place, hidden = [place]) {
  let failure;
  try {
    return await load(endpoint);
  } catch (error) {
    failure = error;
  }

  const notice = document.createElement('div');
  notice.className = 'card load-notice';
  const retry = document.createElement('button');
  retry.type = 'button';
  retry.className = 'btn btn-secondary';
  let message = null;

  // Each failure gets a new alert, since screen readers read one as it appears
  function showFailure(error) {
    const alert = document.createElement('p');
    alert.setAttribute('role', 'alert');
    // An error without a status is no answer from the server, and its own
    // message means nothing to the user
    alert.textContent = `${problem} ${error.status ? error.message : 'Check your connection and try again.'}`;
    message?.remove();
    message = alert;
    notice.prepend(message);
    retry.textContent = 'Try again';
  }

  notice.append(retry);
  for (const element of hidden) element.hidden = true;
  place.before(notice);
  showFailure(failure);

  return new Promise((resolve) => {
    let loading = false;
    retry.addEventListener('click', async () => {
      // The button is not disabled while it waits, which would take the focus
      // away from it
      if (loading) return;
      loading = true;
      retry.textContent = 'Loading...';
      try {
        const answer = await load(endpoint);
        const hadFocus = notice.contains(document.activeElement);
        notice.remove();
        for (const element of hidden) element.hidden = false;
        if (hadFocus) {
          place.tabIndex = -1;
          place.focus();
        }
        resolve(answer);
      } catch (error) {
        showFailure(error);
      }
      loading = false;
    });
  });
}

export { inTime, load, loadOrRetry };
