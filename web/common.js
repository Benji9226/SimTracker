// Shared header for every SimTracker page: nav, session picker, and the car / track line.
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));   // text from a friend's file must never be treated as markup

async function api(path) {
  const r = await fetch(path); const j = await r.json();
  if (j.error) throw new Error(j.error);
  return j;
}

// A lap time in seconds as m:ss.mmm.
function lapT(s) {
  if (s == null) return "–";
  const ms = Math.round(s * 1000), m = Math.floor(ms / 60000);
  return m + ":" + ((ms - m * 60000) / 1000).toFixed(3).padStart(6, "0");
}

// The session picker: a dropdown that shows about 5 sessions and scrolls for the rest. The real <select id="sessions"> stays (hidden) as the
// list the rest of the page code reads and sets; this draws it and passes clicks back to it.
const Dd = {
  ROWS: 5,
  init() {
    const sel = $("sessions"), proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
    Object.defineProperty(sel, "value", { get() { return proto.get.call(this); }, set(v) { proto.set.call(this, v); Dd.sync(); } });
    new MutationObserver(() => Dd.sync()).observe(sel, { childList: true });
    $("ddBtn").onclick = e => { e.stopPropagation(); Dd.toggle(); };
    $("ddList").onclick = e => {
      const li = e.target.closest("li[data-v]");
      if (!li) return;
      Dd.toggle(false);
      if (li.dataset.v !== sel.value) { sel.value = li.dataset.v; sel.dispatchEvent(new Event("change")); }
    };
    document.addEventListener("click", e => { if (!e.target.closest("#sessionDd")) Dd.toggle(false); });
    document.addEventListener("keydown", e => {
      if ($("ddList").hidden) return;
      if (e.key === "Escape") { Dd.toggle(false); $("ddBtn").focus(); return; }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Enter") return;
      e.preventDefault();
      const items = [...$("ddList").querySelectorAll("li")];
      let i = items.findIndex(x => x.classList.contains("hot"));
      if (i < 0) i = items.findIndex(x => x.classList.contains("sel"));
      if (e.key === "Enter") { if (items[i]) items[i].click(); return; }
      i = Math.min(Math.max(i + (e.key === "ArrowDown" ? 1 : -1), 0), items.length - 1);
      items.forEach(x => x.classList.remove("hot")); items[i].classList.add("hot"); items[i].scrollIntoView({ block: "nearest" });
    });
    Dd.sync();
  },
  sync() {
    const sel = $("sessions"), list = $("ddList");
    if (!list) return;
    const opts = [...sel.options];
    list.innerHTML = opts.map(o => `<li role="option" data-v="${esc(o.value)}" class="${o.value === sel.value ? "sel" : ""}" title="${esc(o.textContent)}">${esc(o.textContent)}</li>`).join("");
    const cur = opts.find(o => o.value === sel.value) || opts[0];
    $("ddLabel").textContent = cur ? cur.textContent : "No sessions";
  },
  toggle(force) {
    const list = $("ddList"), open = force === undefined ? list.hidden : force;
    list.hidden = !open;
    $("ddBtn").setAttribute("aria-expanded", String(open));
    if (open) {
      const li = list.querySelector("li.sel");
      if (li) list.scrollTop = Math.max(0, li.offsetTop - list.offsetTop - 4);
    }
  },
};

const App = {
  file: null,          // the session that is on screen (the last one that opened successfully)
  pending: null,       // a session that could not be opened yet (the game still has its file locked); retried
  sessions: [], labels: {}, known: "", mtimes: {},

  // page: "laps" | "turns".  onSession(file, refreshOnly) loads a session into the page. It must return false
  // when the session could not be opened, and in that case must leave what is on screen alone.
  start(page, onSession) {
    document.querySelector("header").innerHTML = `
      <div class="bar">
        <h1>SimTracker</h1>
        <nav><a href="/" class="${page === "laps" ? "active" : ""}">Compare laps</a>
             <a href="/turns" class="${page === "turns" ? "active" : ""}">What to practise</a></nav>
        <select id="sessions" hidden></select>
        <div class="dd" id="sessionDd">
          <button type="button" class="dd-btn" id="ddBtn" aria-haspopup="listbox" aria-expanded="false"><span id="ddLabel">Sessions…</span><span class="caret">▾</span></button>
          <ul class="dd-list" id="ddList" role="listbox" hidden></ul>
        </div>
        <button class="btn small-btn" id="manageBtn" title="Delete old telemetry sessions to free up space">Manage sessions…</button>
        <span class="ovl-group" title="Small windows on top of the game (the game must run borderless or windowed)"><span class="ovl-lab">Overlays</span>
          <button class="btn small-btn ovl" data-ovl="pedals" title="Throttle, brake and speed">Pedals</button>
          <button class="btn small-btn ovl" data-ovl="delta" title="How far ahead or behind your best lap of this session you are">Delta bar</button>
          <button class="btn small-btn ovl" data-ovl="sectors" title="Sector times and gaps, last, best and reference lap">Sectors</button></span>
        <span class="ovl-group"><span class="ovl-lab">Voice</span>
          <button class="btn small-btn ovl" data-ovl="spotter" title="A voice that says when a car is beside you, when it is clear, and when a much faster car comes up behind. Silent in qualifying. SimTracker remembers if you left it on">Spotter</button></span>
        <span class="pill" id="status"></span>
        <button class="btn small-btn primary" id="updateBtn" hidden></button>
      </div>
      <div id="notice" class="notice" hidden></div>
      <div id="carline"></div>`;
    if (!$("appFooter")) document.body.insertAdjacentHTML("beforeend", '<footer id="appFooter"></footer>');
    api("/api/status").then(s => {
      const last = s.last ? ` Last check ${new Date(s.last.at).toLocaleString()}: ${s.last.deleted ? `deleted ${s.last.deleted} file${s.last.deleted === 1 ? "" : "s"} (${s.last.freed_mb} MB)` : "nothing to delete"}${s.last.kept ? `, ${s.last.kept} left alone` : ""}.` : "";
      $("appFooter").textContent = `SimTracker ${s.version}. ` + (s.cleanup_days > 0
        ? `Old telemetry is cleaned up automatically: session files not written to for ${s.cleanup_days} days are deleted (your saved laps are kept).`
        : "Automatic telemetry clean-up is off.") + ` Telemetry folder: ${s.folder_files} files, ${s.folder_mb} MB.` + last;
      $("appFooter").insertAdjacentHTML("beforeend", ' <a href="#" id="wnLink">What\'s new</a>');
      $("wnLink").onclick = e => { e.preventDefault(); WhatsNew.openAll(); };
    }).catch(() => {});
    $("sessions").onchange = e => App.choose(e.target.value, onSession);
    Dd.init();
    $("manageBtn").onclick = () => Manage.open(() => App.refresh());
    const overlayShow = r => document.querySelectorAll("button.ovl").forEach(b => b.classList.toggle("on", !!r[b.dataset.ovl]));
    api("/api/overlay").then(overlayShow).catch(() => {});
    document.querySelectorAll("button.ovl").forEach(b => b.onclick = () => {
      const action = b.classList.contains("on") ? "stop" : "start";
      apiPost("/api/overlay", { kind: b.dataset.ovl, action }).then(overlayShow).catch(() => {});
      if (b.dataset.ovl === "spotter" && action === "start")          // making the voice takes a few seconds the first time: see whether it worked
        setTimeout(() => api("/api/overlay").then(r => { overlayShow(r); if (r.problem) alert(r.problem); }).catch(() => {}), 9000);
    });
    Updates.start();
    WhatsNew.start();
    const look = async () => {
      const list = await api("/api/sessions");
      App.sessions = list;
      App.labels = Object.fromEntries(list.map(s => [s.name, s.label || s.name]));
      if (App.pending && !list.some(s => s.name === App.pending)) App.pending = null;
      if (App.pending) {                                   // the new session could not be opened last time: try again
        if (await App.show(App.pending, onSession)) $("sessions").value = App.file;
        App.notice();
      }
      const sig = list.map(s => s.name + s.mtime).join("|");
      if (sig === App.known) return;
      const first = App.known === "";
      App.known = sig;
      const sel = $("sessions");
      sel.innerHTML = list.map(s => `<option value="${esc(s.name)}">${esc(s.label || s.name)}</option>`).join("");
      if (!list.length) {
        if (App.file) { try { sessionStorage.removeItem("simtracker.file"); } catch (e) {} location.reload(); return; }   // the last session was just deleted: start over
        if ($("msg")) $("msg").textContent = "No sessions found. Drive a lap in the game and it will show up here.";
        return;
      }
      sel.value = App.file || list[0].name;
      let want = App.file;
      if (first) { try { want = sessionStorage.getItem("simtracker.file"); } catch (e) {} }
      if (!list.some(s => s.name === want)) want = list[0].name;
      // A new session was saved while you were looking at the latest one: follow it.
      if (!first && App.newest && want === App.file && App.file === App.newest && list[0].name !== App.newest) want = list[0].name;
      App.newest = list[0].name;
      const changed = App.mtimes[want] !== undefined && App.mtimes[want] !== list.find(s => s.name === want).mtime;
      list.forEach(s => App.mtimes[s.name] = s.mtime);
      if (first || want !== App.file) await App.choose(want, onSession);
      else if (changed) await onSession(want, true);       // the session on screen grew: refresh it (if it can't be read right now, the old view stays)
    };
    let looking = null;                                     // opening a big session can take longer than 5 seconds: never look twice at the same time
    const poll = () => looking || (looking = look().finally(() => { looking = null; }));
    App.refresh = async () => {                             // look at the session list again right now
      if (looking) await looking.catch(() => {});
      App.known = "";
      return poll().catch(() => {});
    };
    poll().catch(e => App.status("Error: " + e.message));
    setInterval(() => poll().catch(() => {}), 5000);
  },

  // Load a session into the page. Returns true when it opened; only then does it replace what is on screen.
  async show(file, onSession) {
    let ok = false;
    try { ok = (await onSession(file, false)) !== false; } catch (e) { ok = false; }
    if (!ok) return false;
    App.file = file;
    if (App.pending === file) App.pending = null;
    try { sessionStorage.setItem("simtracker.file", file); } catch (e) {}
    App.carline(file);
    return true;
  },

  async choose(file, onSession) {
    const sel = $("sessions");
    sel.value = file;
    if (await App.show(file, onSession)) { App.notice(); return; }
    App.pending = file;                                    // keep trying; meanwhile show the last session that worked
    if (App.file) {
      sel.value = App.file;
    } else {                                               // nothing on screen yet (e.g. the page was just opened)
      for (const s of App.sessions) {
        if (s.name !== file && await App.show(s.name, onSession)) { sel.value = s.name; break; }
      }
    }
    App.notice();
  },

  notice() {
    const box = $("notice");
    if (!box) return;
    if (!App.pending) { box.hidden = true; return; }
    const wanted = App.labels[App.pending] || "the new session";
    const shown = App.file ? (App.labels[App.file] || "your previous session") : null;
    box.textContent = `${wanted} can't be opened yet: the game is probably still setting it up, so the file is locked. ` +
      (shown ? `Showing ${shown} for now. ` : "") + "This page checks again every few seconds and switches over by itself.";
    box.hidden = false;
  },

  async carline(file) {
    try {
      const { info } = await api("/api/info?file=" + encodeURIComponent(file));
      if (file !== App.file) return;                        // another session was opened meanwhile
      $("carline").innerHTML =
        `<span class="car">${esc(info.car_model || info.car || "Unknown car")}</span>` +
        (info.car_class ? `<span class="badge">${esc(info.car_class)}</span>` : "") +
        `<span class="track">${esc(info.track || "")}${info.layout && info.layout !== info.track ? " – " + esc(info.layout) : ""}</span>` +
        `<span class="pill">${esc([info.session_type, info.recorded].filter(Boolean).join(" · "))}</span>`;
    } catch (e) { /* keep the line that is there */ }
  },

  status(t) { if ($("status")) $("status").textContent = t; },
};

// POST some JSON (save a lap, rename a turn ...). Throws the server's error message.
async function apiPost(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (j.error) throw new Error(j.error);
  return j;
}

// Click a turn name to rename it. Names are saved with the track, so they stay for every session.
async function renameTurn(number, current, after) {
  const name = prompt("Name for this turn (leave empty to go back to the default):", current);
  if (name === null) return;
  try { await apiPost("/api/turns/rename", { file: App.file, number, name }); await after(); }
  catch (e) { alert("Could not rename: " + e.message); }
}

const shortDate = d => { const t = new Date(String(d).slice(0, 10)); return isNaN(t) ? "" : t.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }); };

// Plotly's hover box is white with grey text by default. This gives it the page's own colours (dark or light).
const CHART_FONT = '"Bahnschrift", "Segoe UI", system-ui, sans-serif';
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function hoverStyle() {
  return { bgcolor: "#050e18", bordercolor: cssVar("--a"), font: { family: CHART_FONT, color: cssVar("--text"), size: 12 }, namelength: -1 };   // namelength -1: never cut the lap name short
}

// The look of the charts (Plotly): the same fonts and colours as the pages. chartBase() is the start of a layout, chartAxis() one axis.
function chartBase() {
  return { paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(2,10,18,.62)", font: { family: CHART_FONT, color: cssVar("--text"), size: 12 }, hoverlabel: hoverStyle() };
}
function chartAxis(o = {}) {
  const { title, ...rest } = o;
  return { gridcolor: "rgba(0,229,255,.075)", zerolinecolor: "rgba(0,229,255,.4)", linecolor: "#14465f", ticks: "outside", ticklen: 4, tickcolor: "#14465f",
    tickfont: { family: CHART_FONT, size: 11, color: cssVar("--dim") }, automargin: true,
    title: title ? { text: String(title).toUpperCase(), font: { family: CHART_FONT, size: 10, color: "#37c8e0" }, standoff: 8 } : undefined, ...rest };
}

// "Manage sessions": a window to delete old telemetry sessions (every run of each) from the game's Telemetry folder.
const Manage = {
  rows: [],
  async open(after) {
    let dlg = $("manage");
    if (!dlg) {
      document.body.insertAdjacentHTML("beforeend", `<dialog id="manage">
        <h3>Manage sessions</h3>
        <p class="small">Tick the sessions you no longer need and delete them to free up disk space. Your personal best for each track and car is checked and kept first, and laps you saved are never touched. This can't be undone.</p>
        <div class="mrow"><button class="btn small-btn" data-pick="old7">Tick older than 7 days</button>
          <button class="btn small-btn" data-pick="old1">Tick older than 1 day</button>
          <button class="btn small-btn" data-pick="all">Tick all but the newest</button>
          <button class="btn small-btn" data-pick="none">Clear</button></div>
        <div class="mlist"><table><tbody id="manageRows"></tbody></table></div>
        <p class="small" id="manageMsg"></p>
        <div class="mrow"><button class="btn danger" id="manageDelete" disabled>Delete ticked</button>
          <button class="btn" id="manageClose">Close</button></div>
      </dialog>`);
      dlg = $("manage");
      dlg.querySelectorAll("[data-pick]").forEach(b => b.onclick = () => Manage.pick(b.dataset.pick));
      $("manageClose").onclick = () => dlg.close();
      $("manageDelete").onclick = () => Manage.remove();
      $("manageRows").onchange = () => Manage.count();
    }
    Manage.after = after;
    $("manageMsg").textContent = "";
    dlg.showModal();
    await Manage.load();
  },

  async load() {
    try { Manage.rows = await api("/api/sessions?all=1"); }
    catch (e) { $("manageMsg").textContent = "Could not read the session list: " + e.message; return; }
    $("manageRows").innerHTML = Manage.rows.map((s, i) => {
      const when = new Date(s.mtime * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      return `<tr><td><input type="checkbox" data-i="${i}" id="mc${i}"></td>
        <td><label for="mc${i}">${esc(s.label)}${i === 0 ? ' <span class="pill">newest</span>' : ""}</label></td>
        <td class="num pill">${when}</td><td class="num pill">${(s.bytes / 1048576).toFixed(1)} MB</td></tr>`;
    }).join("") || '<tr><td class="small">No sessions in the Telemetry folder.</td></tr>';
    Manage.count();
  },

  boxes() { return [...document.querySelectorAll("#manageRows input[type=checkbox]")]; },

  pick(how) {
    const now = Date.now() / 1000, days = how === "old7" ? 7 : how === "old1" ? 1 : 0;
    Manage.boxes().forEach(b => {
      const s = Manage.rows[+b.dataset.i];
      b.checked = how === "none" ? false : +b.dataset.i > 0 && (how === "all" || s.mtime < now - days * 86400);
    });
    Manage.count();
  },

  count() {
    const on = Manage.boxes().filter(b => b.checked);
    const mb = on.reduce((t, b) => t + Manage.rows[+b.dataset.i].bytes, 0) / 1048576;
    $("manageDelete").disabled = !on.length;
    $("manageDelete").textContent = on.length ? `Delete ${on.length} session${on.length === 1 ? "" : "s"} (${mb.toFixed(1)} MB)` : "Delete ticked";
  },

  async remove() {
    const names = Manage.boxes().filter(b => b.checked).map(b => Manage.rows[+b.dataset.i].name);
    if (!names.length || !confirm(`Delete ${names.length} telemetry session${names.length === 1 ? "" : "s"} from disk? This can't be undone.`)) return;
    $("manageDelete").disabled = true;
    $("manageMsg").textContent = "Deleting…";
    try {
      const r = await apiPost("/api/sessions/delete", { names });
      $("manageMsg").textContent = `Deleted ${r.deleted} session${r.deleted === 1 ? "" : "s"} (${r.freed_mb} MB freed).` +
        (r.failed.length ? " Not deleted: " + r.failed.map(f => `${f.name} (${f.reason})`).join("; ") : "");
    } catch (e) { $("manageMsg").textContent = "Could not delete: " + e.message; }
    await Manage.load();
    if (Manage.after) Manage.after();
  },
};

// "What's new": a window with the notes of the version you just got, shown once (and from the link at the bottom of every page).
const WhatsNew = {
  async start() {
    try { const d = await api("/api/whatsnew"); if (d.show) WhatsNew.open(d, true); } catch (e) {}
  },
  async openAll() {
    try { WhatsNew.open(await api("/api/whatsnew?all=1"), false); } catch (e) {}
  },
  open(d, first) {
    if ($("whatsnew")) return;
    const sections = d.notes.map(n => `<section><h4><span class="wn-ver">v${esc(n.version)}</span> ${esc(n.title)}</h4>` +
      n.items.map(i => `<div class="wn-item"><b>${esc(i.title)}</b><p>${esc(i.text)}</p></div>`).join("") + "</section>").join("");
    document.body.insertAdjacentHTML("beforeend", `<dialog id="whatsnew"><div class="wn-head"><div class="wn-tag">${first ? "UPDATED" : "RELEASE NOTES"}</div>
      <h3>What's new in SimTracker <span>v${esc(d.version)}</span></h3></div><div class="wn-body">${sections}</div>
      <div class="wn-foot"><button class="btn primary" id="wnClose">Got it</button></div></dialog>`);
    const dlg = $("whatsnew");
    const done = () => { if (first) apiPost("/api/whatsnew/seen", {}).catch(() => {}); dlg.remove(); };
    $("wnClose").onclick = () => dlg.close();
    dlg.addEventListener("close", done);
    dlg.showModal();
  },
};

// "Update application": shown in the top right corner when a newer version is published. Pressing it closes the program,
// downloads the new version and starts it again; this page waits for it and reloads itself.
const Updates = {
  info: null,
  async start() {
    try { Updates.info = await api("/api/update"); } catch (e) { return; }
    Updates.show();
    setTimeout(() => Updates.start(), 30 * 60 * 1000);          // (the program itself looks online every few hours)
  },
  show() {
    const b = $("updateBtn"), i = Updates.info;
    if (!b || !i || !i.available || !i.can_install) { if (b) b.hidden = true; return; }
    b.textContent = `Update to ${i.latest}`;
    b.title = `A new version (${i.latest}) is available. You have ${i.current}.` + (i.notes ? "\n\n" + i.notes : "");
    b.hidden = false;
    b.onclick = Updates.install;
  },
  async install() {
    const i = Updates.info;
    if (!confirm(`Update SimTracker from ${i.current} to ${i.latest}?\n\nThe program closes, downloads the new version and starts again by itself. Your laps and settings are kept. This takes about a minute.`)) return;
    const b = $("updateBtn");
    b.disabled = true; b.textContent = "Downloading…";
    try { await apiPost("/api/update/install", {}); }
    catch (e) { b.disabled = false; b.textContent = `Update to ${i.latest}`; alert(e.message); return; }
    b.textContent = "Restarting…";
    document.body.insertAdjacentHTML("beforeend", '<div id="updating"><div>Updating SimTracker…<br><span>Please wait. This page reloads by itself when the new version is ready.</span></div></div>');
    const started = Date.now();
    const wait = async () => {
      try { const s = await api("/api/status"); if (s.version !== i.current) { location.reload(); return; } } catch (e) {}
      if (Date.now() - started > 180000) { $("updating").innerHTML = "<div>This is taking longer than expected.<br><span>If SimTracker did not open again, start it from the file SimTracker.exe.</span></div>"; return; }
      setTimeout(wait, 2000);
    };
    setTimeout(wait, 4000);
  },
};
