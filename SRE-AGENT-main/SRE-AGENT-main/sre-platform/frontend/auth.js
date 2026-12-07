// Session login for the console. Replaces the token that used to be hard-coded in index.html.
// The access token lives in sessionStorage (cleared when the tab closes) and is sent as `Authorization: Bearer ...`.
(() => {
  // Local dev serves the page on :8080 and the API on :8000. Behind a reverse proxy (public deploy) the API is same-origin.
  const API = location.port === "8080" ? "http://localhost:8000" : "";
  const KEY = "sre-agent-session";
  const ROLE_KEY = "sre-agent-role";
  const USER_KEY = "sre-agent-user";
  const headers = { "Content-Type": "application/json" };   // mutated in place so existing `fetch(..., { headers })` calls keep working

  function token() { try { return sessionStorage.getItem(KEY) || ""; } catch (e) { return ""; } }
  function apply() { const t = token(); if (t) headers["Authorization"] = "Bearer " + t; else delete headers["Authorization"]; }

  function overlay() {
    if (document.getElementById("sre-login")) return;
    const wrap = document.createElement("div");
    wrap.id = "sre-login";
    wrap.className = "sre-login";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-modal", "true");
    wrap.setAttribute("aria-labelledby", "sre-login-title");
    wrap.innerHTML = `
      <aside class="lg-hero" aria-hidden="true">
        <div class="lg-brand"><span class="lg-mark"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#D9F0E4" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="2 12 6 12 9 4 15 20 18 12 22 12"></polyline></svg></span><span class="lg-brand-name">SRE-AGENT</span></div>
        <div class="lg-copy">
          <p class="lg-kicker">Autonomous incident response</p>
          <h2 class="lg-headline">Fix incidents with<br>evidence, not guesses.</h2>
          <p class="lg-sub">Diagnose from real telemetry, pick the fix by predicted outcome, and confirm recovery with 20 live probes.</p>
        </div>
        <svg class="lg-ecg" viewBox="0 0 600 120" preserveAspectRatio="none"><path class="lg-ecg-base" d="M0 60 H120 L140 60 L158 18 L182 104 L202 60 H330 L350 60 L368 30 L388 90 L404 60 H600"/><path class="lg-ecg-pulse" d="M0 60 H120 L140 60 L158 18 L182 104 L202 60 H330 L350 60 L368 30 L388 90 L404 60 H600"/></svg>
        <ul class="lg-chips">
          <li class="lg-chip"><span class="lg-dot"></span>20-probe verified recovery</li>
          <li class="lg-chip"><span class="lg-dot"></span>R0 to R3 safety gate</li>
          <li class="lg-chip"><span class="lg-dot"></span>Outcome-calibrated ML</li>
        </ul>
      </aside>
      <main class="lg-panel">
        <form id="sre-login-form" class="lg-form" novalidate>
          <div class="lg-form-logo" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="2 12 6 12 9 4 15 20 18 12 22 12"></polyline></svg></div>
          <h1 id="sre-login-title" class="lg-title">Welcome back</h1>
          <p class="lg-lead">Sign in to the operations console.</p>

          <div class="lg-field">
            <input id="sre-user" class="lg-input" autocomplete="username" placeholder=" " autocapitalize="none" spellcheck="false" required>
            <label for="sre-user" class="lg-label">Username</label>
          </div>
          <div class="lg-field">
            <input id="sre-pass" class="lg-input" type="password" autocomplete="current-password" placeholder=" " required>
            <label for="sre-pass" class="lg-label">Password</label>
            <button type="button" class="lg-eye" aria-label="Show password" aria-pressed="false">
              <svg class="eye-on" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
              <svg class="eye-off" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>
            </button>
          </div>
          <div id="sre-login-error" class="sre-login-error" role="alert" aria-live="polite"></div>
          <button type="submit" class="lg-submit"><span class="lg-submit-text">Sign in</span><span class="lg-spin" aria-hidden="true"></span></button>

          <div class="lg-roles" aria-label="Account roles">
            <span class="lg-roles-title">Access levels</span>
            <div class="lg-role"><span class="role-badge role-viewer">viewer</span><span>Monitor health, results and logs</span></div>
            <div class="lg-role"><span class="role-badge role-operator">operator</span><span>Run diagnosis and approve fixes</span></div>
            <div class="lg-role"><span class="role-badge role-admin">admin</span><span>Inject faults and run benchmark suites</span></div>
          </div>
        </form>
      </main>`;
    document.body.appendChild(wrap);
    const eye = wrap.querySelector(".lg-eye");
    eye.addEventListener("click", () => {
      const pass = wrap.querySelector("#sre-pass");
      const show = pass.type === "password";
      pass.type = show ? "text" : "password";
      eye.setAttribute("aria-pressed", String(show));
      eye.setAttribute("aria-label", show ? "Hide password" : "Show password");
      wrap.classList.toggle("pw-visible", show);
    });
    wrap.querySelector("#sre-login-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const err = wrap.querySelector("#sre-login-error");
      const submit = wrap.querySelector(".lg-submit");
      err.textContent = "";
      submit.classList.add("loading"); submit.disabled = true;
      try {
        const res = await fetch(API + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: wrap.querySelector("#sre-user").value, password: wrap.querySelector("#sre-pass").value }) });
        const data = await res.json();
        if (!res.ok) { err.textContent = data.detail || "Login failed"; submit.classList.remove("loading"); submit.disabled = false; return; }
        sessionStorage.setItem(KEY, data.access_token);
        try { sessionStorage.setItem(ROLE_KEY, data.role || ""); sessionStorage.setItem(USER_KEY, wrap.querySelector("#sre-user").value); } catch (e) {}
        location.reload();
      } catch (e) { err.textContent = "Cannot reach the API at " + API; submit.classList.remove("loading"); submit.disabled = false; }
    });
  }

  // Any 401 from the API (missing or expired session) brings the login form back.
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const res = await nativeFetch(...args);
    if (res.status === 401 && String(args[0]).startsWith(API) && !String(args[0]).includes("/api/auth/login")) {
      try { sessionStorage.removeItem(KEY); sessionStorage.removeItem(ROLE_KEY); sessionStorage.removeItem(USER_KEY); } catch (e) {}
      apply(); overlay();
    }
    return res;
  };

  // Who is signed in (role + username). Falls back to GET /api/auth/me for sessions created before this was stored.
  async function identify() {
    let role = "", user = "";
    try { role = sessionStorage.getItem(ROLE_KEY) || ""; user = sessionStorage.getItem(USER_KEY) || ""; } catch (e) {}
    if (role && user) return { role, user };
    if (!token()) return { role: "", user: "" };
    try {
      const res = await nativeFetch(API + "/api/auth/me", { headers });
      if (res.ok) {
        const me = await res.json();
        role = me.role || role; user = me.user || user;
        try { sessionStorage.setItem(ROLE_KEY, role); sessionStorage.setItem(USER_KEY, user); } catch (e) {}
      }
    } catch (e) {}
    return { role, user };
  }

  window.sreAuth = { headers, token, identify, logout() { try { sessionStorage.removeItem(KEY); sessionStorage.removeItem(ROLE_KEY); sessionStorage.removeItem(USER_KEY); } catch (e) {} location.reload(); }, streamUrl(path) { return API + path + "?access_token=" + encodeURIComponent(token()); } };
  apply();
  document.addEventListener("DOMContentLoaded", () => { if (!token()) overlay(); });
})();
