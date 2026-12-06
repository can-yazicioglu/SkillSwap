// Stands in for supabase-js in the browser tests, which serve this file in
// place of the CDN copy. A page counts as signed in when localStorage holds a
// test access token that the in-memory Supabase behind the server accepts.
// Every call except getSession is recorded in window.supabaseStubCalls.
//
// signUp answers with an error unless a test sets window.supabaseStubSignUp:
// { error } answers with that error message, { token } signs the new user in
// with that access token, and {} asks the user to confirm their email address
// first, as a new Supabase project does. { delay } waits that many
// milliseconds before answering.
//
// getSession answers with no session and the error in
// window.supabaseStubSessionError when a test sets it, as supabase-js does
// when it cannot renew an expired session. It first waits for the promise in
// window.supabaseStubSessionWait if a test sets one, as supabase-js does while
// it renews the session.
const TOKEN_KEY = "skillswap-test-token";

function record(name, details = {}) {
  window.supabaseStubCalls = window.supabaseStubCalls || [];
  window.supabaseStubCalls.push({ name, ...details });
}

export function createClient(url, key) {
  record("createClient", { url, key });
  return {
    auth: {
      async getSession() {
        if (window.supabaseStubSessionWait) await window.supabaseStubSessionWait;
        if (window.supabaseStubSessionError) {
          return { data: { session: null }, error: window.supabaseStubSessionError };
        }
        const token = localStorage.getItem(TOKEN_KEY);
        return { data: { session: token ? { access_token: token } : null }, error: null };
      },
      async signOut() {
        record("signOut");
        localStorage.removeItem(TOKEN_KEY);
        return { error: null };
      },
      async signInWithPassword({ email }) {
        record("signInWithPassword", { email });
        return { data: {}, error: { message: "Signing in is not available in the browser tests" } };
      },
      async signUp({ email, options }) {
        record("signUp", { email, username: options?.data?.username });
        const answer = window.supabaseStubSignUp;
        if (!answer) {
          return { data: {}, error: { message: "Signing up is not available in the browser tests" } };
        }
        if (answer.delay) await new Promise((resolve) => setTimeout(resolve, answer.delay));
        if (answer.error) {
          return { data: { user: null, session: null }, error: { message: answer.error } };
        }
        const user = { email, user_metadata: options?.data ?? {} };
        if (answer.token) {
          localStorage.setItem(TOKEN_KEY, answer.token);
          return { data: { user, session: { access_token: answer.token } }, error: null };
        }
        return { data: { user, session: null }, error: null };
      },
    },
  };
}
