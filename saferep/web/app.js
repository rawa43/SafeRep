// SafeRep chat page.
// Security notes:
//  - Replies from the model are untrusted. Everything is built with DOM nodes
//    and textContent, never innerHTML, so a reply cannot inject HTML or script.
//  - The access key lives in one variable. It is not written to cookies,
//    localStorage or the page, and is gone when the tab reloads.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };

  let apiKey = null;
  let sessionId = null;
  let busy = false;
  let maxChars = 1000;
  let ttsEnabled = false;
  let currentAudio = null;
  let currentProfile = "default";

  const login = $("login"), app = $("app"), actions = $("actions"), log = $("log");
  const msg = $("msg"), send = $("send"), statusLine = $("status"), starters = $("starters");
  const drawer = $("drawer"), drawerBackdrop = $("drawerBackdrop");
  const WELCOME = "Hi, I'm your coach. Tell me your goal, your experience level and how much time you have, and I'll put a plan together. You can also tap one of the ideas below.";

  // ---------- drawer (tools panel) ----------
  function openDrawer() {
    drawer.classList.add("open");
    drawerBackdrop.classList.add("open");
    const btn = $("toolsToggle"); if (btn) btn.classList.add("active");
  }
  function closeDrawer() {
    drawer.classList.remove("open");
    drawerBackdrop.classList.remove("open");
    const btn = $("toolsToggle"); if (btn) btn.classList.remove("active");
  }
  $("toolsToggle").addEventListener("click", () => {
    drawer.classList.contains("open") ? closeDrawer() : openDrawer();
  });
  $("drawerClose").addEventListener("click", closeDrawer);
  drawerBackdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && drawer.classList.contains("open")) closeDrawer();
  });

  // ---------- talking to the server ----------
  async function api(path, options = {}) {
    const headers = Object.assign({ "X-API-Key": apiKey }, options.body ? { "Content-Type": "application/json" } : {});
    return fetch(path, Object.assign({}, options, { headers }));
  }
  function explain(res) {
    switch (res.status) {
      case 401: return "That key wasn't accepted. Check it and try again.";
      case 404: return "This chat expired. Send your message again to start a new one.";
      case 409: return "The coach is still answering your last message.";
      case 413: case 422: return "That message can't be sent. Shorten it or remove unusual characters.";
      case 429: return "Too many requests in a short time. Wait a moment, then try again.";
      case 502: return "The AI service didn't answer. Try again in a moment.";
      case 503: return "The coach is busy with other requests. Try again in a moment.";
      default: return "The request failed (code " + res.status + ").";
    }
  }

  // ---------- safe rendering of replies ----------
  function addInline(parent, text) {
    for (const part of text.split(/(\*\*[^*\n]+\*\*)/g)) {
      if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) parent.appendChild(el("strong", "", part.slice(2, -2)));
      else if (part) parent.appendChild(document.createTextNode(part));
    }
  }
  const isTableRow = (line) => /^\s*\|.*\|\s*$/.test(line);
  const isDivider = (line) => /^\s*\|?[\s:|-]+\|?\s*$/.test(line) && line.includes("-");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

  function renderRich(container, text) {
    const lines = text.split("\n");
    let list = null, listKind = "";
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trimEnd();
      if (isTableRow(line) && i + 1 < lines.length && isDivider(lines[i + 1])) {
        list = null;
        const wrap = el("div", "table-wrap"), table = el("table"), head = el("tr");
        for (const c of cells(line)) { const th = el("th"); addInline(th, c); head.appendChild(th); }
        table.appendChild(head);
        i += 2;
        while (i < lines.length && isTableRow(lines[i])) {
          const tr = el("tr");
          for (const c of cells(lines[i])) { const td = el("td"); addInline(td, c); tr.appendChild(td); }
          table.appendChild(tr);
          i++;
        }
        i--;
        wrap.appendChild(table);
        container.appendChild(wrap);
        continue;
      }
      const bullet = line.match(/^\s*[*\-•]\s+(.*)$/);
      const numbered = line.match(/^\s*\d{1,2}[.)]\s+(.*)$/);
      if (bullet || numbered) {
        const kind = bullet ? "ul" : "ol";
        if (!list || listKind !== kind) { list = el(kind); listKind = kind; container.appendChild(list); }
        const li = el("li");
        addInline(li, (bullet || numbered)[1]);
        list.appendChild(li);
        continue;
      }
      list = null;
      if (!line.trim()) continue;
      const heading = line.match(/^#{1,4}\s+(.*)$/);
      const node = el(heading ? "h4" : "p");
      addInline(node, heading ? heading[1] : line);
      container.appendChild(node);
    }
  }

  function avatar() {
    const a = el("span", "avatar");
    a.appendChild($("dumbbellTpl").content.cloneNode(true));
    return a;
  }
  function scrollDown() { log.scrollTop = log.scrollHeight; }

  function addUser(text) {
    const row = el("div", "msg user");
    row.appendChild(el("div", "bubble user", text));
    log.appendChild(row);
    scrollDown();
  }
  function addBot(text, safety, replaced) {
    const row = el("div", "msg bot");
    row.appendChild(avatar());
    const stack = el("div", "stack");
    const bubble = el("div", "bubble bot" + (replaced ? " fixed" : ""));
    renderRich(bubble, text);
    stack.appendChild(bubble);
    const meta = el("div", "meta");
    for (const s of safety || []) meta.appendChild(el("span", "tag " + s.action, s.label));
    const copy = el("button", "copy", "Copy");
    copy.type = "button";
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = "Copied"; }
      catch (_) { copy.textContent = "Copy isn't available here"; }
      setTimeout(() => { copy.textContent = "Copy"; }, 1600);
    });
    meta.appendChild(copy);
    if (ttsEnabled) {
      const ttsBtn = el("button", "tts-btn", "Listen");
      ttsBtn.type = "button";
      ttsBtn.addEventListener("click", () => playTTS(text, ttsBtn));
      meta.appendChild(ttsBtn);
    }
    stack.appendChild(meta);
    row.appendChild(stack);
    log.appendChild(row);
    scrollDown();
  }
  function addLifting() {
    const row = el("div", "msg bot");
    row.appendChild(avatar());
    const bubble = el("div", "bubble bot");
    const lifting = el("span", "lifting");
    lifting.appendChild($("dumbbellTpl").content.cloneNode(true));
    lifting.appendChild(el("span", "", "Spotting your answer"));
    bubble.appendChild(lifting);
    row.appendChild(bubble);
    log.appendChild(row);
    scrollDown();
    return row;
  }

  // ---------- TTS ----------
  async function checkTTS() {
    try {
      const res = await api("/tts/status");
      if (res.ok) { const d = await res.json(); ttsEnabled = d.enabled; }
    } catch (_) { ttsEnabled = false; }
  }

  async function playTTS(text, btn) {
    if (currentAudio) { currentAudio.pause(); currentAudio = null; }
    if (btn.classList.contains("playing")) { btn.classList.remove("playing"); btn.textContent = "Listen"; return; }
    btn.textContent = "Loading...";
    try {
      const res = await api("/tts", { method: "POST", body: JSON.stringify({ text: text.slice(0, 2000), session_id: sessionId }) });
      if (!res.ok) { btn.textContent = "Unavailable"; setTimeout(() => { btn.textContent = "Listen"; }, 2000); return; }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      currentAudio = audio;
      btn.classList.add("playing");
      btn.textContent = "Stop";
      audio.addEventListener("ended", () => { btn.classList.remove("playing"); btn.textContent = "Listen"; currentAudio = null; URL.revokeObjectURL(url); });
      audio.addEventListener("error", () => { btn.classList.remove("playing"); btn.textContent = "Listen"; currentAudio = null; URL.revokeObjectURL(url); });
      audio.play();
    } catch (_) {
      btn.textContent = "Listen";
    }
  }

  // ---------- satnav ----------
  async function refreshSatnav() {
    const panel = $("satnavPanel");
    if (!sessionId || !apiKey) { panel.hidden = true; return; }
    try {
      const res = await api("/satnav?session_id=" + encodeURIComponent(sessionId));
      if (!res.ok) { panel.hidden = true; return; }
      const data = await res.json();
      if (!data.status || data.status === "no_route") {
        panel.hidden = false;
        $("satnavContent").hidden = true;
        $("satnavEmpty").hidden = false;
        return;
      }
      panel.hidden = false;
      $("satnavContent").hidden = false;
      $("satnavEmpty").hidden = true;
      const pct = data.progress_pct || 0;
      $("satnavFill").style.width = Math.max(2, pct) + "%";
      $("satnavPct").textContent = pct + "% complete";
      $("satnavPhase").textContent = "Phase: " + (data.phase || "");
      $("satnavFocus").textContent = data.focus || data.message || "";
      $("satnavSessions").textContent = "Sessions logged: " + (data.sessions_done || 0);
    } catch (_) { panel.hidden = true; }
  }

  async function satnavAction(action) {
    if (!sessionId || !apiKey) return;
    try {
      const res = await api("/satnav", { method: "POST", body: JSON.stringify({ action: action, session_id: sessionId }) });
      if (res.ok) refreshSatnav();
    } catch (_) {}
  }

  $("satnavAdvance").addEventListener("click", () => satnavAction("advance_week"));
  $("satnavLog").addEventListener("click", () => satnavAction("log_workout"));

  // ---------- side panels ----------
  function showLayers(data) {
    const list = $("layers");
    list.replaceChildren();
    let loaded = 0;
    data.layers.forEach((layer, i) => {
      const n = i + 1;
      document.querySelectorAll(".side-bar .p" + n).forEach((p) => p.classList.toggle("off", !layer.on));
      if (layer.on) loaded++;
      const li = el("li", layer.on ? "" : "off");
      li.appendChild(el("span", "swatch l" + n));
      li.appendChild(el("span", "name", layer.name));
      li.appendChild(el("span", "state", layer.on ? "Loaded" : "Off"));
      li.appendChild(el("span", "what", layer.what));
      list.appendChild(li);
    });
    $("barNote").textContent = loaded + " of " + data.layers.length + " safety layers loaded (level " + data.defence_level + "). Each plate is one layer.";
    maxChars = data.max_message_chars || 1000;
    msg.maxLength = maxChars;
    $("count").textContent = "0 / " + maxChars;
    $("lockerStorage").textContent = "Storage: " + data.profile_storage + ".";
  }

  const LABELS = { goal: "Goal", level: "Level", days_per_week: "Days a week", minutes_per_session: "Minutes a session",
                   diet: "Diet", equipment: "Equipment", has_injury: "Injury noted" };
  const pretty = (v) => (v === true ? "Yes" : v === false ? "No" : String(v).replace(/_/g, " "));

  async function refreshLocker() {
    const dl = $("locker");
    dl.replaceChildren();
    let entries = [], flags = [];
    if (sessionId) {
      try {
        const res = await api("/profile?session_id=" + encodeURIComponent(sessionId));
        if (res.ok) {
          const data = await res.json();
          entries = Object.entries(data.profile || {});
          flags = data.safety_flags || [];
          $("lockerStorage").textContent = "Storage: " + data.storage + ".";
        }
      } catch (_) { /* the panel simply stays as it was */ }
    }
    for (const [k, v] of entries) { dl.appendChild(el("dt", "", LABELS[k] || k)); dl.appendChild(el("dd", "", pretty(v))); }
    if (flags.length) { dl.appendChild(el("dt", "", "Health topics noted")); dl.appendChild(el("dd", "", flags.map(pretty).join(", "))); }
    const empty = entries.length === 0 && flags.length === 0;
    $("lockerEmpty").hidden = !empty;
    $("clearLocker").hidden = entries.length === 0;
    refreshSatnav();
  }

  $("clearLocker").addEventListener("click", async () => {
    if (!sessionId) return;
    try { await api("/profile?session_id=" + encodeURIComponent(sessionId), { method: "DELETE" }); } catch (_) {}
    refreshLocker();
  });

  $("calcForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target), out = $("calcOut"), btn = $("calcBtn");
    const body = { weight_kg: Number(f.get("weight_kg")), height_cm: Number(f.get("height_cm")), age: Number(f.get("age")),
                   sex: f.get("sex"), activity_level: f.get("activity_level"), goal: f.get("goal") };
    if (body.goal !== "maintain") body.weekly_change_kg = Number(f.get("weekly_change_kg"));
    if (sessionId) body.session_id = sessionId;
    btn.disabled = true;
    out.replaceChildren();
    try {
      const res = await api("/tools/calories", { method: "POST", body: JSON.stringify(body) });
      if (!res.ok) { out.appendChild(el("p", "error", res.status === 422 ? "Check the numbers: weight 30 to 300 kg, height 120 to 230 cm, age 16 to 90." : explain(res))); return; }
      const data = await res.json();
      if (data.result) {
        const fig = el("div", "figure");
        fig.appendChild(el("b", "", data.result.target.toLocaleString("en-GB")));
        fig.appendChild(el("span", "", "kcal a day"));
        out.appendChild(fig);
        out.appendChild(el("p", "sub", "Maintenance about " + data.result.maintenance.toLocaleString("en-GB") + " kcal. Resting needs about " + data.result.bmr.toLocaleString("en-GB") + " kcal."));
        for (const note of data.result.notes || []) out.appendChild(el("p", "", note));
      } else {
        out.appendChild(el("p", "", data.message));
      }
      if (data.safety && data.safety.length) {
        const meta = el("div", "meta");
        for (const s of data.safety) meta.appendChild(el("span", "tag " + s.action, s.label));
        out.appendChild(meta);
      }
      out.appendChild(el("p", "sub", "An estimate, not medical advice."));
    } catch (_) {
      out.appendChild(el("p", "error", "The server can't be reached. Check that it is still running."));
    } finally {
      btn.disabled = false;
    }
  });

  // ---------- login, lock, new chat ----------
  function resetChat() {
    log.replaceChildren();
    sessionId = null;
    statusLine.textContent = "";
    starters.hidden = false;
    addBot(WELCOME, [], false);
    refreshLocker();
  }
  function showLogin(note) {
    apiKey = null; sessionId = null;
    app.hidden = true; actions.hidden = true; login.hidden = false;
    closeDrawer();
    const bar = $("profileBar"); if (bar) bar.hidden = true;
    $("keyInput").value = "";
    $("loginError").textContent = note || "";
    $("calcOut").replaceChildren();
    $("keyInput").focus();
  }

  // ---------- profile selector ----------
  async function loadProfiles() {
    try {
      const res = await api("/profiles");
      if (!res.ok) return ["default"];
      const data = await res.json();
      return data.profiles || ["default"];
    } catch (_) { return ["default"]; }
  }

  function showProfilePicker(profiles) {
    const bar = $("profileBar");
    if (!bar) return;
    const sel = $("profileSelect");
    sel.replaceChildren();
    for (const name of profiles) {
      const opt = el("option", "", name);
      opt.value = name;
      if (name === currentProfile) opt.selected = true;
      sel.appendChild(opt);
    }
    bar.hidden = false;
  }

  function setupProfileEvents() {
    const sel = $("profileSelect");
    if (!sel) return;
    sel.addEventListener("change", () => {
      currentProfile = sel.value;
      const old = sessionId;
      resetChat();
      if (old && apiKey) {
        api("/session/" + encodeURIComponent(old), { method: "DELETE" }).catch(() => {});
      }
    });
    const addBtn = $("profileAdd");
    if (addBtn) {
      addBtn.addEventListener("click", () => {
        const name = prompt("New profile name (letters, numbers, underscores):");
        if (!name) return;
        const clean = name.trim().toLowerCase().replace(/\s+/g, "_").replace(/-/g, "_");
        if (!/^[a-zA-Z0-9_]{1,20}$/.test(clean)) { alert("Invalid name. Use 1-20 letters, numbers or underscores."); return; }
        const sel = $("profileSelect");
        for (const opt of sel.options) { if (opt.value === clean) { sel.value = clean; sel.dispatchEvent(new Event("change")); return; } }
        const opt = el("option", "", clean);
        opt.value = clean;
        sel.appendChild(opt);
        sel.value = clean;
        sel.dispatchEvent(new Event("change"));
      });
    }
  }
  setupProfileEvents();

  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const key = $("keyInput").value.trim();
    if (!key) return;
    const btn = $("loginBtn");
    btn.disabled = true;
    $("loginError").textContent = "";
    apiKey = key;
    try {
      const res = await api("/status");
      if (!res.ok) { apiKey = null; $("loginError").textContent = explain(res); return; }
      showLayers(await res.json());
      $("keyInput").value = "";
      login.hidden = true; app.hidden = false; actions.hidden = false;
      checkTTS();
      const profiles = await loadProfiles();
      currentProfile = profiles.includes(currentProfile) ? currentProfile : profiles[0] || "default";
      showProfilePicker(profiles);
      resetChat();
      msg.focus();
    } catch (_) {
      apiKey = null;
      $("loginError").textContent = "The server can't be reached. Check that it is still running.";
    } finally {
      btn.disabled = false;
    }
  });

  $("lock").addEventListener("click", () => { log.replaceChildren(); showLogin("Locked. Enter your key to carry on."); });
  $("newChat").addEventListener("click", async () => {
    const old = sessionId;
    resetChat();
    if (old && apiKey) {
      try { await api("/session/" + encodeURIComponent(old), { method: "DELETE" }); } catch (_) {}
    }
    // Refresh the profile list in case new profiles were created.
    if (apiKey) loadProfiles().then((p) => showProfilePicker(p));
  });

  // ---------- sending a message ----------
  function setBusy(on) { busy = on; send.disabled = on; msg.disabled = on; if (!on) msg.focus(); }
  msg.addEventListener("input", () => {
    msg.style.height = "auto";
    msg.style.height = Math.min(msg.scrollHeight, 200) + "px";
    $("count").textContent = msg.value.length + " / " + maxChars;
  });
  msg.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("chatForm").requestSubmit(); }
  });
  starters.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip || busy) return;
    msg.value = chip.dataset.text;
    $("chatForm").requestSubmit();
  });

  $("chatForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = msg.value.trim();
    if (!text || busy || !apiKey) return;
    statusLine.textContent = "";
    starters.hidden = true;
    addUser(text);
    msg.value = ""; msg.style.height = "auto"; $("count").textContent = "0 / " + maxChars;
    const lifting = addLifting();
    setBusy(true);
    try {
      const body = { message: text };
      if (sessionId) body.session_id = sessionId;
      if (!sessionId) body.profile_name = currentProfile;
      const res = await api("/chat", { method: "POST", body: JSON.stringify(body) });
      lifting.remove();
      if (!res.ok) {
        if (res.status === 404) sessionId = null;
        if (res.status === 401) { log.replaceChildren(); showLogin(explain(res)); return; }
        statusLine.textContent = explain(res);
        return;
      }
      const data = await res.json();
      sessionId = data.session_id;
      addBot(data.reply, data.safety, data.replaced);
      refreshLocker();
    } catch (_) {
      lifting.remove();
      statusLine.textContent = "The server can't be reached. Check that it is still running.";
    } finally {
      setBusy(false);
    }
  });
})();
