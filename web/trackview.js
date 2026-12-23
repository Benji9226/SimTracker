// The big track view of the Compare laps page: a zoomable map with both racing lines, and the playback of the two laps.
// It draws the comparison that is on that page (S, in laps.html).
const TV = {
  d: null,                                    // the comparison being drawn
  box: null, home: null, vb: null,            // the part of the map you asked to see, the whole map, and what is really on screen (box in the window's shape)
  ctx: null, norm: null, pos: null,           // what drawLines needs, the direction across the track at every point, and where the lines were drawn
  drag: null, gapAt: null, cur: {}, lastK: null, raf: 0,
  colour: { speed: v => `hsl(${(240 * (1 - v)).toFixed(0)} 85% 55%)`,
            brake: v => `rgb(${(90 + 165 * v).toFixed(0)} ${(90 - 40 * v).toFixed(0)} ${(95 - 45 * v).toFixed(0)})`,
            throttle: v => `rgb(${(90 - 40 * v).toFixed(0)} ${(95 + 120 * v).toFixed(0)} ${(100 - 20 * v).toFixed(0)})`,
            room: v => `hsl(${(120 * v).toFixed(0)} 80% 50%)` },          // red at the edge, green with 6 m or more to spare

  async open() {
    if (!S.last) return;
    TV.play.t = 0; TV.follow = null; TV.stop();
    $("tv").showModal();
    $("tvTitle").textContent = "Track view · " + ($("mapTitle").textContent.replace(/^Track layout · /, "") || "");
    if (S.edgesFor !== S.file) {
      const file = S.file;
      let edges = null;
      try { edges = (await api("/api/edges?file=" + encodeURIComponent(file))).edges; } catch (e) { /* drawn without the track surface */ }
      if (file === S.file) { S.edges = edges; S.edgesFor = file; }
    }
    TV.render(true);
  },

  render(fit) {
    const d = S.last, svg = $("tvSvg");
    if (!d) return;
    const ref = d.ref, chk = d.single ? null : d.other, mode = $("tvColor").value;
    const hasRef = ref.x && ref.y, hasChk = chk && chk.x && chk.y;
    TV.d = d;
    const P = (l, i) => [l.x[i], -l.y[i]];                  // (x east, y north) -> screen (x, -y)
    const all = [];
    for (const l of [hasRef ? ref : null, hasChk ? chk : null]) if (l) for (let i = 0; i < l.x.length; i++) if (l.x[i] != null && l.y[i] != null) all.push(P(l, i));
    if (!all.length) { svg.innerHTML = ""; $("tvLegend").innerHTML = "<p class='small'>The laps you picked have no racing line (the game's GPS channels are missing, or a saved lap from an older version).</p>"; return; }
    let h = "";
    // the surface of the track: a filled strip wherever both edges are known
    const E = S.edges;
    if (E && $("tvEdges").checked) {
      let a = [], b = [];
      const flush = () => { if (a.length > 1) h += `<polygon class="surface" points="${a.concat(b.reverse()).join(" ")}"/>`; a = []; b = []; };
      for (let i = 0; i < E.left.length; i++) {
        const L = E.left[i], R = E.right[i];
        if (L && R) { a.push(L[0] + "," + -L[1]); b.push(R[0] + "," + -R[1]); } else flush();
      }
      flush();
    }
    // ranges for the colour scales (the same for both laps, so they can be compared)
    const rng = k => { let lo = 1e9, hi = -1e9; for (const l of [ref, chk]) if (l && l[k]) for (const v of l[k]) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } return [lo, hi]; };
    const [s0, s1] = rng("speed");
    const val = (l, i) => mode === "speed" ? (l.speed[i] - s0) / Math.max(1e-9, s1 - s0)
      : mode === "room" ? (l.edge && l.lateral && l.edge[i] != null && l.lateral[i] != null ? Math.max(0, Math.min(1, Math.abs(l.edge[i] - l.lateral[i]) / 6)) : 0.5)
      : Math.max(0, Math.min(1, l[mode][i]));
    const showRef = $("tvRef").checked && hasRef, showChk = $("tvChk").checked && hasChk;
    TV.ctx = { ref, chk, hasRef, hasChk, showRef, showChk, mode, val };
    TV.norm = null; TV.lastK = null;
    h += '<g id="tvLines"></g>';                            // the racing lines (drawn by drawLines, because their spacing depends on the zoom)
    // start / finish and the pointer markers
    const base = hasRef ? ref : chk;
    const f0 = P(base, 0), f1 = P(base, Math.min(3, base.x.length - 1));
    let a0 = null, a1 = null;
    if (E && E.left[0] && E.right[0]) { a0 = [E.left[0][0], -E.left[0][1]]; a1 = [E.right[0][0], -E.right[0][1]]; }
    else {                                                  // no edges known there: a 14 m line across the direction of travel
      const dx = f1[0] - f0[0], dy = f1[1] - f0[1], n = Math.hypot(dx, dy) || 1, px = -dy / n * 7, py = dx / n * 7;
      a0 = [f0[0] + px, f0[1] + py]; a1 = [f0[0] - px, f0[1] - py];
    }
    h += `<line class="sf" x1="${a0[0]}" y1="${a0[1]}" x2="${a1[0]}" y2="${a1[1]}"><title>Start / finish line</title></line>`;
    h += `<text class="sflab" id="tvSF" x="${a1[0]}" y="${a1[1]}" dx="6" dy="-6" font-size="12">Start / finish</text>`;
    h += `<circle class="mark" id="tvMRef" r="5" fill="#00e5ff" visibility="hidden"/><circle class="mark" id="tvMChk" r="5" fill="#ff5a36" visibility="hidden"/><text id="tvGap" class="gaplab" x="0" y="0" font-size="13" visibility="hidden"></text>`;
    svg.innerHTML = `<g id="tvG">${h}</g>`;
    // legend
    const nameRef = d.single ? targetLabel(true) : targetLabel(false).replace(" (target)", ""), nameChk = checkName();
    const sw = (c, w, dash) => `<span class="sw" style="border-top-width:${w}px;border-color:${c};${dash ? "border-top-style:dashed" : ""}"></span>`;
    let lg = "";
    if (mode === "lap") lg += `<div class="lg">${sw("#00e5ff", 3)} ${esc(nameRef)} <span class="small" style="margin:0">(reference)</span></div>` + (d.single ? "" : `<div class="lg">${sw("#ff5a36", 3)} ${esc(nameChk)} <span class="small" style="margin:0">(checking)</span></div>`);
    else {
      const [lo, hi] = mode === "speed" ? [s0, s1] : [0, 1];
      const grad = [0, .25, .5, .75, 1].map(v => TV.colour[mode](v)).join(",");
      lg += `<div class="lg">${sw("#00e5ff", 4)} ${esc(nameRef)} <span class="small" style="margin:0">reference</span></div>` + (d.single ? "" : `<div class="lg">${sw("#ff5a36", 4)} ${esc(nameChk)} <span class="small" style="margin:0">checking</span></div>`) +
        (d.single ? "" : `<p class="small" style="margin:2px 0 6px">The two laps run side by side (the reference on the left, in the direction of travel) so you can compare their colours. Zoom in and they move to where they really were.</p>`) +
        `<div class="scale" style="background:linear-gradient(90deg,${grad})"></div><div class="scalelab"><span>${mode === "speed" ? lo.toFixed(0) + " km/h" : mode === "room" ? "at the edge" : "none"}</span><span>${mode === "speed" ? hi.toFixed(0) + " km/h" : mode === "room" ? "6 m+ to spare" : "full " + mode}</span></div>`;
    }
    lg += `<div class="lg">${sw("var(--good)", 4)} start / finish line</div>`;
    if (E && $("tvEdges").checked) lg += `<div class="lg"><span class="sw" style="border-top:8px solid var(--panel);outline:1px solid #2b8db0"></span> track surface · from ${E.laps_used} lap${E.laps_used === 1 ? "" : "s"}</div>`;
    if (!hasRef && !d.single) lg += `<p class="small">The reference lap has no racing line (a saved lap from an older version).</p>`;
    if (!hasChk && !d.single) lg += `<p class="small">The checked lap has no racing line.</p>`;
    $("tvLegend").innerHTML = lg;
    // view box
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const [x, y] of all) { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); }
    const pad = 0.04 * Math.max(x1 - x0, y1 - y0);
    TV.home = { x: x0 - pad, y: y0 - pad, w: x1 - x0 + 2 * pad, h: y1 - y0 + 2 * pad };
    if (fit || !TV.box) TV.box = { ...TV.home };
    TV.apply();
    TV.hudInit();
    TV.frame();
  },

  // The two laps are drawn as parallel strips that are never closer than 7 px (centre to centre), so the difference
  // between them can be seen when zoomed out. Where they are really further apart than that (or when zoomed in) they are
  // drawn where they truly are. In "Lap" colours (blue / red) they are not moved.
  drawLines() {
    const c = TV.ctx, g = $("tvLines"), svg = $("tvSvg");
    if (!c || !g || !TV.vb) return;
    const k = TV.vb.w / Math.max(1, svg.getBoundingClientRect().width);               // metres per pixel
    TV.lastK = k;
    const colourMode = c.mode !== "lap";
    const base = c.hasRef ? c.ref : c.chk, n = base.x.length;
    if (!TV.norm) {                                                                   // direction across the track, on the screen
      const nx = new Array(n).fill(0), ny = new Array(n).fill(0);
      for (let i = 0; i < n; i++) {
        const a = Math.max(0, i - 1), b = Math.min(n - 1, i + 1);
        if (base.x[a] == null || base.x[b] == null) continue;
        const tx = base.x[b] - base.x[a], ty = -(base.y[b] - base.y[a]), L = Math.hypot(tx, ty) || 1;
        nx[i] = -ty / L; ny[i] = tx / L;
      }
      TV.norm = [nx, ny];
    }
    const [nx, ny] = TV.norm;
    const both = c.showRef && c.showChk && colourMode, minSep = both ? 7 * k : 0;
    const pr = [], pc = [];
    for (let i = 0; i < n; i++) {
      let r = c.hasRef && c.ref.x[i] != null ? [c.ref.x[i], -c.ref.y[i]] : null;
      let q = c.hasChk && c.chk.x[i] != null ? [c.chk.x[i], -c.chk.y[i]] : null;
      if (r && q && minSep) {
        const d = (q[0] - r[0]) * nx[i] + (q[1] - r[1]) * ny[i];
        if (Math.abs(d) < minSep) {
          const sg = d >= 0 ? 1 : -1, shift = (minSep - Math.abs(d)) / 2;
          r = [r[0] - sg * shift * nx[i], r[1] - sg * shift * ny[i]];
          q = [q[0] + sg * shift * nx[i], q[1] + sg * shift * ny[i]];
        }
      }
      pr.push(r); pc.push(q);
    }
    TV.pos = { ref: pr, chk: pc };
    const width = colourMode ? 4 : 2.5;
    const draw = (l, p, show, solid) => {
      if (!show || !l) return "";
      let out = "";
      for (let i = 0; i < n - 1; i++) {
        if (!p[i] || !p[i + 1]) continue;
        const col = colourMode ? TV.colour[c.mode](c.val(l, i)) : solid;
        out += `<line class="seg" x1="${p[i][0]}" y1="${p[i][1]}" x2="${p[i + 1][0]}" y2="${p[i + 1][1]}" stroke="${col}" stroke-width="${width}"/>`;
      }
      return out;
    };
    g.innerHTML = draw(c.ref, pr, c.showRef, "#00e5ff") + draw(c.chk, pc, c.showChk, "#ff5a36");
  },

  apply() {
    const svg = $("tvSvg"), b = TV.box, r = svg.getBoundingClientRect();
    const asp = r.width / Math.max(1, r.height);                 // keep the picture undistorted: widen the box to the window's shape
    let w = b.w, h = b.h;
    if (w / h < asp) w = h * asp; else h = w / asp;
    svg.setAttribute("viewBox", `${b.x - (w - b.w) / 2} ${b.y - (h - b.h) / 2} ${w} ${h}`);
    TV.vb = { x: b.x - (w - b.w) / 2, y: b.y - (h - b.h) / 2, w, h };
    const sf = $("tvSF"); if (sf) { const k = w / Math.max(1, r.width); sf.setAttribute("font-size", (12 * k).toFixed(4)); sf.setAttribute("dx", (6 * k).toFixed(4)); sf.setAttribute("dy", (-6 * k).toFixed(4)); }
    TV.markerSize();
    const kk = w / Math.max(1, r.width);
    if (TV.ctx && (TV.lastK == null || Math.abs(kk / TV.lastK - 1) > 0.01)) {
      if (TV.lastK == null) TV.drawLines();
      else if (!TV.raf) TV.raf = requestAnimationFrame(() => { TV.raf = 0; TV.drawLines(); });
    }
  },

  // the gap between the laps as a number at a spot of the map (hidden when there is no gap or no spot)
  showGap(gap, at) {
    const g = $("tvGap"); if (!g) return;
    if (gap == null || !at) { g.setAttribute("visibility", "hidden"); return; }
    const same = Math.abs(gap) < 0.005;
    g.textContent = same ? "0.00 s" : (gap > 0 ? "+" : "\u2212") + Math.abs(gap).toFixed(2) + " s";
    g.setAttribute("fill", same ? "#cfd3de" : gap > 0 ? "#ff8a80" : "#6be3a2");            // behind: red, ahead: green
    TV.gapAt = at; TV.placeGap(); g.setAttribute("visibility", "visible");
  },

  placeGap() {
    const g = $("tvGap"), r = $("tvSvg").getBoundingClientRect();
    if (!g || !TV.gapAt || !TV.vb || !r.width) return;
    const k = TV.vb.w / r.width;
    g.setAttribute("x", TV.gapAt[0] + 11 * k); g.setAttribute("y", TV.gapAt[1] - 9 * k);
    g.setAttribute("font-size", (14 * k).toFixed(4)); g.setAttribute("stroke-width", (4 * k).toFixed(4));
  },

  markerSize() {
    const r = $("tvSvg").getBoundingClientRect(); if (!TV.vb || !r.width) return;
    const k = TV.vb.w / r.width;
    for (const id of ["tvMRef", "tvMChk"]) { const m = $(id); if (m) m.setAttribute("r", (5 * k).toFixed(4)); }
    TV.placeGap();
  },

  toWorld(ev) {
    const r = $("tvSvg").getBoundingClientRect(), v = TV.vb;
    return [v.x + (ev.clientX - r.left) / r.width * v.w, v.y + (ev.clientY - r.top) / r.height * v.h];
  },

  zoom(ev, factor) {
    const v = TV.vb, b = TV.box;
    const [wx, wy] = TV.follow ? [v.x + v.w / 2, v.y + v.h / 2] : TV.toWorld(ev);        // while following, zoom around the car in the middle
    const nw = Math.max(TV.home.w / 400, Math.min(TV.home.w * 3, v.w * factor)), k = nw / v.w;
    const nx = wx - (wx - v.x) * k, ny = wy - (wy - v.y) * k;
    TV.box = { x: nx, y: ny, w: v.w * k, h: v.h * k };
    TV.apply();
  },

  hover(ev) {
    const d = TV.d; if (!d || TV.play.on) return;
    const [wx, wy] = TV.toWorld(ev), p = TV.pos && (TV.pos.ref.some(v => v) ? TV.pos.ref : TV.pos.chk);
    if (!p) return;
    let best = -1, bd = 1e18;
    for (let i = 0; i < p.length; i++) { if (!p[i]) continue; const dx = p[i][0] - wx, dy = p[i][1] - wy, q = dx * dx + dy * dy; if (q < bd) { bd = q; best = i; } }
    const r = $("tvSvg").getBoundingClientRect();
    if (best < 0 || Math.sqrt(bd) > 40 * TV.vb.w / r.width) { TV.mark(null); return; }     // not near the line (40 px)
    TV.mark(best);
  },

  mark(i) {
    if (TV.play.on) return;
    const d = TV.d, rd = $("tvRead");
    if (i != null && d) {                                      // the widgets show the inputs at this spot of the track
      TV.hudSet("hudRef", TV.valuesAt(d.ref, i, 0));
      if (!d.single) TV.hudSet("hudChk", TV.valuesAt(d.other, i, 0));
    }
    const mr = $("tvMRef"), mc = $("tvMChk");
    if (i == null || !d) { if (mr) mr.setAttribute("visibility", "hidden"); if (mc) mc.setAttribute("visibility", "hidden"); TV.showGap(null); rd.textContent = "Move the pointer over the track."; return; }
    const one = (p, m) => { if (!m) return; if (p && p[i]) { m.setAttribute("cx", p[i][0]); m.setAttribute("cy", p[i][1]); m.setAttribute("visibility", "visible"); } else m.setAttribute("visibility", "hidden"); };
    one(TV.pos && TV.pos.ref, mr); one(d.single ? null : TV.pos && TV.pos.chk, mc);
    TV.showGap(!d.single && d.delta ? d.delta[i] : null, TV.pos && TV.pos.chk[i]);       // the time gap at that spot, beside the checked lap's dot
    const side = l => l && l.lateral && l.lateral[i] != null ? (Math.abs(l.lateral[i]) < 0.05 ? "on the centre" : Math.abs(l.lateral[i]).toFixed(1) + " m " + (l.lateral[i] > 0 ? "right" : "left") + " of centre") : "–";
    const room = l => l && l.lateral && l.edge && l.edge[i] != null && l.lateral[i] != null ? Math.abs(l.edge[i] - l.lateral[i]).toFixed(1) + " m to the edge" : "";
    const row = (c, name, l) => `<tr><td style="color:${c}">●</td><td>${esc(name)}</td></tr><tr><td></td><td>${l.speed ? l.speed[i].toFixed(0) + " km/h" : ""} · brake ${(l.brake[i] * 100).toFixed(0)}% · throttle ${(l.throttle[i] * 100).toFixed(0)}%<br>${side(l)}${room(l) ? " · " + room(l) : ""}</td></tr>`;
    rd.innerHTML = `<b>${Math.round(d.dist[i])} m</b> into the lap<table>${row("#00e5ff", d.single ? "Lap " + S.target : "Reference", d.ref)}${d.single ? "" : row("#ff5a36", checkName(), d.other)}</table>`;
  },

  // ---------------------------------------------------------------- playback: both laps in real time, each at its own pace
  play: { t: 0, on: false, raf: 0, last: 0, speed: 1 },

  duration() {
    const d = TV.d; if (!d) return 0;
    const end = l => l && l.time && l.time.length ? l.time[l.time.length - 1] : 0;
    return Math.max(end(d.ref), d.single ? 0 : end(d.other));
  },

  // where in a lap's own time array is time t: {i, f} so that the moment lies between point i and i + 1
  locate(time, t) {
    const n = time.length;
    if (t <= time[0]) return { i: 0, f: 0 };
    if (t >= time[n - 1]) return { i: n - 2, f: 1 };
    let lo = 0, hi = n - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (time[mid] <= t) lo = mid; else hi = mid; }
    const span = time[hi] - time[lo];
    return { i: lo, f: span > 0 ? (t - time[lo]) / span : 0 };
  },

  lerp(a, b, f) { return a == null ? b : b == null ? a : a + (b - a) * f; },

  hudInit() {
    const d = TV.d, box = $("tvHud");
    if (!d) { box.innerHTML = ""; return; }
    const wheel = id => `<svg class="wheel" viewBox="0 0 60 60" aria-hidden="true"><g id="${id}Wheel">
        <circle cx="30" cy="30" r="25" fill="none" stroke="currentColor" stroke-width="5"/>
        <circle cx="30" cy="30" r="6" fill="currentColor"/>
        <line x1="6" y1="33" x2="24" y2="31" stroke="currentColor" stroke-width="5" stroke-linecap="round"/>
        <line x1="54" y1="33" x2="36" y2="31" stroke="currentColor" stroke-width="5" stroke-linecap="round"/>
        <line x1="30" y1="36" x2="30" y2="52" stroke="currentColor" stroke-width="5" stroke-linecap="round"/>
        <rect x="27" y="2" width="6" height="9" rx="2" fill="#ffb84d"/></g></svg>`;
    const card = (id, colour, who, name, final) => `<div class="hud" id="${id}" style="border-left-color:${colour}" title="Click to make the map follow this lap">
        <span class="follow">following</span>
        <div class="hname">${who}<b title="${esc(name)}">${esc(name)}</b><div class="hlap" title="The lap's time">${lapT(final)}</div><div class="hrun" id="${id}Run">0:00.0 now</div></div>
        ${wheel(id)}
        <div><div class="hspeed"><b id="${id}Speed">–</b><small>km/h</small></div><div class="steerval" id="${id}Steer">&nbsp;</div></div>
        <div class="bars"><div class="bar brk"><i id="${id}Brk"></i><span>BRAKE</span><em id="${id}BrkN">0%</em></div>
          <div class="bar thr"><i id="${id}Thr"></i><span>THROTTLE</span><em id="${id}ThrN">0%</em></div></div></div>`;
    const nameRef = d.single ? "Lap " + S.target : targetLabel(false).replace(" (target)", "");
    const refFinal = isSaved(S.target) ? (savedInfo(S.target) || {}).lap_time : (lapInfo(S.target) || {}).time;
    const chkFinal = checkTime();
    TV.final = { ref: refFinal, chk: chkFinal };
    box.innerHTML = card("hudRef", "#00e5ff", "Reference", nameRef, refFinal) + (d.single ? "" : card("hudChk", "#ff5a36", "Checking", checkName(), chkFinal));
    $("hudRef").onclick = () => TV.setFollow(TV.follow === "ref" ? null : "ref");
    if ($("hudChk")) $("hudChk").onclick = () => TV.setFollow(TV.follow === "chk" ? null : "chk");
    TV.markFollow();
  },

  // the map follows one of the two laps (its dot stays in the middle), or nothing
  follow: null,
  setFollow(who) { TV.follow = who; TV.markFollow(); TV.frame(); },
  markFollow() {
    for (const [who, id] of [["ref", "hudRef"], ["chk", "hudChk"]]) { const el = $(id); if (el) el.classList.toggle("following", TV.follow === who); }
  },

  // put numbers into one widget. v = {speed, steer, brake, throttle} or null
  hudSet(id, v) {
    const g = $(id + "Wheel"); if (!g || !v) return;
    const steer = v.steer;                                   // the game gives steering as a percentage of full lock (+ = right)
    const deg = Math.max(-300, Math.min(300, steer * 2.7));  // drawn as if full lock were about 270 degrees of wheel
    g.setAttribute("transform", `rotate(${deg.toFixed(1)} 30 30)`);
    $(id + "Speed").textContent = v.speed.toFixed(0);
    $(id + "Steer").textContent = Math.abs(steer) < 1 ? "straight" : (steer > 0 ? "right " : "left ") + Math.abs(steer).toFixed(0) + "%";
    $(id + "Brk").style.width = (v.brake * 100).toFixed(0) + "%"; $(id + "BrkN").textContent = (v.brake * 100).toFixed(0) + "%";
    $(id + "Thr").style.width = (v.throttle * 100).toFixed(0) + "%"; $(id + "ThrN").textContent = (v.throttle * 100).toFixed(0) + "%";
  },

  valuesAt(l, i, f) {                                          // a lap's inputs between point i and i + 1
    const j = Math.min(i + 1, l.speed.length - 1);
    return { speed: TV.lerp(l.speed[i], l.speed[j], f), steer: TV.lerp(l.steer[i], l.steer[j], f),
             brake: TV.lerp(l.brake[i], l.brake[j], f), throttle: TV.lerp(l.throttle[i], l.throttle[j], f) };
  },

  // show the moment t (seconds from the start of both laps): the two dots, the two widgets, the gap between the laps
  frame() {
    const d = TV.d, T = TV.duration(); if (!d || !TV.pos) return;
    const t = TV.play.t, fmt = x => { const m = Math.floor(x / 60); return m + ":" + (x - m * 60).toFixed(1).padStart(4, "0"); };
    TV.cur = {};
    const one = (key, l, pos, markerId, hudId) => {
      const m = $(markerId); if (!l || !l.time || !pos) { if (m) m.setAttribute("visibility", "hidden"); return; }
      const { i, f } = TV.locate(l.time, t), a = pos[i], b = pos[Math.min(i + 1, pos.length - 1)] || a;
      if (m && a) {
        const x = TV.lerp(a[0], b[0], f), y = TV.lerp(a[1], b[1], f);
        m.setAttribute("cx", x); m.setAttribute("cy", y); m.setAttribute("visibility", "visible"); TV.cur[key] = [x, y];
      }
      TV.hudSet(hudId, TV.valuesAt(l, i, f));
      const end = l.time[l.time.length - 1], fin = TV.final && TV.final[key], run = $(hudId + "Run");
      if (run) run.textContent = (t >= end && fin != null ? lapT(fin) + " finished" : fmt(Math.min(t, end)) + " now");
    };
    one("ref", d.ref, TV.pos.ref, "tvMRef", "hudRef");
    if (!d.single) one("chk", d.other, TV.pos.chk, "tvMChk", "hudChk");
    // the gap, as a number beside the checked lap's dot: how much later it reaches the spot where the reference is right now
    // (+ = behind the reference, - = ahead of it)
    let gap = null;
    if (!d.single && d.delta && d.ref.time) {
      const { i, f } = TV.locate(d.ref.time, t), j = Math.min(i + 1, d.delta.length - 1);
      gap = TV.lerp(d.delta[i], d.delta[j], f);
    }
    TV.showGap(gap, TV.cur.chk);
    if (TV.follow && TV.cur[TV.follow] && TV.vb) {                                // keep the followed car in the middle of the map
      const [x, y] = TV.cur[TV.follow], v = TV.vb;
      TV.box = { x: x - v.w / 2, y: y - v.h / 2, w: v.w, h: v.h };
      TV.apply();
    }
    $("tvClock").textContent = fmt(t) + " / " + fmt(T);
    $("tvSlider").value = T > 0 ? Math.round(t / T * 1000) : 0;
    $("tvPlay").innerHTML = TV.play.on ? "&#10074;&#10074; Pause" : (t >= T && T > 0 ? "&#8635; Replay" : "&#9654; Play");
  },

  playToggle() {
    const P = TV.play, T = TV.duration(); if (!T) return;
    if (P.on) { TV.stop(); return; }
    if (P.t >= T - 0.05) P.t = 0;                              // at the end: start again
    P.on = true; P.last = 0;
    P.raf = requestAnimationFrame(TV.tick);
    TV.frame();
  },

  tick(ts) {
    const P = TV.play, T = TV.duration();
    if (!P.on) return;
    if (P.last) P.t += (ts - P.last) / 1000 * P.speed;
    P.last = ts;
    if (P.t >= T) { P.t = T; P.on = false; }
    TV.frame();
    if (P.on) P.raf = requestAnimationFrame(TV.tick);
  },

  stop() {
    const P = TV.play;
    P.on = false; if (P.raf) cancelAnimationFrame(P.raf); P.raf = 0;
    TV.frame();
  },

  init() {
    const svg = $("tvSvg");
    $("tvPlay").onclick = () => TV.playToggle();
    try { const v = parseFloat(localStorage.getItem("simtracker.playSpeed")); if ([0.25, 0.5, 0.75, 1, 1.5, 2].includes(v)) { TV.play.speed = v; $("tvSpeed").value = String(v); } } catch (e) {}
    $("tvSpeed").onchange = e => { TV.play.speed = parseFloat(e.target.value) || 1; try { localStorage.setItem("simtracker.playSpeed", String(TV.play.speed)); } catch (er) {} };
    $("tvSlider").oninput = e => { TV.play.t = e.target.value / 1000 * TV.duration(); TV.frame(); };
    $("tv").addEventListener("close", () => TV.stop());
    $("mapCard").addEventListener("click", () => TV.open());
    $("tvClose").onclick = () => $("tv").close();
    $("tvReset").onclick = () => { TV.box = { ...TV.home }; TV.apply(); };
    for (const id of ["tvColor", "tvRef", "tvChk", "tvEdges"]) $(id).onchange = () => TV.render(false);
    svg.addEventListener("wheel", e => { e.preventDefault(); TV.zoom(e, e.deltaY < 0 ? 0.8 : 1.25); }, { passive: false });
    svg.addEventListener("dblclick", () => { TV.box = { ...TV.home }; TV.apply(); });
    svg.addEventListener("pointerdown", e => { if (TV.follow) TV.setFollow(null); TV.drag = { x: e.clientX, y: e.clientY, box: { ...TV.vb } }; svg.setPointerCapture(e.pointerId); svg.classList.add("drag"); });
    svg.addEventListener("pointermove", e => {
      if (TV.drag) {
        const r = svg.getBoundingClientRect(), k = TV.drag.box.w / r.width;
        TV.box = { x: TV.drag.box.x - (e.clientX - TV.drag.x) * k, y: TV.drag.box.y - (e.clientY - TV.drag.y) * k, w: TV.drag.box.w, h: TV.drag.box.h };
        TV.apply();
      } else TV.hover(e);
    });
    const up = () => { TV.drag = null; svg.classList.remove("drag"); };
    svg.addEventListener("pointerup", up); svg.addEventListener("pointercancel", up);
    svg.addEventListener("pointerleave", () => { if (!TV.drag) TV.mark(null); });
    window.addEventListener("resize", () => { if ($("tv").open) TV.apply(); });
    $("tv").addEventListener("click", e => { if (e.target === $("tv")) $("tv").close(); });
  },
};
