import { supabase } from "./supabase.js";

const form = document.getElementById("signup-form");
const submitButton = form.querySelector("button[type=submit]");

// Supabase Auth answers with this when the database refuses the new account.
// Here that means the profile trigger failed on the username, almost always
// because someone already has it.
const PROFILE_REFUSED = "Database error saving new user";

// The notice is part of signup.html, but a browser may still have a copy of the
// page from before it was added
function confirmNotice() {
  let notice = document.getElementById("signup-confirm");
  if (!notice) {
    notice = document.createElement("p");
    notice.id = "signup-confirm";
    notice.className = "form-notice";
    notice.setAttribute("role", "status");
    notice.tabIndex = -1;
    form.after(notice);
  }
  return notice;
}

// Returns true when the page moves on, to profile setup or to the notice
// about confirming the email address, and false when the form should be
// filled in again
async function createAccount(username, email, password) {
  const { data, error } = await supabase.auth.signUp({
    email,
    password,
    options: {
      data: { username }
    }
  })

  if (error) {
    if (error.message === PROFILE_REFUSED) {
      showError("username", "That username is taken or cannot be used. Please choose another one");
      focusFirstError(form);
    } else {
      showAlert(error.message, 'error');
    }
    return false;
  }

  if (data?.session) {
    showAlert("Account created!", "success");
    setTimeout(() => {
      window.location.href = "/profile-setup";
    }, 1000);
    return true;
  }

  // Supabase asks new users to confirm their email address before they can
  // log in, unless the project turns that off, so there is no session yet.
  // For an address whose account is already confirmed it answers the same way
  // but sends no link, so as not to reveal the account.
  const notice = confirmNotice();
  notice.textContent = `Check your inbox at ${email} for a link to confirm your address, then log in. ` +
    "If you already have an account with this address, log in instead.";
  notice.classList.remove("hidden");
  form.classList.add("hidden");
  // The focus was in the form. Moving it to the notice also has screen readers read it.
  notice.focus();
  return true;
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAllErrors();

  const username = document.getElementById("username").value.trim();
  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("password").value.trim();
  const confirmPassword = document.getElementById("confirm-password").value.trim();
  let hasError = false;

  if (!username) {
    showError("username", "Please enter a username");
    hasError = true;
  } else if (username.length < 3) {
    showError("username", "Username must be at least 3 characters long");
    hasError = true;
  }

  if (!email) {
    showError("email", "Please enter your email");
    hasError = true;
  } else if (!email.includes("@")) {
    showError("email", "Please enter a valid email");
    hasError = true;
  }

  if (!password) {
    showError("password", "Please enter a password");
    hasError = true;
  } else if (password.length < 6) {
    showError("password", "Password must be at least 6 characters long");
    hasError = true;
  }

  if (!confirmPassword) {
    showError("confirm-password", "Please confirm your password");
    hasError = true;
  } else if (password !== confirmPassword) {
    showError("confirm-password", "Passwords do not match");
    hasError = true;
  }

  if (hasError) {
    focusFirstError(form);
    return;
  }

  // Until Supabase answers, a second click or Enter must not send the form again
  submitButton.disabled = true;
  try {
    if (await createAccount(username.toLowerCase(), email, password)) return;
  } catch (error) {
    showAlert(error?.message || "Something went wrong", 'error');
  }
  submitButton.disabled = false;
  // A browser takes the focus away from a button that gets disabled
  if (!document.activeElement || document.activeElement === document.body) submitButton.focus();
});
