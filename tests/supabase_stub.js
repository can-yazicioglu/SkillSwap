// Stands in for supabase-js in the browser tests, which serve this file in
// place of the CDN copy. A page counts as signed in when localStorage holds a
// test access token that the in-memory Supabase behind the server accepts.
// Every call except getSession is recorded in window.supabaseStubCalls.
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
      async signUp({ email }) {
        record("signUp", { email });
        return { data: {}, error: { message: "Signing up is not available in the browser tests" } };
      },
    },
  };
}
