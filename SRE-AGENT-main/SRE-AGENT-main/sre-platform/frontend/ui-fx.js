// Visual-only enhancements for the SRE-AGENT console. Nothing here touches data, API calls or app logic:
// it only decorates the DOM that index.html already renders (and every effect is skipped for reduced-motion users).
(() => {
  "use strict";
  const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const safe = (fn) => { try { fn(); } catch (e) { /* decoration must never break the console */ } };

  // 1) Sliding pill behind the active sidebar item.
  safe(() => {
    const list = document.querySelector(".nav-list");
    if (!list) return;
    const pill = document.createElement("div");
    pill.className = "nav-indicator";
    pill.setAttribute("aria-hidden", "true");
    list.prepend(pill);
    list.classList.add("has-indicator");
    const place = () => {
      const active = list.querySelector(".nav-btn.active");
      if (!active) return;
      pill.style.height = active.offsetHeight + "px";
      pill.style.transform = `translateY(${active.offsetTop}px)`;
    };
    place();
    list.querySelectorAll(".nav-btn").forEach((b) => new MutationObserver(place).observe(b, { attributes: true, attributeFilter: ["class"] }));
    window.addEventListener("resize", place);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(place);
  });

  // 2) Cursor spotlight on cards (CSS variables only, one rAF per frame).
  safe(() => {
    if (reduce) return;
    let raf = 0;
    document.addEventListener("pointermove", (ev) => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        const card = ev.target && ev.target.closest && ev.target.closest(".card, .kpi-card");
        if (!card) return;
        const r = card.getBoundingClientRect();
        card.style.setProperty("--mx", ev.clientX - r.left + "px");
        card.style.setProperty("--my", ev.clientY - r.top + "px");
      });
    }, { passive: true });
  });

  // 3) Click ripple on buttons.
  safe(() => {
    if (reduce) return;
    document.addEventListener("pointerdown", (ev) => {
      const btn = ev.target && ev.target.closest && ev.target.closest(".btn");
      if (!btn || btn.disabled) return;
      const r = btn.getBoundingClientRect();
      btn.style.setProperty("--rx", ev.clientX - r.left + "px");
      btn.style.setProperty("--ry", ev.clientY - r.top + "px");
      btn.classList.remove("rippling");
      void btn.offsetWidth;
      btn.classList.add("rippling");
    }, { passive: true });
  });

  // 4) Page title swap animation when the tab changes.
  safe(() => {
    const title = document.getElementById("page-title");
    if (!title || reduce) return;
    new MutationObserver(() => {
      title.classList.remove("swap");
      void title.offsetWidth;
      title.classList.add("swap");
    }).observe(title, { childList: true, characterData: true, subtree: true });
  });

  // 5) Count-up for numeric KPI values. The final text is always written back exactly as the app set it.
  safe(() => {
    if (reduce) return;
    const NUM = /^(\D*?)(-?\d+(?:\.\d+)?)(.*)$/s;
    document.querySelectorAll(".kpi-value, .mini-tile .v").forEach((el) => {
      let busy = false;
      let lastNum = null;
      let timer = 0;
      const parse = (text) => { const m = NUM.exec((text || "").trim()); return m ? { pre: m[1], num: parseFloat(m[2]), dec: (m[2].split(".")[1] || "").length, post: m[3] } : null; };
      lastNum = (parse(el.textContent) || {}).num ?? null;
      new MutationObserver(() => {
        if (busy) return;
        const finalText = el.textContent;
        const p = parse(finalText);
        if (!p || !isFinite(p.num)) { lastNum = null; return; }
        const from = lastNum;
        lastNum = p.num;
        if (from === null || from === p.num || Math.abs(p.num - from) > 1e9) return;
        cancelAnimationFrame(timer);
        const t0 = performance.now(), dur = 650;
        const step = (now) => {
          const k = Math.min(1, (now - t0) / dur);
          const e = 1 - Math.pow(1 - k, 3);
          busy = true;
          el.textContent = k >= 1 ? finalText : p.pre + (from + (p.num - from) * e).toFixed(p.dec) + p.post;
          busy = false;
          if (k < 1) timer = requestAnimationFrame(step);
        };
        timer = requestAnimationFrame(step);
      }).observe(el, { childList: true, characterData: true, subtree: true });
    });
  });

  // 6) Role-aware interface. The API already enforces roles (viewer = read, operator = approve fixes, admin = inject
  //    faults and run suites); this makes the console show it: who is signed in, what is locked, and why.
  safe(() => {
    const RANK = { viewer: 1, operator: 2, admin: 3 };
    const LOCKS = [
      { role: "operator", sel: "#run-diagnosis, #propose-remediation, #run-replay-btn, [data-exec-id]" },
      { role: "admin", sel: "label.switch, [data-toggle-fault], #run-training-suite, #run-benchmark-suite" },
    ];
    const COPY = {
      viewer: "View-only access. You can monitor health, results and logs. Diagnosis, approvals and fault injection need an operator or admin account.",
      operator: "Operator access. You can run diagnosis and approve fixes. Fault injection and benchmark runs are admin-only.",
    };
    const auth = window.sreAuth;
    if (!auth || !auth.identify) return;
    let role = "";

    const notice = (msg) => {
      const wrap = document.getElementById("toast-wrap");
      if (!wrap) return;
      const el = document.createElement("div");
      el.className = "toast err";
      el.textContent = msg;
      wrap.appendChild(el);
      setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 250); }, 3200);
    };
    const needed = (el) => { for (const l of LOCKS) if (el.matches(l.sel) || el.closest(l.sel)) return l.role; return ""; };
    const locked = (el) => { const n = needed(el); return n && RANK[role] < RANK[n] ? n : ""; };

    function applyLocks() {
      if (!role) return;
      LOCKS.forEach((l) => document.querySelectorAll(l.sel).forEach((el) => {
        const lock = RANK[role] < RANK[l.role];
        el.classList.toggle("role-locked", lock);
        if (lock) { el.setAttribute("aria-disabled", "true"); el.title = `Requires the ${l.role} role. You are signed in as ${role}.`; }
        else if (el.getAttribute("aria-disabled") === "true" && el.title.startsWith("Requires the")) { el.removeAttribute("aria-disabled"); el.removeAttribute("title"); }
      }));
    }

    // Block the click before the page script sees it (capture phase), and explain why.
    ["click", "keydown"].forEach((type) => document.addEventListener(type, (ev) => {
      if (type === "keydown" && ev.key !== " " && ev.key !== "Enter") return;
      const el = ev.target && ev.target.closest && ev.target.closest(".role-locked, [data-exec-id], [data-toggle-fault], label.switch, #run-diagnosis, #propose-remediation, #run-replay-btn, #run-training-suite, #run-benchmark-suite");
      if (!el) return;
      const need = locked(el);
      if (!need) return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
      if (type === "click") notice(`Needs the ${need} role - you are signed in as ${role}.`);
    }, true));

    auth.identify().then((me) => {
      if (!me.role || !RANK[me.role]) return;
      role = me.role;
      document.body.dataset.role = role;

      const footer = document.querySelector(".sidebar-footer");
      if (footer) {
        const card = document.createElement("div");
        card.className = "user-card";
        const initial = (me.user || role).charAt(0).toUpperCase();
        card.innerHTML = `<div class="user-avatar" aria-hidden="true"></div>
          <div class="user-meta"><strong class="user-name"></strong><span class="role-badge role-${role}">${role}</span></div>
          <button type="button" class="user-out" aria-label="Sign out" title="Sign out"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg></button>`;
        card.querySelector(".user-avatar").textContent = initial;
        card.querySelector(".user-name").textContent = me.user || role;
        card.querySelector(".user-out").addEventListener("click", () => auth.logout());
        footer.prepend(card);
      }

      const header = document.querySelector(".topbar");
      if (header && COPY[role]) {
        const bar = document.createElement("div");
        bar.className = "role-banner role-" + role;
        bar.setAttribute("role", "note");
        bar.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg><span></span>';
        bar.querySelector("span").textContent = COPY[role];
        header.after(bar);
      }

      applyLocks();
      let t = 0;
      new MutationObserver(() => { clearTimeout(t); t = setTimeout(applyLocks, 60); }).observe(document.querySelector(".main") || document.body, { childList: true, subtree: true });
    });
  });

  // 7) "What users experience" panel. A user-facing view of the sample app that is driven by the REAL fault state
  //    (the same `active_faults` the API already streams every 2 s). Each fault breaks the feature it would break
  //    in production, and the feature recovers on its own as soon as the fix clears the fault. Visual only.
  safe(() => {
    const auth = window.sreAuth;
    const grid = document.querySelector(".kpi-grid");
    if (!auth || !auth.identify || !auth.streamUrl || !grid) return;

    const SEV = { ok: 0, slow: 1, degraded: 2, down: 3 };
    const LABEL = { ok: "Working", slow: "Slow", degraded: "Unstable", down: "Down" };
    const TILES = [
      { id: "pages", title: "Page speed", dep: "API latency" },
      { id: "catalog", title: "Orders & catalog", dep: "Database" },
      { id: "session", title: "Session & cart", dep: "Cache" },
      { id: "checkout", title: "Checkout", dep: "API errors" },
    ];
    // fault -> { tile: state }
    const IMPACT = {
      api_latency: { pages: "slow" },
      compound_db_latency: { pages: "slow", catalog: "slow" },
      database_unavailable: { catalog: "down", checkout: "down" },
      cache_unavailable: { session: "down" },
      partial_cache_degradation: { session: "degraded" },
      api_error_spike: { checkout: "down", catalog: "degraded" },
    };
    const OK_ROWS = { catalog: ["Order #4821 - Shipped", "Order #4820 - Packed", "Order #4819 - Delivered"] };

    const card = document.createElement("section");
    card.className = "card live-card";
    card.setAttribute("aria-label", "What users experience");
    card.innerHTML = `
      <div class="card-header">
        <div><div class="card-title">What users experience</div></div>
        <div id="live-status" class="live-status st-wait" role="status" aria-live="polite"><span class="live-dot"></span><span id="live-status-text">Connecting...</span></div>
      </div>
      <div class="live-window">
        <div class="live-bar"><span></span><span></span><span></span><div class="live-url">app.sre-demo.local</div></div>
        <div class="live-grid" id="live-grid"></div>
        <div class="live-foot" id="live-foot">Sample data. Only the working or failing state is real.</div>
      </div>`;
    grid.after(card);
    const gridEl = card.querySelector("#live-grid");
    const statusEl = card.querySelector("#live-status");
    const statusText = card.querySelector("#live-status-text");
    const footEl = card.querySelector("#live-foot");

    const tiles = {};
    TILES.forEach((t) => {
      const el = document.createElement("div");
      el.className = "live-tile";
      el.dataset.state = "ok";
      el.innerHTML = `<div class="lt-head"><span class="lt-title">${t.title}</span><span class="lt-badge">Working</span></div><div class="lt-dep">${t.dep}</div><div class="lt-body"></div>`;
      gridEl.appendChild(el);
      tiles[t.id] = { el, badge: el.querySelector(".lt-badge"), body: el.querySelector(".lt-body"), state: "" };
    });

    const body = {
      pages: (s) => s === "slow"
        ? `<div class="lt-metric bad">2,140<small> ms</small></div><div class="sk w80"></div><div class="sk w55"></div><div class="lt-note">Pages are loading slowly.</div>`
        : `<div class="lt-metric good">140<small> ms</small></div><div class="lt-note">Pages load instantly.</div>`,
      catalog: (s) => s === "down"
        ? `<div class="lt-err"><b>Can't load orders</b><span>Service unavailable (HTTP 503). Retrying automatically...</span></div>`
        : s === "degraded" ? `<ul class="lt-list"><li>Order #4821 - Shipped</li><li class="flaky">Loading again...</li><li class="sk w70"></li></ul>`
        : s === "slow" ? `<div class="sk w90"></div><div class="sk w75"></div><div class="sk w60"></div><div class="lt-note">Orders are taking a long time.</div>`
        : `<ul class="lt-list">${OK_ROWS.catalog.map((r) => `<li>${r}</li>`).join("")}</ul>`,
      session: (s) => s === "down"
        ? `<div class="lt-err"><b>Session lost</b><span>Please sign in again. Your cart could not be restored.</span></div>`
        : s === "degraded" ? `<div class="lt-cart flaky">Cart syncing...<span>Changes may not save</span></div><div class="sk w65"></div>`
        : `<div class="lt-cart">3 items in cart<span>Saved just now</span></div>`,
      checkout: (s) => s === "down"
        ? `<div class="lt-err"><b>Payment failed</b><span>Something went wrong (HTTP 500). Your order was not placed.</span></div>`
        : `<div class="lt-cart">Ready to pay<span class="pay">Place order</span></div>`,
    };

    function setTile(id, state) {
      const t = tiles[id];
      if (t.state === state) return;
      t.state = state;
      t.el.dataset.state = state;
      t.badge.textContent = LABEL[state];
      t.body.innerHTML = body[id](state);
      t.el.classList.remove("flip"); void t.el.offsetWidth; t.el.classList.add("flip");
    }
    Object.keys(tiles).forEach((id) => setTile(id, "ok"));

    let incidentStart = 0, recoveredAt = 0, recoveredFor = 0, tick = 0, faults = [], connected = false;
    const fmt = (sec) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, "0")}`;

    function render() {
      const worst = {};
      TILES.forEach((t) => { worst[t.id] = "ok"; });
      let unknown = false;
      faults.forEach((f) => {
        const imp = IMPACT[f];
        if (!imp) { unknown = true; return; }
        Object.entries(imp).forEach(([id, st]) => { if (SEV[st] > SEV[worst[id]]) worst[id] = st; });
      });
      if (unknown && worst.pages === "ok") worst.pages = "slow";
      TILES.forEach((t) => setTile(t.id, worst[t.id]));
      const affected = TILES.filter((t) => worst[t.id] !== "ok").length;
      const now = Date.now();
      let cls, text;
      if (!connected) { cls = "st-wait"; text = "Connecting..."; }
      else if (affected) { cls = "st-bad"; text = `${affected} feature${affected > 1 ? "s" : ""} affected - down for ${fmt((now - incidentStart) / 1000)}`; }
      else if (recoveredAt && now - recoveredAt < 12000) { cls = "st-good recovered"; text = `Recovered after ${fmt(recoveredFor)}`; }
      else { cls = "st-good"; text = "All features working"; }
      statusEl.className = "live-status " + cls;
      if (statusText.textContent !== text) statusText.textContent = text;
      footEl.textContent = affected ? `Injected fault: ${faults.join(", ")}. It stays broken until a fix is approved and verified.` : "Sample data. Only the working or failing state is real.";
    }

    function onState(list) {
      const had = faults.length > 0;
      faults = list;
      if (!had && list.length) incidentStart = Date.now();
      if (had && !list.length) { recoveredAt = Date.now(); recoveredFor = (recoveredAt - incidentStart) / 1000; }
      render();
    }

    function connect() {
      let es;
      try { es = new EventSource(auth.streamUrl("/api/stream/telemetry")); } catch (e) { return; }
      es.onmessage = (ev) => {
        try { const m = JSON.parse(ev.data); connected = true; onState(Array.isArray(m.active_faults) ? m.active_faults : []); } catch (e) {}
      };
      es.onerror = () => { es.close(); connected = false; render(); setTimeout(connect, 4000); };
    }

    auth.identify().then((me) => {
      if (!me.role) return;
      connect();
      tick = setInterval(render, 1000);
      // Viewers cannot inject faults, so the locked controls are replaced by this live view.
      if (me.role === "viewer") {
        const faultGrid = document.querySelector(".fault-grid");
        const faultCard = faultGrid && faultGrid.closest(".card");
        if (faultCard) { faultCard.classList.add("viewer-hidden"); faultCard.parentElement.classList.add("single-col"); }
        // Viewers cannot run or approve anything, so the whole action area is removed instead of shown locked.
        [".action-bar", ".stepper"].forEach((s) => { const e = document.querySelector("#tab-ops " + s); if (e) e.classList.add("viewer-hidden"); });
        ["candidates-list", "diagnosis-card"].forEach((id) => {
          const c = document.getElementById(id), card = c && c.closest(".card");
          if (card) { card.classList.add("viewer-hidden"); if (card.parentElement.classList.contains("two-col-equal")) card.parentElement.classList.add("single-col"); }
        });
      }
    });
    render();
  });

  // 8) Operator incident desk. A pager-style view for the operator role: an "All clear / needs your action" banner
  //    with a live timer, a step tracker that follows the existing pipeline, a hold-to-confirm for medium-risk
  //    fixes, and a small "your shift" panel. Everything reads state the console already has. Visual only.
  safe(() => {
    const auth = window.sreAuth;
    const host = document.getElementById("tab-ops");
    if (!auth || !auth.identify || !auth.streamUrl || !host) return;
    const FEATURE = {
      api_latency: "Page speed", compound_db_latency: "Page speed and orders", database_unavailable: "Orders and checkout",
      cache_unavailable: "Session and cart", partial_cache_degradation: "Session and cart", api_error_spike: "Checkout",
    };
    const STEPS = ["Detected", "Diagnosed", "Fix proposed", "Approved", "Verified"];
    const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
    const esc = (v) => String(v == null ? "" : v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

    let faults = [], start = 0, recovered = 0, recoveredFor = 0, connected = false, desk, els = {};

    const stage = () => {
      let s = 0;
      for (let i = 1; i <= 4; i++) { const e = document.getElementById("pipe-" + i); if (e && (e.classList.contains("active") || e.classList.contains("done"))) s = i; }
      return s;
    };

    function build() {
      desk = document.createElement("section");
      desk.className = "desk";
      desk.setAttribute("aria-label", "Incident desk");
      desk.innerHTML = `
        <div class="desk-banner" role="status" aria-live="polite">
          <div class="dk-t"><b></b><span></span></div>
          <div class="dk-timer" hidden>0:00</div>
          <button type="button" class="dk-go" hidden>Review fix &rarr;</button>
        </div>
        <div class="desk-grid">
          <div class="card"><div class="card-title">Incident progress</div><div class="dk-steps"></div><div class="dk-note"></div></div>
          <div class="card"><div class="card-title">Your shift</div>
            <div class="dk-kpis"><div><b data-k="n">-</b><small>resolved</small></div><div><b data-k="avg">-</b><small>avg duration</small></div></div>
            <div class="dk-recent"></div></div>
        </div>`;
      const anchor = host.querySelector(".action-bar");
      host.insertBefore(desk, anchor);
      els = { banner: desk.querySelector(".desk-banner"), title: desk.querySelector(".dk-t b"), sub: desk.querySelector(".dk-t span"),
        timer: desk.querySelector(".dk-timer"), go: desk.querySelector(".dk-go"), steps: desk.querySelector(".dk-steps"), note: desk.querySelector(".dk-note"),
        n: desk.querySelector('[data-k="n"]'), avg: desk.querySelector('[data-k="avg"]'), recent: desk.querySelector(".dk-recent") };
      els.go.addEventListener("click", () => {
        if (!document.querySelector("#candidates-list .cand-row")) { const p = document.getElementById("propose-remediation"); if (p && !p.disabled) p.click(); }
        const target = document.getElementById("candidates-list");
        if (target) setTimeout(() => target.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" }), 250);
      });
    }

    function renderSteps(cur, active) {
      const sig = cur + ":" + active;
      if (els.steps.dataset.sig === sig) return;
      els.steps.dataset.sig = sig;
      els.steps.innerHTML = STEPS.map((name, i) => {
        const n = i + 1; const cls = !active ? "" : n < cur ? "done" : n === cur ? "now" : "";
        const dot = !active ? n : (n < cur || cur > 5) ? "&#10003;" : n;
        return (i ? `<div class="dk-line ${active && n <= cur ? "done" : ""}"></div>` : "") + `<div class="dk-st ${cls}"><div class="dk-dot">${dot}</div>${name}</div>`;
      }).join("");
    }

    function render() {
      if (!desk) return;
      const bad = faults.length > 0;
      const now = Date.now();
      const showRecovered = !bad && recovered && now - recovered < 12000;
      const b = els.banner;
      b.classList.toggle("bad", bad);
      if (bad) {
        const feats = [...new Set(faults.map((f) => FEATURE[f] || f))].join(", ");
        const s = stage();
        els.title.textContent = `${feats} affected - needs your action`;
        els.sub.textContent = s >= 3 ? "The agent proposed a fix. Review it and approve to recover." : "Run the AI diagnosis, then review the fix the agent proposes.";
        els.timer.hidden = false; els.timer.textContent = fmt((now - start) / 1000);
        els.go.hidden = false;
        // Tracker: stage 1 = detected, 2 = diagnosed, 3 = fix proposed, 4 = verified.
        const cur = s <= 1 ? 2 : s === 2 ? 3 : s === 3 ? 4 : 5;
        renderSteps(cur, true);
        els.note.textContent = `Active fault: ${faults.join(", ")}. It stays broken until a fix is approved and verified.`;
      } else {
        els.timer.hidden = true; els.go.hidden = true;
        els.title.textContent = showRecovered ? `Recovered after ${fmt(recoveredFor)}` : connected ? "All clear" : "Connecting to live status...";
        els.sub.textContent = showRecovered ? "Every user feature is working again." : "All user features are working. Nothing needs your action.";
        renderSteps(0, false);
        els.note.textContent = "No active incident. The tracker lights up the moment a fault is detected.";
      }
    }

    // Hold to approve for medium-risk fixes (R2). Low-risk fixes keep the normal one-click approve.
    const HOLD_MS = 1000;
    const isRisky = (btn) => { const r = btn.closest(".cand-row"); const bd = r && r.querySelector(".risk-badge"); return !!bd && /R2/.test(bd.textContent); };
    function decorate() {
      document.querySelectorAll("#candidates-list [data-exec-id]").forEach((btn) => {
        if (!isRisky(btn)) return;
        btn.classList.add("hold-btn");
        btn.setAttribute("title", "Medium risk: press and hold for 1 second to approve");
        if (btn.textContent.trim() !== "Hold to approve" && !btn.querySelector(".spinner")) btn.textContent = "Hold to approve";
      });
    }
    let holdTimer = 0, raf = 0, holdBtn = null;
    function cancelHold() { clearTimeout(holdTimer); cancelAnimationFrame(raf); if (holdBtn) { holdBtn.classList.remove("holding"); holdBtn.style.removeProperty("--hold"); } holdBtn = null; }
    function beginHold(btn) {
      if (btn.disabled || btn.classList.contains("role-locked")) return;
      cancelHold(); holdBtn = btn; btn.classList.add("holding");
      const t0 = performance.now();
      const loop = () => { if (holdBtn !== btn) return; btn.style.setProperty("--hold", Math.min(100, ((performance.now() - t0) / HOLD_MS) * 100) + "%"); raf = requestAnimationFrame(loop); };
      raf = requestAnimationFrame(loop);
      holdTimer = setTimeout(() => { cancelHold(); btn.dataset.held = "1"; btn.click(); }, HOLD_MS);
    }
    function holdHint() {
      const wrap = document.getElementById("toast-wrap");
      if (!wrap) return;
      const el = document.createElement("div"); el.className = "toast"; el.textContent = "Medium-risk fix: press and hold the button for 1 second to approve.";
      wrap.appendChild(el); setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 250); }, 2800);
    }

    const nice = (s) => { const t = String(s || "Incident").replace(/_/g, " "); return t.charAt(0).toUpperCase() + t.slice(1); };
    function shift(list) {
      const done = list.filter((i) => (i.status || "").toLowerCase() === "resolved");
      const durs = done.map((i) => Number(i.duration_seconds)).filter((n) => isFinite(n) && n > 0 && n < 3600);
      els.n.textContent = String(done.length);
      els.avg.textContent = durs.length ? fmt(durs.reduce((a, c) => a + c, 0) / durs.length) : "-";
      els.recent.innerHTML = done.slice(0, 3).map((i) => `<div class="dk-row"><span>${esc(nice(i.scenario_id || i.title || i.scenario))}</span><span>${Number(i.duration_seconds) > 0 && Number(i.duration_seconds) < 3600 ? "Recovered " + fmt(Number(i.duration_seconds)) : "Resolved"}</span></div>`).join("")
        || '<div class="dk-note">No resolved incidents yet.</div>';
    }
    async function loadShift() {
      try { const r = await fetch(auth.streamUrl("/api/incidents").replace(/[?&]token=[^&]*/, ""), { headers: auth.headers }); if (!r.ok) return; const d = await r.json(); shift(Array.isArray(d) ? d : (d.incidents || [])); } catch (e) {}
    }

    function connect() {
      let es;
      try { es = new EventSource(auth.streamUrl("/api/stream/telemetry")); } catch (e) { return; }
      es.onmessage = (ev) => {
        try {
          const m = JSON.parse(ev.data); connected = true; const list = Array.isArray(m.active_faults) ? m.active_faults : [];
          const had = faults.length > 0; faults = list;
          if (!had && list.length) start = Date.now();
          if (had && !list.length) { recovered = Date.now(); recoveredFor = (recovered - start) / 1000; setTimeout(loadShift, 800); }
          render();
        } catch (e) {}
      };
      es.onerror = () => { es.close(); connected = false; render(); setTimeout(connect, 4000); };
    }

    auth.identify().then((me) => {
      if (me.role !== "operator") return;
      build(); render(); connect(); loadShift();
      setInterval(render, 1000); setInterval(loadShift, 20000);
      // Operators do not inject faults or run suites: remove those controls instead of showing them locked.
      const fc = document.querySelector(".fault-grid"); const fcard = fc && fc.closest(".card");
      if (fcard) { fcard.classList.add("viewer-hidden"); fcard.parentElement.classList.add("single-col"); }
      ["run-training-suite", "run-benchmark-suite"].forEach((id) => { const e = document.getElementById(id); if (e) e.classList.add("admin-hidden"); });
      const cl = document.getElementById("candidates-list");
      if (cl) { new MutationObserver(decorate).observe(cl, { childList: true, subtree: true, characterData: true }); decorate(); }
      document.addEventListener("pointerdown", (ev) => { const b = ev.target.closest && ev.target.closest(".hold-btn"); if (b) beginHold(b); });
      ["pointerup", "pointerleave", "pointercancel"].forEach((t) => document.addEventListener(t, cancelHold, true));
      document.addEventListener("keydown", (ev) => { if ((ev.key === " " || ev.key === "Enter") && ev.target.classList && ev.target.classList.contains("hold-btn") && !ev.repeat) { ev.preventDefault(); beginHold(ev.target); } }, true);
      document.addEventListener("keyup", cancelHold, true);
      document.addEventListener("click", (ev) => {
        const b = ev.target.closest && ev.target.closest(".hold-btn"); if (!b) return;
        if (b.dataset.held) { delete b.dataset.held; return; }
        ev.preventDefault(); ev.stopImmediatePropagation(); holdHint();
      }, true);
    });
  });

  // 9) Other tabs: remove controls the signed-in role cannot use instead of showing them locked.
  //    Viewer keeps every result, chart and table. Admin sees everything. The API still enforces the roles.
  safe(() => {
    const auth = window.sreAuth;
    if (!auth || !auth.identify) return;
    auth.identify().then((me) => {
      if (!me.role || me.role === "admin") return;
      const hide = (el) => { if (el) el.classList.add("viewer-hidden"); };
      // Benchmarks: suite runners and their repeat selector are admin-only.
      ["run-training-suite", "run-benchmark-suite"].forEach((id) => hide(document.getElementById(id)));
      const rep = document.getElementById("repeats-per-scenario") || document.querySelector("#tab-bench .select-wrap");
      hide(rep && rep.closest(".select-wrap") || rep);
      const bar = document.getElementById("refresh-benchmark") && document.getElementById("refresh-benchmark").closest(".action-bar");
      if (bar) bar.classList.add("compact");
      if (me.role === "viewer") {
        // Drift lab: the log-fixture replay is a POST, so viewers lose that card and keep the read-only drift demo.
        const card = document.getElementById("run-replay-btn") && document.getElementById("run-replay-btn").closest(".card");
        if (card) { hide(card); card.parentElement.classList.add("single-col"); }
      }
    });
  });
})();
