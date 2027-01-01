/* =============================================
   SKILLSWAP - Shared JavaScript (app.js)
   Included on every page before page-specific JS
   ============================================= */

import { supabase } from './supabase.js'

// --- API Base URL ---
const API_BASE = "/api";

async function isLoggedIn() {
  const { data: { session } } = await supabase.auth.getSession();
  return session !== null;
}

function logout() {
  supabase.auth.signOut();
  setTimeout(() => window.location.href = '/', 1000);
}

// Resolves for a user who is logged in, and sends anyone else to the login
// page. Fails like currentSession() when it cannot tell.
async function requireLogin(signal) {
  if (await currentSession(signal)) return;
  // The login page takes the place of this one in the history, since Back would
  // otherwise return here and lead to the login page again
  window.location.replace('/login');
  // The browser is leaving the page, so its script goes no further
  await new Promise(() => {});
}

async function redirectIfLoggedIn() {
  const { data: { session } } = await supabase.auth.getSession();
  if (session) window.location.href = '/swipe';
}


// --- API Helper Function ---

// Waits for the promise, or fails as fetch does when the signal aborts first
function unlessAborted(promise, signal) {
  if (!signal) return promise;
  return new Promise((resolve, reject) => {
    const abort = () => reject(signal.reason ?? new DOMException("The operation was aborted.", "AbortError"));
    if (signal.aborted) {
      abort();
      return;
    }
    signal.addEventListener("abort", abort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
  });
}

// Resolves to the session, or to null when nobody is logged in
async function currentSession(signal) {
  // Renewing an expired session can take a while without a connection, so the
  // signal, if given, can end the wait
  const { data: { session }, error } = await unlessAborted(supabase.auth.getSession(), signal);

  // supabase-js could not renew the session because Supabase Auth was out of
  // reach, for example while offline. It keeps the session for a later try, so
  // this is no reason to log in again. Like a network error, this has no status.
  if (!session && error?.name === "AuthRetryableFetchError") {
    throw new Error("Your session could not be renewed. Check your connection and try again.");
  }
  return session;
}

// signal, if given, can cancel the request, as with fetch. quiet is for a
// request that the page can do without. When it fails, the page stays, even
// without a session, and the console says nothing.
async function api(endpoint, method = "GET", body = null, { signal, quiet = false } = {}) {
  // Sending a change can be the next try after one that failed
  if (method !== "GET") removeErrorToast();
  const session = await currentSession(signal);

  // Throw instead of returning nothing, so a caller cannot mistake this for a success.
  // The status is the one the server gives a request without a session.
  if (!session) {
    if (!quiet) window.location.href = '/login';
    const error = new Error("Please log in again");
    error.status = 401;
    throw error;
  }

  const options = {
    method,
    headers: {
      "Content-Type": "application/json",
      "Authorization": `Bearer ${session.access_token}`
    },
    signal
  }

  if (body) options.body = JSON.stringify(body);

  try {
    const response = await fetch(API_BASE + endpoint, options);

    if (!response.ok) {
      const data = await response.json().catch(() => null);
      const error = new Error(errorMessage(data, response.status));
      // Lets a caller tell a refusal from a server error. A network error has no status.
      error.status = response.status;
      throw error;
    }

    return await response.json();
  } catch (error) {
    if (!quiet) console.error(`API Error [${method} ${endpoint}]:`, error);
    throw error;
  }
}

// FastAPI errors carry a "detail" string, or a list of problems when the
// request body is not valid. A crash may not send JSON at all.
function errorMessage(data, status) {
  // The server answers 413 to a request body over its size limit, in plain
  // text when the request gave the size of the body up front
  if (status === 413) return "This is too long to send. Shorten it and try again.";
  const detail = data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") return detail[0].msg;
  if (typeof data?.message === "string") return data.message;
  return `Something went wrong (error ${status})`;
}

// --- UI Helper Functions ---

// Form error handling
function showError(fieldId, message) {
  const errorEl = document.getElementById(`${fieldId}-error`);
  const inputEl = document.getElementById(fieldId);
  if (errorEl) {
    errorEl.textContent = message;
    errorEl.classList.add("show");
  }
  if (inputEl) {
    inputEl.classList.add("error");
    inputEl.setAttribute("aria-invalid", "true");
  }
}

function clearError(fieldId) {
  const errorEl = document.getElementById(`${fieldId}-error`);
  const inputEl = document.getElementById(fieldId);
  if (errorEl) {
    errorEl.textContent = "";
    errorEl.classList.remove("show");
  }
  if (inputEl) {
    inputEl.classList.remove("error");
    inputEl.removeAttribute("aria-invalid");
  }
}

function clearAllErrors() {
  removeErrorToast();
  document.querySelectorAll(".form-error").forEach((el) => {
    el.textContent = "";
    el.classList.remove("show");
  });
  document.querySelectorAll(".form-input.error, [aria-invalid]").forEach((el) => {
    el.classList.remove("error");
    el.removeAttribute("aria-invalid");
  });
}

// Gives the focus to a field with an error, which screen readers then read with the
// field. They read nothing when the field has the focus already, as after Enter in
// it, so then the error becomes an alert.
function focusError(field, errorEl) {
  if (document.activeElement !== field) {
    field.focus();
    return;
  }
  const alert = document.createElement("span");
  alert.setAttribute("role", "alert");
  alert.textContent = errorEl.textContent;
  errorEl.replaceChildren(alert);
}

// Does this for the first field of the form that has an error
function focusFirstError(form) {
  const field = form.querySelector(".form-input.error");
  focusError(field, document.getElementById(`${field.id}-error`));
}

// How long a toast stays on the page. An error says what to do next, so there is
// more time to read it.
const TOAST_MS = 3000;
const ERROR_TOAST_MS = 8000;

// Alert toast. announced is for a message that the page also puts in a status of
// its own, where screen readers read it.
function showAlert(message, type = "info", { announced = false } = {}) {
  // Remove any existing toast
  const existing = document.querySelector(".alert-toast");
  if (existing) existing.remove();

  const alert = document.createElement("div");
  alert.className = `alert alert-${type} alert-toast`;
  if (announced) {
    alert.setAttribute("aria-hidden", "true");
  } else {
    // Screen readers read an error as soon as it appears
    alert.setAttribute("role", type === "error" ? "alert" : "status");
  }
  alert.textContent = message;
  document.body.appendChild(alert);

  setTimeout(() => {
    alert.classList.add("fade-out");
    alert.addEventListener("animationend", () => alert.remove());
  }, type === "error" ? ERROR_TOAST_MS : TOAST_MS);
}

// For a new try, which makes the error of the last one out of date
function removeErrorToast() {
  document.querySelector(".alert-toast.alert-error")?.remove();
}

// --- Avatar & Skill Tag Generators ---

function getInitials(name) {
  if (!name) return "?";
  return name
    .split(" ")
    .map((word) => word.charAt(0))
    .join("")
    .toUpperCase()
    .slice(0, 2);
}

function createAvatar(name, size = "") {
  const initials = getInitials(name);
  const sizeClass = size ? ` avatar-${size}` : "";
  return `<div class="avatar${sizeClass}">${initials}</div>`;
}

function createSkillTag(skillName, isTeaching = true) {
  const typeClass = isTeaching ? "skill-tag-teach" : "skill-tag-learn";
  return `<span class="skill-tag ${typeClass}">${skillName}</span>`;
}

// --- Navbar Helpers ---

// Marks the link to the page that is open, for screen readers too
function setActiveNavLink() {
  document.querySelectorAll(".navbar-links a").forEach((link) => {
    const isCurrent = link.getAttribute("href") === window.location.pathname;
    link.classList.toggle("active", isCurrent);
    if (isCurrent) link.setAttribute("aria-current", "page");
  });
}

// Opens or closes the menu that the navbar has on a narrow screen
function toggleMobileNav() {
  const navLinks = document.querySelector(".navbar-links");
  if (navLinks) {
    const open = navLinks.classList.toggle("show");
    document.querySelector(".hamburger")?.setAttribute("aria-expanded", String(open));
  }
}

// Escape closes the menu, unless it closes something else, such as a dialog over
// the page or the suggestions under a field. A focus on one of the links goes back
// to the button that opened the menu.
function closeMobileNavOnEscape(event) {
  const openMenu = document.querySelector(".navbar-links.show");
  if (event.key !== "Escape" || event.defaultPrevented || !openMenu || document.querySelector("dialog[open]")) return;
  const hadFocus = openMenu.contains(document.activeElement);
  toggleMobileNav();
  if (hadFocus) document.querySelector(".hamburger").focus();
}

// A browser presses a button again and again while Enter is held down. This lets
// it press once, so that nobody swipes on people they have not seen yet or takes
// more than one skill off a list.
function ignoreHeldEnter(event) {
  if (event.key === "Enter" && event.repeat && event.target.closest("button")) event.preventDefault();
}

// Not every browser moves the focus when a link leads to another part of the
// page, so the skip link does that here. The content takes the focus only for
// this, since a click anywhere on it would move the focus there otherwise.
function focusContent() {
  const content = document.getElementById("main");
  content.tabIndex = -1;
  content.addEventListener("blur", () => content.removeAttribute("tabindex"), { once: true });
  content.focus();
}

// --- Validation Helpers ---

function isValidEmail(email) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);
}

function isValidPassword(password) {
  return password && password.length >= 6;
}

// --- Times from the database ---

// A time as the database writes it, such as 2026-03-01T08:30:00.25+00:00. Its
// offset from UTC can have seconds, which Date.parse cannot read, and its
// fraction of a second has up to six digits, where Date.parse keeps three.
const DATABASE_TIME = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-])(\d{2}):(\d{2})(?::(\d{2}))?$/;

// Reads a time the database wrote: time is in milliseconds since 1970, and
// micros are the microseconds after it. It returns null for a missing time and
// for others the page cannot read, such as infinity.
function readDatabaseTime(value) {
  const parts = typeof value === "string" ? DATABASE_TIME.exec(value) : null;
  const wholeSeconds = parts ? Date.parse(`${parts[1]}Z`) : NaN;
  if (Number.isNaN(wholeSeconds)) return null;
  const [, , fraction = "", sign, hours, minutes, seconds = "0"] = parts;
  const offset = ((Number(hours) * 60 + Number(minutes)) * 60 + Number(seconds)) * 1000;
  const digits = fraction.padEnd(6, "0");
  const time = wholeSeconds - (sign === "-" ? -offset : offset) + Number(digits.slice(0, 3));
  return { time, micros: Number(digits.slice(3, 6)) };
}

// --- Auto-initialisation ---

setActiveNavLink()

document.addEventListener("keydown", ignoreHeldEnter)

const hamburgerBtn = document.querySelector(".hamburger")
if (hamburgerBtn) {
  hamburgerBtn.addEventListener("click", toggleMobileNav)
  document.addEventListener("keydown", closeMobileNavOnEscape)
}

const skipLink = document.querySelector(".skip-link")
if (skipLink) {
  skipLink.addEventListener("click", focusContent)
}

const logoutBtn = document.getElementById("logout-btn")
if (logoutBtn) {
  logoutBtn.addEventListener("click", async (e) => {
    e.preventDefault()
    await logout()
  })
}

window.showError = showError;
window.clearError = clearError;
window.clearAllErrors = clearAllErrors;
window.focusError = focusError;
window.focusFirstError = focusFirstError;
window.showAlert = showAlert;
window.createSkillTag = createSkillTag;
window.createAvatar = createAvatar;
window.getInitials = getInitials;
window.requireLogin = requireLogin;
window.redirectIfLoggedIn = redirectIfLoggedIn;
window.logout = logout;
window.toggleMobileNav = toggleMobileNav;

export { api, readDatabaseTime, requireLogin };