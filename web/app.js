/* Where Is My Kid — tracker page. Polls /api/state every 10 s. */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const store = {
    get(k, d) { try { const v = localStorage.getItem("tracker." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("tracker." + k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  async function api(path, opts = {}) {
    const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-Tracker": "1", ...(opts.headers || {}) } });
    if (!r.ok) throw new Error((await r.text()) || r.statusText);
    return r.json();
  }

  // ---- formatting ------------------------------------------------------------------
  const now = () => Date.now() / 1000;
  function ago(ts) {
    if (!ts) return "never";
    const s = Math.max(0, now() - ts);
    if (s < 45) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min ago`;
    return `${Math.round(s / 86400)} days ago`;
  }
  const hhmm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const metres = (m) => (m >= 1000 ? `${(m / 1000).toFixed(1)} km` : `${Math.round(m)} m`);
  const kindLabel = (k) => ({ GPS: "GPS", Wifi: "Wi-Fi", WiFi: "Wi-Fi", Cell: "cell towers", network: "nearby iPhones" })[k] || k || "?";
  const isoDay = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

  // ---- map ---------------------------------------------------------------------------
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const map = L.map("map", { zoomControl: false, attributionControl: true }).setView([20, 0], 2);
  L.control.zoom({ position: "bottomright" }).addTo(map);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  if (dark) document.getElementById("map").classList.add("dark-tiles");

  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const C = { watch: css("--watch"), airtag: css("--airtag"), best: css("--accent"), place: css("--place") };
  const layer = { places: L.layerGroup().addTo(map), trail: L.layerGroup().addTo(map), live: L.layerGroup().addTo(map) };
  const icon = (cls, txt = "") => L.divIcon({ className: "", html: `<div class="mk ${cls}">${txt}</div>`, iconSize: [26, 26], iconAnchor: [13, 13] });

  let follow = true; // keep the best guess in view until the user pans
  let firstFit = true;
  map.on("dragstart", () => { follow = false; });

  // ---- state ---------------------------------------------------------------------------
  let S = null;
  let lastEventId = store.get("lastEventId", null);
  let showTrail = store.get("showTrail", true);
  let day = isoDay();
  let addMode = null; // {lat, lon} once the user taps the map
  let tempPlace = null;

  async function refresh() {
    try {
      S = await api("/api/state");
      render();
    } catch (e) {
      setPill("offline", "bad");
    }
  }

  function setPill(text, cls) {
    const p = $("#live");
    p.textContent = text;
    p.className = "pill " + (cls || "");
  }

  function render() {
    const name = S.child_name || "My kid";
    const asked = name === "My kid" ? "my kid" : name; // the name nobody set yet reads as a sentence: "Where is my kid?"
    $("#title").textContent = `Where is ${asked}?`;
    document.title = `Where is ${asked}`;
    renderSummary(name);
    renderSources();
    renderLive();
    renderPlaces();
    renderEvents();
    renderLocating();
    if (day === isoDay()) loadTrail(false);
  }

  function renderSummary(name) {
    const b = S.best;
    const inside = S.places.filter((p) => p.verdict === "inside");
    if (!b) {
      const last = [S.watch.fix, S.airtag.fix].filter(Boolean).sort((a, z) => z.ts - a.ts)[0];
      $("#where").textContent = last ? "Location is stale" : "No location yet";
      $("#whereSub").textContent = last ? `Last fix ${ago(last.ts)} (±${metres(last.acc)}, ${kindLabel(last.kind)}). Too old to trust.` : "Finish the setup in Settings → Setup on the Mac.";
      $("#whyNote").textContent = "";
      setPill(last ? "stale" : "no data", "warn");
      return;
    }
    if (inside.length) {
      const p = inside.sort((a, z) => a.distance - z.distance)[0];
      $("#where").textContent = `${p.emoji || "📍"} At ${p.name}`;
    } else if (S.near && S.near.distance < 2000) {
      $("#where").textContent = `${metres(S.near.distance)} from ${S.near.emoji || ""} ${S.near.name}`;
    } else {
      $("#where").textContent = `📍 ${b.motion === "moving" ? "On the move" : "Away from saved places"}`;
    }
    const src = b.sources.map((s) => (s === "watch" ? "watch" : "AirTag")).join(" + ");
    $("#whereSub").textContent = `±${metres(b.acc)} · ${ago(b.ts)} · from ${src}${b.motion !== "unknown" ? ` · ${b.motion}` : ""}`;
    const notes = [];
    if (b.anchor && b.anchor.kind && b.anchor.kind !== "GPS" && b.anchor.source === "watch") notes.push(`The watch placed itself by ${kindLabel(b.anchor.kind)}, not GPS. “Locate now” usually gets a GPS fix.`);
    if (b.dropped) notes.push(`${b.dropped} fix${b.dropped > 1 ? "es" : ""} that disagreed were left out.`);
    if (b.acc > 150) notes.push("The circle is big: treat the dot as “somewhere in here”.");
    $("#whyNote").textContent = notes.join(" ");
    const age = now() - b.ts;
    setPill(age < 600 ? "live" : `${Math.round(age / 60)} min old`, age < 600 ? "ok" : "warn");
  }

  function sourceCard(el, src, label) {
    const f = src.fix;
    let main = "—", sub = src.message || "";
    if (f) {
      main = `±${metres(f.acc)} · ${ago(f.ts)}`;
      const bits = [kindLabel(f.kind)];
      if (f.battery != null) bits.push(`🔋 ${Math.round(f.battery * 100)}%${f.extra && f.extra.batteryStatus === "Charging" ? " ⚡" : ""}`);
      bits.push(`${src.today} today`);
      sub = src.state === "ok" ? bits.join(" · ") : `${bits.join(" · ")} — ${src.message}`;
    }
    if (src.state !== "ok" && !f) main = { not_set_up: "Not set up", needs_login: "Sign-in needed", no_keys: "No key yet", no_device: "Pick the watch", off: "Off", error: "Error" }[src.state] || src.state;
    $(".src-main", el).textContent = main;
    $(".src-sub", el).innerHTML = esc(sub).replace(/(\.\/tracker [a-z-]+)/g, "<code>$1</code>");
    el.title = label;
  }

  function renderSources() {
    sourceCard($("#srcWatch"), S.watch, S.watch.device_name || "Watch");
    sourceCard($("#srcAirtag"), S.airtag, (S.airtag.names || []).join(", ") || "AirTag");
    $("#locate").disabled = !!S.locating || S.watch.state !== "ok";
  }

  function renderLive() {
    layer.live.clearLayers();
    const pts = [];
    for (const [key, f] of [["watch", S.watch.fix], ["airtag", S.airtag.fix]]) {
      if (!f) continue;
      const old = now() - f.ts > 3600;
      L.circle([f.lat, f.lon], { radius: f.acc, color: C[key], weight: 1.5, dashArray: "4 4", fillOpacity: old ? 0.03 : 0.07, opacity: old ? 0.4 : 0.9 }).addTo(layer.live);
      L.marker([f.lat, f.lon], { icon: icon(key, key === "watch" ? "⌚" : "◉"), opacity: old ? 0.5 : 1, zIndexOffset: 100 })
        .bindPopup(`<b>${key === "watch" ? "Watch" : "AirTag"}</b><br>${hhmm(f.ts)} (${ago(f.ts)})<br>±${metres(f.acc)} · ${kindLabel(f.kind)}`)
        .addTo(layer.live);
      pts.push([f.lat, f.lon]);
    }
    const b = S.best;
    if (b) {
      L.circle([b.lat, b.lon], { radius: b.acc, color: C.best, weight: 2, fillOpacity: 0.15 }).addTo(layer.live);
      L.marker([b.lat, b.lon], { icon: icon("best"), zIndexOffset: 1000 })
        .bindPopup(`<b>Best guess</b><br>±${metres(b.acc)} · ${ago(b.ts)}<br>${b.n} fix${b.n > 1 ? "es" : ""} from ${b.sources.join(" + ")}`)
        .addTo(layer.live);
      if (follow) {
        const z = Math.max(13, Math.min(18, Math.round(Math.log2(40075016 / Math.max(b.acc * 6, 60)) - 1)));
        if (firstFit) map.setView([b.lat, b.lon], z);
        else map.panTo([b.lat, b.lon]);
        firstFit = false;
      }
    } else if (pts.length && firstFit) {
      map.setView(pts[0], 15);
      firstFit = false;
    }
  }

  // ---- places ------------------------------------------------------------------------
  function renderPlaces() {
    layer.places.clearLayers();
    for (const p of S.places) {
      L.circle([p.lat, p.lon], { radius: p.radius, color: C.place, weight: 1.5, fillOpacity: p.verdict === "inside" ? 0.18 : 0.06 })
        .bindTooltip(`${esc(p.emoji || "📍")} ${esc(p.name)}`, { permanent: true, direction: "center", className: "place-label" })
        .addTo(layer.places);
    }
    if (tempPlace) tempPlace.addTo(layer.places);
    const ul = $("#places");
    if (!S.places.length) {
      ul.innerHTML = `<li class="empty">No places yet. Add home and school to get arrive / leave alerts.</li>`;
      return;
    }
    ul.innerHTML = S.places.map((p) => `
      <li data-id="${p.id}">
        <span class="em">${esc(p.emoji || "📍")}</span>
        <div class="grow"><div>${esc(p.name)}</div>
          <div class="meta">${metres(p.radius)} radius${p.distance != null ? ` · ${metres(p.distance)} away` : ""}${p.verdict === "inside" ? " · <b>here now</b>" : ""}</div></div>
        <label class="check" title="Alerts"><input type="checkbox" data-act="alerts" ${p.alerts ? "checked" : ""}> 🔔</label>
        <button class="btn small" data-act="show">Show</button>
        <button class="btn small" data-act="del" title="Delete">✕</button>
      </li>`).join("");
  }

  $("#places").addEventListener("click", async (e) => {
    const li = e.target.closest("li[data-id]");
    if (!li) return;
    const id = +li.dataset.id;
    const p = S.places.find((x) => x.id === id);
    const act = e.target.dataset.act;
    if (act === "show") { follow = false; map.setView([p.lat, p.lon], 16); }
    if (act === "del" && confirmInline(e.target)) { await api(`/api/places/${id}`, { method: "DELETE" }); refresh(); }
  });
  $("#places").addEventListener("change", async (e) => {
    if (e.target.dataset.act !== "alerts") return;
    const id = +e.target.closest("li").dataset.id;
    await api(`/api/places/${id}`, { method: "PUT", body: JSON.stringify({ alerts: e.target.checked }) });
  });
  // two-tap delete instead of a blocking confirm() dialog
  function confirmInline(btn) {
    if (btn.dataset.armed) return true;
    btn.dataset.armed = "1";
    btn.textContent = "Delete?";
    setTimeout(() => { delete btn.dataset.armed; btn.textContent = "✕"; }, 3000);
    return false;
  }

  const form = $("#placeForm");
  function startAdd() {
    addMode = {};
    $("#addHint").hidden = false;
    form.hidden = true;
    switchTab("places");
    $("#map").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function endAdd() {
    addMode = null;
    $("#addHint").hidden = true;
    form.hidden = true;
    form.reset();
    form.radiusOut.value = "120 m";
    tempPlace = null;
    if (S) renderPlaces();
  }
  $("#addPlace").addEventListener("click", startAdd);
  $("#addCancel").addEventListener("click", endAdd);
  $("#placeCancel").addEventListener("click", endAdd);
  map.on("click", (e) => {
    if (!addMode) return;
    addMode = { lat: e.latlng.lat, lon: e.latlng.lng };
    $("#addHint").hidden = true;
    form.hidden = false;
    drawTemp();
    $("#tab-places").scrollIntoView({ behavior: "smooth", block: "start" });
    form.name.focus();
  });
  function drawTemp() {
    if (!addMode || addMode.lat == null) return;
    tempPlace = L.circle([addMode.lat, addMode.lon], { radius: +form.radius.value, color: C.place, dashArray: "6 4", weight: 2, fillOpacity: 0.1 });
    renderPlaces();
  }
  form.radius.addEventListener("input", () => { form.radiusOut.value = `${form.radius.value} m`; drawTemp(); });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!addMode || addMode.lat == null) return;
    try {
      await api("/api/places", { method: "POST", body: JSON.stringify({
        name: form.name.value, emoji: form.emoji.value || "📍", lat: addMode.lat, lon: addMode.lon,
        radius: +form.radius.value, alerts: form.alerts.checked,
      }) });
      endAdd();
      refresh();
    } catch (err) { toast("Couldn't save the place", err.message); }
  });

  // ---- timeline / trail ----------------------------------------------------------------
  let trailLoadedAt = 0;
  async function loadTrail(force) {
    if (!force && now() - trailLoadedAt < 60) return;
    trailLoadedAt = now();
    const h = await api(`/api/history?date=${day}`);
    layer.trail.clearLayers();
    const good = h.fixes.filter((f) => f.acc <= 150);
    $("#dayStats").textContent = `${h.fixes.length} fixes · ${h.fixes.filter((f) => f.source === "watch").length} watch · ${h.fixes.filter((f) => f.source === "airtag").length} AirTag`;
    if (showTrail) {
      if (good.length > 1) L.polyline(good.map((f) => [f.lat, f.lon]), { color: C.best, weight: 3, opacity: 0.55 }).addTo(layer.trail);
      for (const f of h.fixes) {
        L.circleMarker([f.lat, f.lon], { radius: f.acc <= 150 ? 4 : 3, color: C[f.source], weight: 1, fillOpacity: f.acc <= 150 ? 0.9 : 0.3, opacity: f.acc <= 150 ? 1 : 0.4 })
          .bindPopup(`<b>${f.source === "watch" ? "Watch" : "AirTag"}</b> ${hhmm(f.ts)}<br>±${metres(f.acc)} · ${kindLabel(f.kind)}`)
          .addTo(layer.trail);
      }
    }
    renderTimeline(h.events, h.fixes);
    if (force && day !== isoDay() && good.length) { follow = false; map.fitBounds(good.map((f) => [f.lat, f.lon]), { padding: [30, 30] }); }
  }

  // where a fix was, in words: the saved place it falls in, or the distance to the nearest one
  function distM(a, b, c, d) {
    const R = 6371000, r = Math.PI / 180, x = (d - b) * r * Math.cos(((a + c) / 2) * r), y = (c - a) * r;
    return Math.sqrt(x * x + y * y) * R;
  }
  function placeLabel(f) {
    const places = (S && S.places) || [];
    let best = null;
    for (const p of places) {
      const dd = distM(f.lat, f.lon, p.lat, p.lon);
      if (!best || dd < best.d) best = { p, d: dd };
    }
    if (!best) return "Show on map";
    if (best.d <= best.p.radius + f.acc * 0.5) return `${best.p.emoji || "📍"} ${best.p.name}`;
    return `${metres(best.d)} from ${best.p.emoji || ""} ${best.p.name}`;
  }

  function renderTimeline(events, fixes) {
    const items = events.map((e) => ({ ts: e.ts, html: `<span class="t">${hhmm(e.ts)}</span><span class="em">${e.kind === "arrive" ? "🟢" : "🔴"}</span><div class="grow">${e.kind === "arrive" ? "Arrived at" : "Left"} ${esc(e.place_name)}<div class="meta">±${metres(e.acc || 0)} · ${esc(e.source || "")}</div></div>` }));
    // one row per hour that had fixes, so the day has a shape even without places
    const byHour = new Map();
    for (const f of fixes) {
      const k = new Date(f.ts * 1000).getHours();
      const cur = byHour.get(k);
      if (!cur || f.acc < cur.acc) byHour.set(k, f);
    }
    for (const [hour, f] of byHour) {
      items.push({ ts: f.ts, html: `<span class="t">${String(hour).padStart(2, "0")}:00</span><span class="em">${f.source === "watch" ? "⌚" : "◉"}</span><div class="grow"><a href="#" class="link" data-lat="${f.lat}" data-lon="${f.lon}">${esc(placeLabel(f))}</a><div class="meta">best fix this hour · ±${metres(f.acc)} · ${kindLabel(f.kind)} · ${hhmm(f.ts)}</div></div>` });
    }
    items.sort((a, z) => z.ts - a.ts);
    $("#timeline").innerHTML = items.length ? items.map((i) => `<li>${i.html}</li>`).join("") : `<li class="empty">Nothing recorded on this day.</li>`;
  }
  $("#timeline").addEventListener("click", (e) => {
    const a = e.target.closest("a[data-lat]");
    if (!a) return;
    e.preventDefault();
    follow = false;
    map.setView([+a.dataset.lat, +a.dataset.lon], 17);
    $("#map").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("#day").value = day;
  $("#day").max = isoDay();
  $("#day").addEventListener("change", () => { day = $("#day").value || isoDay(); loadTrail(true); });
  const trailBtn = $("#trailToggle");
  trailBtn.classList.toggle("on", showTrail);
  trailBtn.addEventListener("click", () => {
    showTrail = !showTrail;
    store.set("showTrail", showTrail);
    trailBtn.classList.toggle("on", showTrail);
    loadTrail(true);
  });

  // ---- alerts on this page ----------------------------------------------------------------
  function renderEvents() {
    const evs = S.events || [];
    if (!evs.length) return;
    const newest = evs[0].id;
    if (lastEventId === null) { lastEventId = newest; store.set("lastEventId", newest); return; }
    const fresh = evs.filter((e) => e.id > lastEventId).reverse();
    for (const e of fresh) {
      const title = `${S.child_name || "My kid"} ${e.kind === "arrive" ? "arrived at" : "left"} ${e.place_name}`;
      toast(title, `${hhmm(e.ts)} · ±${metres(e.acc || 0)}`);
      chime(e.kind === "arrive");
      try { if ("Notification" in window && Notification.permission === "granted") new Notification(title); } catch { /* not a secure context */ }
      trailLoadedAt = 0;
    }
    if (fresh.length) { lastEventId = newest; store.set("lastEventId", newest); }
  }

  function toast(title, sub) {
    const t = document.createElement("div");
    t.className = "toast";
    t.innerHTML = `${esc(title)}${sub ? `<small>${esc(sub)}</small>` : ""}`;
    $("#toasts").append(t);
    setTimeout(() => t.remove(), 9000);
  }

  let audio = null;
  addEventListener("pointerdown", () => {
    try { audio = audio || new AudioContext(); } catch { /* no audio */ }
    try { if ("Notification" in window && Notification.permission === "default") Notification.requestPermission(); } catch { /* ignore */ }
  }, { once: true });
  function chime(up) {
    if (!audio) return;
    const t0 = audio.currentTime;
    for (const [i, f] of (up ? [660, 880] : [880, 660]).entries()) {
      const o = audio.createOscillator(), g = audio.createGain();
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t0 + i * 0.18);
      g.gain.exponentialRampToValueAtTime(0.2, t0 + i * 0.18 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + i * 0.18 + 0.3);
      o.connect(g).connect(audio.destination);
      o.start(t0 + i * 0.18);
      o.stop(t0 + i * 0.18 + 0.32);
    }
  }

  // ---- locate now --------------------------------------------------------------------------
  $("#locate").addEventListener("click", async () => {
    try {
      $("#locate").disabled = true;
      await api("/api/locate", { method: "POST" });
      follow = true;
      setTimeout(refresh, 1500);
    } catch (e) { toast("Can't locate right now", e.message); $("#locate").disabled = false; }
  });
  function renderLocating() {
    const box = $("#locating");
    const L0 = S.locating;
    if (!L0) { box.hidden = true; return; }
    box.hidden = false;
    const span = L0.until - L0.started, done = Math.min(1, (now() - L0.started) / span);
    $(".bar i", box).style.width = `${Math.round(done * 100)}%`;
    $("span", box).textContent = `${L0.burst ? "Asking the watch for a GPS fix" : "Refreshing"}… ${L0.best_acc != null ? `best so far ±${metres(L0.best_acc)}` : "waiting for the watch"}`;
  }
  $("#recenter").addEventListener("click", () => {
    follow = true;
    firstFit = true;
    if (S) renderLive();
  });

  // ---- tabs + settings ----------------------------------------------------------------------
  function switchTab(name) {
    $$(".tab").forEach((t) => t.classList.toggle("on", t.dataset.tab === name));
    $$(".panel").forEach((p) => { p.hidden = p.id !== `tab-${name}`; });
    store.set("tab", name);
    if (name === "settings") fillSettings();
  }
  $$(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));

  const sf = $("#settingsForm");
  async function fillSettings() {
    if (!S) return;
    const st = S.settings, iv = st.intervals;
    sf.child_name.value = S.child_name || "";
    for (const k of ["watch_moving", "watch_at_place", "watch_quiet", "airtag"]) sf[k].value = iv[k];
    sf.quiet_from.value = (iv.quiet_hours || [])[0] || "21:00";
    sf.quiet_to.value = (iv.quiet_hours || [])[1] || "07:00";
    sf.fresh_minutes.value = st.fresh_minutes;
    sf.airtag_enabled.checked = st.airtag_enabled;
    sf.ntfy_url.placeholder = st.ntfy_set ? "(set — paste a new URL to change, or clear to turn off)" : "https://ntfy.sh/your-long-random-topic";
    $("#ntfyState").textContent = st.ntfy_set ? "Phone alerts are on." : "Phone alerts are off.";
    try {
      const d = await api("/api/devices");
      const opts = d.devices.filter((x) => x.class === "Watch" || x.id === d.selected);
      sf.device_id.innerHTML = `<option value="">${opts.length ? "— pick —" : "(sign in first)"}</option>` + opts.map((x) =>
        `<option value="${esc(x.id)}" ${x.id === d.selected ? "selected" : ""}>${esc(x.name)}${x.owner ? ` · ${esc(x.owner)}` : " · you"}</option>`).join("");
    } catch { /* ignore */ }
  }
  sf.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = {
      child_name: sf.child_name.value,
      fresh_minutes: +sf.fresh_minutes.value,
      airtag_enabled: sf.airtag_enabled.checked,
      intervals: {
        watch_moving: +sf.watch_moving.value, watch_at_place: +sf.watch_at_place.value,
        watch_quiet: +sf.watch_quiet.value, airtag: +sf.airtag.value,
        quiet_hours: [sf.quiet_from.value || "21:00", sf.quiet_to.value || "07:00"],
      },
    };
    if (sf.device_id.value && sf.device_id.value !== S.settings.device_id) body.device_id = sf.device_id.value;
    if (sf.ntfy_url.value.trim()) body.ntfy_url = sf.ntfy_url.value.trim();
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
      sf.ntfy_url.value = "";
      $("#saved").textContent = "Saved ✓";
      setTimeout(() => { $("#saved").textContent = ""; }, 2500);
      await refresh();
      fillSettings();
    } catch (err) { $("#saved").textContent = err.message; }
  });
  $("#testPush").addEventListener("click", async () => {
    try {
      if (sf.ntfy_url.value.trim()) await api("/api/settings", { method: "POST", body: JSON.stringify({ ntfy_url: sf.ntfy_url.value.trim() }) });
      await api("/api/test-push", { method: "POST" });
      $("#ntfyState").textContent = "Test sent — check your phone.";
    } catch (err) { $("#ntfyState").textContent = err.message; }
  });

  // ---- go ------------------------------------------------------------------------------------
  switchTab(store.get("tab", "timeline"));
  refresh().then(() => loadTrail(true));
  setInterval(refresh, 10000);
  setInterval(() => { if (S && S.locating) refresh(); }, 2000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
})();
