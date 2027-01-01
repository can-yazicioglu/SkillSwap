/* =============================================
   SKILLSWAP - Reporting a user (report.js)
   Used by the swipe page and the chat
   ============================================= */

import { api } from './app.js';
import { focusUnlessMoved } from './unmatch.js';

// The most characters the details of a report can have. The server refuses more too.
const MAX_REPORT_DETAILS_LENGTH = 1000;

// The reasons a report can give, as the server names them and as people read them
const REASONS = [
  ['spam', 'Spam or scam'],
  ['harassment', 'Harassment or hate'],
  ['inappropriate', 'Inappropriate content'],
  ['fake_profile', 'Fake profile'],
  ['other', 'Something else'],
];

// How long a report may wait for its answer before the dialog lets the user
// send it again. The server answers 409 when it has saved the first one.
const SEND_TIMEOUT_MS = 15000;

// Each dialog's parts get their own ids, which link labels and errors to them
let dialogCount = 0;

function element(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== undefined) made.textContent = text;
  return made;
}

function ignoreSecondClick(event) {
  if (event.detail > 1) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}

// The second click of a double click that closes a dialog or popup lands on
// what was behind it. The browser can send that click before a dialog's close
// event, so this is called before the page closes one. Only the next click can
// be that second click, and then it does nothing.
function ignoreNextSecondClick() {
  document.addEventListener('click', ignoreSecondClick, { capture: true, once: true });
}

// Asks in a modal dialog why the user reports username, then sends the report.
// consequence says what else happens to the user and the reported person.
// Resolves to a message that says the report was sent, or to null when the
// user cancelled. The dialog stays open while the report is on its way and
// says why when it fails, so a retry keeps what the user chose and wrote.
// Everything is made here with textContent, so pages need no markup for it
// and a username can never be read as markup.
function reportUser(username, consequence) {
  dialogCount += 1;
  const id = (part) => `report-${part}-${dialogCount}`;

  const dialog = element('dialog', 'confirm-dialog report-dialog');
  dialog.setAttribute('aria-labelledby', id('title'));
  dialog.setAttribute('aria-describedby', id('text'));

  const heading = element('h2', '', `Report ${username}`);
  heading.id = id('title');

  const text = element('p', '', 'Your report goes to the people who run SkillSwap, and the person you report '
    + `is not told about it. ${consequence}`);
  text.id = id('text');

  // The form checks its fields itself and keeps the dialog open while it sends
  const form = element('form', 'report-form');
  form.noValidate = true;

  const reasons = element('fieldset', 'report-reasons');
  reasons.append(element('legend', '', `Why are you reporting ${username}?`));
  const reasonError = element('div', 'form-error');
  reasonError.id = id('reason-error');
  const radios = REASONS.map(([value, label], index) => {
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'reason';
    radio.value = value;
    radio.autofocus = index === 0;
    radio.setAttribute('aria-describedby', reasonError.id);
    const option = element('label', 'report-reason');
    option.append(radio, element('span', '', label));
    reasons.append(option);
    return radio;
  });
  reasons.append(reasonError);

  const detailsLabel = element('label', 'report-details-label', 'More details (optional)');
  detailsLabel.htmlFor = id('details');
  const details = element('textarea', 'form-input');
  details.id = id('details');
  details.rows = 4;
  const detailsError = element('div', 'form-error');
  detailsError.id = id('details-error');
  details.setAttribute('aria-describedby', detailsError.id);

  // Why the report could not be sent. Screen readers read it as it appears.
  const failure = element('div', 'report-failure');
  failure.setAttribute('role', 'alert');

  const buttons = element('div', 'confirm-dialog-buttons');
  const cancel = element('button', 'btn btn-secondary', 'Cancel');
  cancel.type = 'button';
  const send = element('button', 'btn btn-danger', 'Send report');
  send.type = 'submit';
  buttons.append(cancel, send);

  form.append(reasons, detailsLabel, details, detailsError, failure, buttons);
  dialog.append(heading, text, form);

  function showFieldError(errorElement, fields, message) {
    errorElement.textContent = message;
    errorElement.classList.add('show');
    for (const field of fields) field.setAttribute('aria-invalid', 'true');
  }

  function clearFieldErrors() {
    for (const errorElement of [reasonError, detailsError]) {
      errorElement.textContent = '';
      errorElement.classList.remove('show');
    }
    for (const field of [...radios, details]) field.removeAttribute('aria-invalid');
  }

  // While a report is on its way, the buttons are off and Escape does nothing.
  // A browser still closes the dialog when Escape is pressed a few times, and
  // the answer to the report then comes without it.
  let sending = false;
  function setSending(on) {
    sending = on;
    send.disabled = on;
    cancel.disabled = on;
    send.textContent = on ? 'Sending...' : 'Send report';
  }

  function closeDialog() {
    ignoreNextSecondClick();
    dialog.close();
  }

  // The second click of a double click lands where the first one opened the
  // dialog, so it never answers it
  form.addEventListener('click', (event) => {
    if (event.detail > 1) event.preventDefault();
  });
  cancel.addEventListener('click', (event) => {
    if (event.detail < 2) closeDialog();
  });
  dialog.addEventListener('cancel', (event) => {
    if (sending) event.preventDefault();
  });

  const opener = document.activeElement;
  return new Promise((resolve) => {
    let closed = false;
    let outcome = null;

    dialog.addEventListener('close', () => {
      closed = true;
      dialog.remove();
      // The focus goes back to where it was, unless the browser did that already
      if (document.activeElement === document.body && opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
      // A report still on its way, after the browser closed the dialog anyway,
      // gives the answer when it arrives
      if (!sending) resolve(outcome);
    }, { once: true });

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (sending) return;
      clearFieldErrors();
      failure.textContent = '';

      const reason = radios.find((radio) => radio.checked)?.value;
      const written = details.value.trim();
      // A string's length counts an emoji as two, the server counts it as one
      const writtenLength = Array.from(written).length;
      if (!reason) {
        showFieldError(reasonError, radios, 'Choose why you are reporting them.');
        focusError(radios[0], reasonError);
        return;
      }
      if (writtenLength > MAX_REPORT_DETAILS_LENGTH) {
        showFieldError(detailsError, [details],
          `Details can have at most ${MAX_REPORT_DETAILS_LENGTH.toLocaleString('en-US')} characters. ` +
          `These have ${writtenLength.toLocaleString('en-US')}.`);
        focusError(details, detailsError);
        return;
      }

      setSending(true);
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), SEND_TIMEOUT_MS);
      try {
        await api('/reports', 'POST', { username, reason, details: written }, { signal: controller.signal });
        outcome = `Thanks for reporting ${username}.`;
      } catch (error) {
        if (error.status === 409) {
          // The first report kept the two apart already
          outcome = `You have already reported ${username}.`;
        } else {
          // An answer from the server has a status. An error without one says
          // nothing that the user could act on.
          const message = error.status ? error.message
            : controller.signal.aborted ? 'The report got no answer in time. Send it again to make sure it arrives.'
              : 'The report could not be sent. Check your connection and try again.';
          setSending(false);
          if (closed) {
            showAlert(message, 'error');
            resolve(null);
          } else {
            failure.textContent = message;
            focusUnlessMoved(send);
          }
          return;
        }
      } finally {
        clearTimeout(timeout);
      }
      setSending(false);
      if (closed) {
        resolve(outcome);
      } else {
        closeDialog();
      }
    });

    document.body.append(dialog);
    dialog.showModal();
  });
}

export { MAX_REPORT_DETAILS_LENGTH, ignoreNextSecondClick, reportUser };
