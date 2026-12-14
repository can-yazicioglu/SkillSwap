/* =============================================
   SKILLSWAP - Unmatching (unmatch.js)
   Used by the matches page and the chat
   ============================================= */

import { api } from './app.js';

// Each dialog's heading and text get their own ids, which name and describe it
let dialogCount = 0;

// Asks in a modal dialog before an action that cannot be undone, and resolves
// to whether the user confirmed. The focus starts on Cancel, the safe choice,
// and Escape cancels too. The dialog is made here, so pages need no markup for
// it, and it is removed once it closes.
function confirmAction({ title, message, confirmLabel }) {
  dialogCount += 1;
  const dialog = document.createElement("dialog");
  dialog.className = "confirm-dialog";
  dialog.setAttribute("role", "alertdialog");
  dialog.setAttribute("aria-labelledby", `confirm-title-${dialogCount}`);
  dialog.setAttribute("aria-describedby", `confirm-text-${dialogCount}`);

  const heading = document.createElement("h2");
  heading.id = `confirm-title-${dialogCount}`;
  heading.textContent = title;

  const text = document.createElement("p");
  text.id = `confirm-text-${dialogCount}`;
  text.textContent = message;

  // A button of a dialog form closes the dialog with its value as the answer
  const form = document.createElement("form");
  form.method = "dialog";
  form.className = "confirm-dialog-buttons";

  const cancel = document.createElement("button");
  cancel.value = "cancel";
  cancel.className = "btn btn-secondary";
  cancel.textContent = "Cancel";
  cancel.autofocus = true;

  const confirm = document.createElement("button");
  confirm.value = "confirm";
  confirm.className = "btn btn-danger";
  confirm.textContent = confirmLabel;

  form.append(cancel, confirm);
  dialog.append(heading, text, form);

  // The second click of a double click lands where the first one opened the
  // dialog, so it never answers it
  form.addEventListener("click", (event) => {
    if (event.detail > 1) event.preventDefault();
  });

  const opener = document.activeElement;
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => {
      dialog.remove();
      // The focus goes back to where it was, unless the browser did that already
      if (document.activeElement === document.body && opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
      resolve(dialog.returnValue === "confirm");
    }, { once: true });
    document.body.append(dialog);
    dialog.showModal();
  });
}

// Gives the focus to element, unless the user has moved it in the meantime to
// something else that they can still use
function focusUnlessMoved(element) {
  const active = document.activeElement;
  if (!active || active === document.body || active === element || active.disabled) {
    element.focus();
  }
}

// Asks whether to end the match with username, and resolves to whether the user confirmed
function confirmUnmatch(username) {
  return confirmAction({
    title: `Unmatch ${username}?`,
    message: "You will leave each other's matches and your chat will close for both of you. "
      + "You will not see each other in Swipe again.",
    confirmLabel: "Unmatch",
  });
}

// Ends the match with username for both users, and resolves to a message that
// says so. Errors are thrown with a message to show.
async function endMatch(username) {
  try {
    await api(`/matches?username=${encodeURIComponent(username)}`, "DELETE");
  } catch (error) {
    // The match had ended already, by the other user or in another tab, or the other user is gone
    if (error.status === 404) return `You are no longer matched with ${username}.`;
    // A network error has no status, and its own message means nothing to the user
    if (!error.status) throw new Error("The match could not be ended. Check your connection and try again.");
    throw error;
  }
  return `You unmatched ${username}.`;
}

export { confirmAction, confirmUnmatch, endMatch, focusUnlessMoved };
