// reckonerr's web page. Plain JavaScript, no build step. Everything comes from its own
// /api/v1; text from there (names come from Soulseek, Deezer and others) is only ever
// inserted as text, never as HTML.

const $app = document.getElementById("app");
const $toasts = document.getElementById("toasts");

// -- small helpers ---------------------------------------------------------------------
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "width") el.style.width = v; // CSSOM, allowed by the page's CSP
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const fill = (el, ...kids) => { el.replaceChildren(); return add(el, kids); };

function icon(paths, size = 18, solid = false) {
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg");
  const how = solid ? { fill: "currentColor" } : { fill: "none", stroke: "currentColor", "stroke-width": size < 16 ? 2.4 : 2 };
  for (const [k, v] of Object.entries({ width: size, height: size, viewBox: "0 0 24 24", "aria-hidden": "true", ...how })) s.setAttribute(k, v);
  for (const d of paths) {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    s.append(p);
  }
  return s;
}
const ICONS = {
  radio: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", "m15.5 8.5-2 5-5 2 2-5z"],
  playlists: ["M4 6h16M4 12h10M4 18h7", "M14 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0"],
  activity: ["M3 12h4l3 8 4-16 3 8h4"],
  listening: ["M4 14v-2a8 8 0 0 1 16 0v2", "M4 14h3v6H4zM17 14h3v6h-3z"],
  close: ["M5 5l14 14M19 5 5 19"],
  play: ["M7 4.5v15l12-7.5z"],
  never: ["M3.5 12a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0-17 0", "M6 6l12 12"],
  stop: ["M6 5h4v14H6zM14 5h4v14h-4z"],
};

function toast(text, bad = false) {
  for (const t of [...$toasts.children]) if (t.textContent === text) t.remove(); // once is enough
  const t = h("div", { class: bad ? "toast bad" : "toast" }, text);
  $toasts.append(t);
  setTimeout(() => t.remove(), 6000);
}
const mmss = (s) => (s ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}` : "");
const capital = (t) => (t ? t[0].toUpperCase() + t.slice(1) : "");
const songs = (n) => `${n} ${n === 1 ? "song" : "songs"}`;
function when(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (days === 0) return `Today, ${time}`;
  if (days === 1) return `Yesterday, ${time}`;
  if (days > 1 && days < 7) return `${d.toLocaleDateString([], { weekday: "long" })}, ${time}`;
  return d.toLocaleDateString([], { day: "numeric", month: "long", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}

class Problem extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
async function api(path, body, signal) {
  let res;
  try {
    res = await fetch(`/api/v1${path}`, {
      method: body ? "POST" : "GET", credentials: "same-origin", signal,
      headers: { "X-Reckonerr-Request": "1", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Problem(0, "reckonerr can't be reached just now");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Problem(res.status, data.error || `error ${res.status}`);
  return data;
}
/** What went wrong, for the listener; someone who's signed out signs in again. */
function complain(e) {
  if (e.name === "AbortError") return;
  if (e.status === 401 && me) { me = null; render(); } else toast(e.message, true);
}

function ask(question, detail, yes, danger = false) {
  return new Promise((done) => {
    const d = h("dialog", { "aria-label": question },
      h("div", { class: "stack" }, h("h2", {}, question), h("p", { class: "dim" }, detail),
        h("div", { class: "row" }, h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
          h("button", { class: danger ? "btn danger" : "btn primary", onclick: () => d.close("yes") }, yes))));
    d.addEventListener("close", () => { done(d.returnValue === "yes"); d.remove(); });
    document.body.append(d);
    d.showModal();
  });
}

/** Ask for a few words; null if they'd rather not. */
function askFor(question, detail, value, yes) {
  return new Promise((done) => {
    const input = h("input", { class: "in", value, maxlength: 200, required: true, "aria-label": question });
    const d = h("dialog", { "aria-label": question },
      h("form", { class: "stack", onsubmit: (e) => { e.preventDefault(); d.close("yes"); } }, h("h2", {}, question), h("p", { class: "dim" }, detail), input,
        h("div", { class: "row" }, h("button", { class: "btn", type: "button", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary" }, yes))));
    d.addEventListener("close", () => { done(d.returnValue === "yes" ? input.value.trim() || null : null); d.remove(); });
    document.body.append(d);
    d.showModal();
    input.select();
  });
}
function neverButton(s, then) {
  return h("button", { class: "ic bare", "aria-label": `Don't suggest ${s.artist} any more`, title: "Don't suggest this artist", onclick: async () => {
    try { await api("/hidden-artists", { artist: s.artist }); } catch (e) { return complain(e); }
    then();
  } }, icon(ICONS.never, 15));
}

// -- listening -------------------------------------------------------------------------
const player = new Audio();
let playing = null; // {key, song, clip}
const songKey = (s) => s.server_song_id || `${s.artist}|${s.title}`;

function clipOf(s) {
  const q = new URLSearchParams({ artist: s.artist, title: s.title });
  if (s.isrc) q.set("isrc", s.isrc);
  return `/api/v1/clip?${q}`;
}
function start(song, clip) {
  playing = { key: songKey(song), song, clip };
  player.src = clip ? clipOf(song) : `/api/v1/listen/${encodeURIComponent(song.server_song_id)}`;
  player.play().catch(() => {}); // a real failure is an error event
  marks();
}
function halt() {
  playing = null;
  player.pause();
  player.removeAttribute("src");
  marks();
}
player.addEventListener("ended", halt);
player.addEventListener("error", () => {
  if (!playing || !player.getAttribute("src")) return;
  const { song, clip } = playing;
  if (!clip) return start(song, true); // a kind of file this browser can't play, say
  halt();
  toast(`There's nothing to listen to for ${song.title}`, true);
});
function marks() {
  for (const b of document.querySelectorAll("[data-play]")) {
    const on = playing?.key === b.dataset.play;
    b.classList.toggle("on", on);
    b.setAttribute("aria-label", `${on ? "Stop" : "Listen to"} ${b.dataset.title}`);
    fill(b, icon(on ? ICONS.stop : ICONS.play, 14, true));
  }
}
function playButton(s) {
  const key = songKey(s), on = playing?.key === key;
  return h("button", {
    class: on ? "ic on" : "ic", "data-play": key, "data-title": s.title, "aria-label": `${on ? "Stop" : "Listen to"} ${s.title}`,
    title: s.server_song_id ? null : "30 seconds, from Deezer",
    onclick: () => (playing?.key === key ? halt() : start(s, !s.server_song_id)),
  }, icon(on ? ICONS.stop : ICONS.play, 14, true));
}

// -- the shell -------------------------------------------------------------------------
const NAV = [["radio", "Radio"], ["playlists", "Playlists"], ["listening", "Listening"], ["activity", "Activity"]];
const PAGES = { radio: pageRadio, playlists: pagePlaylists, playlist: pagePlaylist, listening: pageListening, activity: pageActivity, review: pageReview };
const UNDER = { playlist: "playlists", review: "activity" };
let me = null, timer = null, drawing = 0, $badge = null;

function shell(page, content) {
  $badge = h("span", { class: "badge", hidden: true });
  return [
    h("header", { class: "top" },
      h("a", { class: "brand", href: "#/radio" }, h("img", { src: "/web/logo.svg", alt: "" }), "reckonerr"),
      h("span", { class: "push dim" }, me),
      h("button", { class: "btn", onclick: signOut }, "Sign out")),
    h("div", { class: "body" },
      h("nav", { class: "side", "aria-label": "Main" }, NAV.map(([key, title]) =>
        h("a", { href: `#/${key}`, "aria-current": (UNDER[page] || page) === key ? "page" : null }, icon(ICONS[key]), title, key === "activity" ? $badge : null))),
      h("main", {}, content)),
  ];
}
function badge(lists) {
  const n = lists.reduce((sum, p) => sum + p.to_review, 0);
  if ($badge) { $badge.hidden = !n; $badge.textContent = n; }
}
/** Come back to this page in a while, if it's still the one that's open. */
function again(ms, what) {
  const mine = drawing;
  clearTimeout(timer);
  timer = setTimeout(async () => {
    if (mine !== drawing) return;
    if (document.hidden) return again(ms, what);
    try { await what(); } catch (e) { complain(e); if (e.status !== 401) again(4 * ms, what); }
  }, ms);
}

async function render() {
  clearTimeout(timer);
  const mine = ++drawing;
  if (!me) return pageSignIn();
  const [page, id] = (location.hash.replace(/^#\/?/, "") || "radio").split("/");
  const make = PAGES[page] || pageRadio;
  const box = h("div", { class: "stack" }, h("p", { class: "dim" }, "Loading…"));
  if (!$app.querySelector("main")) fill($app, shell(page, box));
  try {
    const content = await make(id);
    if (mine === drawing) fill($app, shell(page, content));
    window.scrollTo(0, 0);
    if (page !== "playlists" && mine === drawing) api("/playlists").then((r) => badge(r.playlists)).catch(() => {});
  } catch (e) {
    if (mine !== drawing) return;
    if (e.status === 401) { me = null; return pageSignIn(); }
    fill($app, shell(page, [h("h1", {}, "That didn't work"), h("p", {}, e.message), h("div", {}, h("button", { class: "btn", onclick: render }, "Try again"))]));
  }
}

function pageSignIn() {
  const err = h("p", { class: "err", role: "alert" });
  const name = h("input", { class: "in", name: "username", autocomplete: "username", autocapitalize: "none", required: true });
  const pw = h("input", { class: "in", name: "password", type: "password", autocomplete: "current-password", required: true });
  const go = h("button", { class: "btn primary" }, "Sign in");
  fill($app, h("form", {
    class: "panel signin",
    onsubmit: async (e) => {
      e.preventDefault();
      go.disabled = true;
      err.textContent = "";
      try { me = (await api("/login", { username: name.value, password: pw.value })).name; render(); } catch (x) { err.textContent = x.message; pw.value = ""; pw.focus(); }
      go.disabled = false;
    },
  },
  h("h1", {}, h("img", { src: "/web/logo.svg", alt: "" }), "reckonerr"),
  h("label", { class: "field" }, "Navidrome user name", name), h("label", { class: "field" }, "Navidrome password", pw), err, go,
  h("p", { class: "dim" }, "The same account as in your music app. reckonerr checks it with Navidrome and doesn't keep the password.")));
  name.focus();
}
async function signOut() {
  halt();
  await api("/logout", {}).catch(() => {});
  me = null;
  forgetRadio();
  render();
}

// -- the radio -------------------------------------------------------------------------
const KNOBS = [
  ["per_artist", "Songs per artist", 1, 10], ["randomness", "Luck"], ["agreement", "Artists that several services agree on"],
  ["weight_sound", "Sounding alike"], ["weight_style", "The style, against the song"], ["weight_taste", "My ratings, stars and plays"],
  ["avoid_repeats", "Hold back what I was offered lately"], ["avoid_artists", "And other songs by those artists"], ["old_favourites", "Old favourites I haven't played for a month"], ["least", "How good a song has to be"],
];
const MODES = [[0, "My library"], [50, "Mixed"], [100, "All new"]];
let R = null, defaults = null, asking = null, later = null;

function freshRadio() { return { starts: [], listening: false, style: "", set: {}, seed: null, left: [], list: null, name: null, playlist: null, every: null, more: false }; }
function forgetRadio() { R = null; defaults = null; try { sessionStorage.removeItem("radio"); } catch { /* it only helps */ } }
function keepRadio() { try { sessionStorage.setItem("radio", JSON.stringify({ ...R, saved: null })); } catch { /* likewise */ } }
const knob = (name) => R.set[name] ?? defaults.settings[name] ?? 50; // whether a song is owned may not matter: then half

async function pageRadio() {
  const [set, limits, hid] = await Promise.all([api("/radio/settings"), api("/limits"), api("/hidden-artists")]);
  let hidden = hid.artists;
  defaults = set;
  if (!R) { try { R = JSON.parse(sessionStorage.getItem("radio")); } catch { /* start afresh */ } }
  R = { ...freshRadio(), ...R };
  const used = limits.limits[0];
  const $make = h("section", { class: "panel make", "aria-label": "What it starts from" });
  const $list = h("section", { class: "stack", "aria-label": "The songs" });

  const $over = h("button", { class: "btn", onclick: () => { R = freshRadio(); keepRadio(); render(); } }, R.playlist ? "Start a new one" : "Start over");

  // what it starts from
  const $starts = h("div", { class: "starts" });
  const $note = h("p", { class: "err", hidden: true });
  function starts() {
    fill($starts, R.starts.map((s, i) => h("div", { class: "start" },
      h("div", {}, h("div", { class: "strong" }, s.title), h("div", { class: "dim" }, s.artist)),
      h("button", { class: "ic bare", "aria-label": `Remove ${s.title}`, onclick: () => { R.starts.splice(i, 1); if (!R.starts.length) R.listening = false; changed(true); } }, icon(ICONS.close, 14)))),
      R.listening ? h("p", { class: "dim" }, "Songs you've been playing. Each gets its share of the playlist, without being in it. When the radio renews itself, it starts from what you're playing by then.") : null,
      R.listening || !R.starts.length ? h("div", {}, h("button", { class: "btn", type: "button", onclick: pickMine }, R.listening ? "Pick others" : "Use what I've been playing")) : null);
    $find.placeholder = R.starts.length ? "Add another song like it" : "Search for a song";
    $find.closest(".find").hidden = R.listening || R.starts.length >= 5;
    $over.hidden = !R.starts.length && !R.playlist;
  }
  async function pickMine() {
    try {
      const { songs: mine } = await api("/radio/picks", { not: R.listening ? R.starts : [] });
      R.starts = mine;
      R.listening = true;
      R.seed = null;
      changed(true);
    } catch (e) { complain(e); }
  }
  const $found = h("ul", { class: "found", hidden: true, id: "found", role: "listbox" });
  const $find = h("input", { class: "in", type: "search", autocomplete: "off", role: "combobox", "aria-expanded": "false", "aria-controls": "found", "aria-label": "Search for a song" });
  let looking = null, wait = null, at = -1;
  const close = () => { $found.hidden = true; $find.setAttribute("aria-expanded", "false"); at = -1; };
  const pick = (s) => {
    close();
    $find.value = "";
    if (!R.starts.some((x) => x.artist === s.artist && x.title === s.title)) { R.starts.push({ artist: s.artist, title: s.title }); changed(true); }
  };
  $find.addEventListener("input", () => {
    clearTimeout(wait);
    looking?.abort();
    const q = $find.value.trim();
    if (q.length < 2) return close();
    wait = setTimeout(async () => {
      looking = new AbortController();
      try {
        const found = (await api(`/search?q=${encodeURIComponent(q)}`, null, looking.signal)).songs;
        at = -1;
        fill($found, found.length ? found.map((s) => h("li", { role: "presentation" }, h("button", { role: "option", type: "button", tabindex: "-1", onclick: () => pick(s) },
          h("span", {}, h("span", { class: "strong" }, s.title), h("br"), h("span", { class: "dim" }, s.artist)),
          s.server_song_id ? h("span", { class: "state here" }, "yours") : null))) : h("li", { class: "none" }, "Nothing found"));
        $found.hidden = false;
        $find.setAttribute("aria-expanded", "true");
      } catch (e) { complain(e); }
    }, 250);
  });
  $find.addEventListener("keydown", (e) => {
    const all = [...$found.querySelectorAll("button")];
    if (e.key === "Escape") close();
    if ($found.hidden || !all.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      at = (at + (e.key === "ArrowDown" ? 1 : all.length + (at < 0 ? 1 : 0) - 1)) % all.length;
      all.forEach((b, i) => b.classList.toggle("on", i === at));
      all[at].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") { e.preventDefault(); all[Math.max(0, at)].click(); }
  });
  $find.addEventListener("blur", () => setTimeout(close, 200));

  // the artists they don't want
  const $hidden = h("div", {});
  function drawHidden() {
    fill($hidden, hidden.length ? h("details", {}, h("summary", { class: "small" }, `${hidden.length} ${hidden.length === 1 ? "artist" : "artists"} you don't want suggested`),
      h("ul", { class: "hid" }, hidden.map((a) => h("li", {}, h("span", { class: "grow" }, a), h("button", { class: "btn", type: "button", "aria-label": `Let ${a} back in`, onclick: async () => {
        try { hidden = (await api("/hidden-artists", { artist: a, hidden: false })).artists; } catch (e) { return complain(e); }
        drawHidden();
        changed();
      } }, "Let back in"))))) : null);
  }
  async function hiddenNow(s) {
    try { hidden = (await api("/hidden-artists")).artists; } catch (e) { complain(e); }
    toast(`${s.artist} won't be suggested any more. You can undo that at the end of the radio's settings.`);
    drawHidden();
    changed();
  }

  // the knobs
  function slider(name, label, ends, low = 0, high = 100) {
    const out = h("output", {}, knob(name));
    const input = h("input", { type: "range", min: low, max: high, value: knob(name), "aria-label": label,
      oninput: () => { out.textContent = input.value; R.set[name] = Number(input.value); changed(); } });
    return h("div", { class: ends ? "knob" : "knob less" }, h("div", { class: "t" }, label, out), input, ends ? h("div", { class: "e" }, h("span", {}, ends[0]), h("span", {}, ends[1])) : null);
  }
  function timeAndGenre() {
    const box = (name, label) => {
      const input = h("input", { class: "in", type: "number", min: 1860, max: 2100, inputmode: "numeric", placeholder: "any", value: knob(name) || "", width: "76px", "aria-label": label,
        onchange: () => { if (!input.checkValidity()) return void input.reportValidity(); R.set[name] = Number(input.value) || 0; changed(); } });
      return input;
    };
    const genres = h("input", { class: "in", value: R.set.genres ?? defaults.settings.genres ?? "", placeholder: "punk, new wave, -metal", maxlength: 200, onchange: () => { R.set.genres = genres.value.trim(); changed(); } });
    return [h("div", { class: "stack" }, h("span", { class: "strong" }, "Came out"), h("div", { class: "row" }, "from", box("from_year", "From this year"), "to", box("to_year", "To this year"))),
      h("label", { class: "field" }, "Genres (with a minus: not that one)", genres)];
  }
  function controls() {
    const now = knob("new"), $modes = h("div", { class: "modes" }, MODES.map(([v, label]) => h("button", {
      type: "button", "aria-pressed": String(v === now),
      onclick: () => { R.set.new = v; for (const [i, b] of [...$modes.children].entries()) b.setAttribute("aria-pressed", String(MODES[i][0] === v)); changed(); },
    }, label)));
    const $more = h("div", { class: "more", hidden: !R.more }, timeAndGenre(), KNOBS.map(([name, label, low, high]) => slider(name, label, null, low, high)),
      h("div", { class: "row" },
        h("button", { class: "btn", onclick: () => { R.set = {}; controls(); changed(); } }, "Back to my defaults"),
        h("button", { class: "btn", onclick: async () => {
          try {
            const all = Object.fromEntries(["new", "distance", "familiarity", "length", ...KNOBS.map((k) => k[0])].map((n) => [n, knob(n)]));
            defaults = await api("/radio/settings", { settings: all });
            R.set = Object.fromEntries(["from_year", "to_year", "genres"].filter((n) => n in R.set).map((n) => [n, R.set[n]])); // those are for this radio
            toast("New radios start with these settings now");
          } catch (e) { complain(e); }
        } }, "Make these my defaults")));
    const $toggle = h("button", { class: "btn plain", "aria-expanded": String(R.more), onclick: () => {
      R.more = !R.more; $more.hidden = !R.more; $toggle.textContent = R.more ? "Fewer settings" : "More settings"; $toggle.setAttribute("aria-expanded", String(R.more)); keepRadio();
    } }, R.more ? "Fewer settings" : "More settings");
    const style = h("input", { class: "in", value: R.style, placeholder: "punk, acid house, acoustic", maxlength: 100, onchange: () => { R.style = style.value.trim(); changed(true); } });
    const lengths = [...new Set([10, 25, 50, 100, knob("length")])].sort((a, b) => a - b);
    const length = h("select", { class: "in", width: "90px", "aria-label": "How many songs", onchange: () => { R.set.length = Number(length.value); changed(); } }, lengths.map((n) => h("option", { value: n }, n)));
    length.value = knob("length");
    fill($make,
      h("div", { class: "starts" }, h("h2", {}, "Start from"), $starts, h("div", { class: "find" }, $find, $found), $note,
        defaults.style ? h("label", { class: "field" }, "Style, in a word or two (optional)", style) : null),
      h("fieldset", {}, h("legend", {}, "Songs from"), $modes),
      slider("distance", "How far to wander", ["close to home", "far off"]),
      slider("familiarity", "How well known", ["deep cuts", "best known songs"]),
      h("div", { class: "row" }, h("span", { class: "strong" }, "Songs"), h("span", { class: "push" }, length)),
      h("div", {}, $toggle), $more, $hidden);
    starts();
    drawHidden();
  }

  // the songs
  function changed(anew = false) {
    if (anew) { R.left = []; R.name = null; starts(); }
    R.saved = null;
    keepRadio();
    clearTimeout(later);
    later = setTimeout(look, anew ? 0 : 250);
  }
  async function look() {
    asking?.abort();
    if (!R.starts.length) { R.list = null; keepRadio(); return draw(); }
    const mine = (asking = new AbortController());
    const slow = setTimeout(() => { if (mine === asking) draw(true); }, 400);
    $list.querySelector(".songs")?.classList.add("old");
    try {
      const set = { new: knob("new"), ...R.set };
      const list = await api("/radio/preview", { start: R.starts, style: R.style, settings: set, seed: R.seed, left_out: R.left, playlist: R.playlist?.id, listening: R.listening }, mine.signal);
      if (mine !== asking) return;
      R.list = list;
      R.seed = list.seed;
      R.failed = null;
      asking = null;
    } catch (e) {
      if (e.name === "AbortError" || mine !== asking) return;
      asking = null;
      if (e.status === 401) return complain(e);
      if (e.status === 429) { later = setTimeout(look, 1500); return; } // still at what was asked before
      R.list = null;
      R.failed = e.message;
    } finally { clearTimeout(slow); }
    keepRadio();
    draw();
  }
  function draw(busy = false) {
    if (busy && R.list) return; // the old list stays, dimmed, until the new one is there
    if (busy) return void fill($list, h("div", { class: "panel wait busy", role: "status" }, h("img", { src: "/web/logo.svg", alt: "" }),
      h("p", { class: "strong" }, "Finding out what goes with it"), h("p", { class: "dim" }, "A song it hasn't looked up lately can take half a minute. After that, changes are quick.")));
    if (!R.starts.length) return void fill($list, h("div", { class: "panel wait" }, h("img", { src: "/web/logo.svg", alt: "" }), h("p", {}, "Pick a song to start from, and the picks show up here.")));
    if (!R.list) return void fill($list, h("div", { class: "panel wait" }, h("p", { class: "strong" }, "No list this time"), h("p", { class: "dim" }, R.failed || ""), h("button", { class: "btn", onclick: look }, "Try again")));
    const all = R.list.songs, get = all.filter((s) => !s.server_song_id).length, have = all.length - get;
    const room = used?.limit === null ? Infinity : Math.max(0, used.limit - used.used);
    const name = h("input", { class: "in", value: R.name ?? R.playlist?.name ?? R.list.name, maxlength: 200, oninput: () => { R.name = name.value; keepRadio(); } });
    const save = h("button", { class: "btn primary" }, R.playlist && !R.name ? "Save over the old one" : "Save as playlist");
    const over = R.saved;
    save.onclick = async () => {
      save.disabled = true;
      const go = (replace) => api("/radio/save", { preview: R.list.id, name: name.value, replace, every: R.every || null });
      try {
        let done;
        try { done = await go(name.value.trim() === R.playlist?.name); } catch (e) {
          if (e.status !== 409 || !e.message.includes("already have")) throw e;
          if (!(await ask("Replace that playlist?", `There's already a radio called “${name.value.trim()}”. Its songs would be replaced by these.`, "Replace it"))) return;
          done = await go(true);
        }
        R.saved = { ...done, get };
        used.used += Math.min(get, room);
        draw();
        $list.firstChild.scrollIntoView({ block: "nearest" });
      } catch (e) {
        if (e.status === 410) { toast("That list was too old to save, so it was made again. Have a look, then save it."); look(); } else complain(e);
      } finally { save.disabled = false; }
    };
    fill($list,
      over ? h("div", { class: "good row", role: "status" }, h("span", { class: "grow" }, h("strong", {}, "It's in Navidrome now"), ` with the ${songs(over.there)} you have.`,
        over.get ? ` ${over.get} more ${over.get === 1 ? "joins" : "join"} as they arrive; you can leave this page.` : ""), h("a", { class: "btn", href: `#/playlist/${over.playlist}` }, "Open playlist")) : null,
      R.list.notes.length ? h("p", { class: "note" }, R.list.notes.map(capital).join(". ")) : null,
      h("div", { class: "panel" },
        h("div", { class: "lhead" },
          h("div", {}, h("h2", {}, songs(all.length)), h("div", { class: "dim" }, `${have} you have, ${get} to get`,
            R.left.length ? [` · ${R.left.length} left out `, h("a", { href: "#", onclick: (e) => { e.preventDefault(); R.left = []; changed(); } }, "Bring back")] : null)),
          h("button", { class: "btn", onclick: () => { R.seed = null; changed(); } }, "Reroll")),
        h("ol", { class: "songs" }, all.map((s, i) => h("li", {}, h("span", { class: "n" }, i + 1), playButton(s),
          h("div", { class: "what" }, h("div", { class: "who" }, h("div", { class: "strong" }, s.title), h("div", { class: "small" }, s.artist)), h("div", { class: "why" }, capital(s.reason))),
          s.server_song_id ? h("span", { class: "state here" }, "yours") : h("span", { class: "state coming" }, "new"),
          s.start ? h("span", { class: "gap" }) : neverButton(s, () => hiddenNow(s)), s.start ? null : h("button", { class: "ic bare", "aria-label": `Leave out ${s.title}, pick another`, title: "Leave it out, pick another", onclick: () => { R.left.push(s.key); changed(); } }, icon(ICONS.close, 14)))))),
      h("form", { class: "panel pad stack", onsubmit: (e) => { e.preventDefault(); save.click(); } },
        h("div", { class: "row" }, h("label", { class: "field grow" }, "Playlist name", name),
          h("label", { class: "field" }, "Renew it", renews(R.every, "Renew it", (v) => { R.every = v; keepRadio(); })), save),
        h("p", { class: "dim" }, get ? `Saving downloads ${songs(get)}.` : "You have all of these, so nothing is downloaded.",
          used?.limit ? ` You've used ${used.used} of your ${used.limit} downloads in the last 24 hours.` : "", get > room ? ` There's room for ${room} of them now.` : "")));
    save.type = "button"; // the form's own way to save, the Enter key, clicks it
  }
  controls();
  draw();
  if (R.starts.length && !R.list) later = setTimeout(look, 0);
  const title = h("div", { class: "head" }, h("h1", {}, R.playlist ? `Changing ${R.playlist.name}` : "Radio"), $over);
  return [title, h("div", { class: "radio" }, $make, $list)];
}

// -- playlists -------------------------------------------------------------------------
const EVERY = [["", "Never"], ["daily", "Every day"], ["weekly", "Every week"], ["14d", "Every two weeks"], ["30d", "Every 30 days"]];
function renews(value, label, onchange) {
  const all = EVERY.some(([v]) => v === (value || "")) ? EVERY : [...EVERY, [value, `Every ${value}`]]; // set some other way
  const pick = h("select", { class: "in", "aria-label": label, onchange: () => onchange(pick.value || null) }, all.map(([v, text]) => h("option", { value: v }, text)));
  pick.value = value || "";
  return pick;
}
function source(p) {
  if (p.radio?.listening) return `What you've been playing: ${p.radio.starts.map((s) => s[1]).join(", ")}${p.radio.style ? ` (${p.radio.style})` : ""}`;
  if (p.radio) return `Radio: ${p.radio.starts.map((s) => s[1]).join(", ")}${p.radio.style ? ` (${p.radio.style})` : ""}`;
  if ((p.source || "").startsWith("lb:") || (p.source || "").includes("listenbrainz.org")) return "ListenBrainz";
  if ((p.source || "").startsWith("the radio of")) return p.source.replace(/^the radio of/, "Radio:").replace(/, seed \d+$/, "");
  return "Imported list";
}
function progress(p) {
  const out = [];
  const whole = p.songs_there >= p.songs_asked;
  if (p.to_review) out.push(h("div", {}, h("a", { class: "state ask", href: "#/review" }, `${p.to_review} to review`)));
  out.push(h("div", { class: p.coming ? "state coming" : "state here" }, whole ? "Complete" : `${p.songs_there} of ${p.songs_asked} there`));
  if (p.coming) out.push(h("div", { class: "dim" }, `${p.coming} on their way`));
  if (p.missing) out.push(h("div", { class: "dim" }, `${p.missing} couldn't be found`));
  if (p.over_limit) out.push(h("div", { class: "dim" }, `${p.over_limit} over the download limit`));
  return out;
}
async function pagePlaylists() {
  const [{ playlists }, { subscriptions }] = await Promise.all([api("/playlists"), api("/subscriptions")]);
  const every = (p) => {
    const own = p.renewal?.every, listed = EVERY.find(([v]) => v === own);
    return listed ? listed[1] : own ? `every ${own}` : subscriptions.find((s) => s.id === p.subscription)?.every || "never";
  };
  setTimeout(() => badge(playlists));
  if (playlists.some((p) => p.coming)) again(8000, render);
  return [
    h("div", { class: "head" }, h("h1", {}, "Playlists"), h("a", { class: "btn primary", href: "#/radio", onclick: () => { R = freshRadio(); keepRadio(); } }, "New radio")),
    playlists.length ? h("div", { class: "panel box" }, h("table", { class: "t fold" },
      h("thead", {}, h("tr", {}, ["Playlist", "Made from", "Renews", "Songs", "Last changed"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, playlists.map((p) => h("tr", {},
        h("th", { scope: "row" }, h("a", { href: `#/playlist/${p.id}` }, p.name)), h("td", { class: "small" }, source(p)),
        h("td", { class: "small" }, capital(every(p)), p.renewal?.next ? h("div", { class: "dim" }, `next ${when(p.renewal.next)}`) : null, p.renewal?.failed ? h("div", { class: "state no" }, "last time failed") : null), h("td", {}, progress(p)), h("td", { class: "small" }, when(p.updated)))))))
      : h("div", { class: "panel wait" }, h("p", {}, "No playlists yet. The first one starts with a song."), h("a", { class: "btn primary", href: "#/radio" }, "Make a radio")),
  ];
}

const STATES = {
  offered: ["here", "here"], coming: ["on its way", "coming"], uploading: ["waiting for its uploader", "coming"], waiting: ["needs your review", "ask"],
  missing: ["not found", "no"], blocked: ["blocked", "no"], "over limit": ["over the download limit", "no"], skipped: ["skipped", "no"],
};
const DOES = { fetch: "Take its pick", review: "Ask me", skip: "Leave them out", mixed: "it depends how sure" };
const does = (what) => (what === "mixed" ? DOES.mixed : DOES[what].toLowerCase());
const taken = (r, say) => toast(r.taken ? `${say} ${songs(r.taken)} that ${r.taken === 1 ? "was" : "were"} waiting ${r.taken === 1 ? "is" : "are"} on the way.` : say);
/** What to do with songs trawlerr isn't sure of, wherever a playlist has no say of its own. */
function unsureChoice(u, then) {
  const usual = u.usual === u.usual_scheduled ? does(u.usual) : `${does(u.usual)}; playlists that renew themselves: ${does(u.usual_scheduled)}`;
  const pick = h("select", { class: "in", "aria-label": "When trawlerr isn't sure of a song", onchange: async () => {
    try { taken(await api("/unsure", { choice: pick.value || null }), "Saved."); then(); } catch (e) { complain(e); }
  } }, [["", `The server's default (${usual})`], ["review", "Ask me"], ["fetch", "Take its pick"], ["scheduled", "Take its pick in playlists that renew themselves, else ask me"]]
    .map(([v, text]) => h("option", { value: v }, text)));
  pick.value = u.choice || "";
  return h("label", { class: "field" }, h("span", { class: "strong" }, "When trawlerr isn't sure of a song"), pick, h("span", { class: "dim" }, "A playlist's own page can say otherwise."));
}
async function pagePlaylist(id) {
  const box = h("div", { class: "stack" });
  async function load() {
    const p = await api(`/playlists/${id}`);
    fill(box, view(p));
    if (p.coming || p.to_review || p.renewal?.running) again(p.renewal?.running ? 3000 : 6000, load);
  }
  const act = (what) => async () => { try { await what(); } catch (e) { complain(e); } };
  function unsure(p) {
    const pick = h("select", { class: "in", onchange: act(async () => { taken(await api(`/playlists/${id}/unsure`, { unsure: pick.value || null }), "Saved."); await load(); }) },
      [["", `As usual (${does(p.unsure_usual)})`], ...["fetch", "review", "skip"].map((v) => [v, DOES[v]])].map(([v, text]) => h("option", { value: v }, text)));
    pick.value = p.unsure || "";
    return pick;
  }
  function renewal(p) {
    const r = p.renewal, set = (body) => act(async () => { await api(`/playlists/${id}/renewal`, body); await load(); })();
    const say = (n) => (n >= r.of ? "All of them" : `${n} of ${r.of}`);
    const out = h("output", {}, say(r.change));
    const range = h("input", { type: "range", min: 1, max: Math.max(1, r.of), value: r.change, "aria-label": "How many songs change", "aria-valuetext": say(r.change),
      oninput: () => { const text = say(Number(range.value)); out.textContent = text; range.setAttribute("aria-valuetext", text); }, onchange: () => set({ change: Number(range.value) }) });
    return h("div", { class: "stack" },
      h("div", { class: "row" }, h("span", { class: "strong" }, "Renews itself"), h("span", { class: "push" }, renews(r.every, "How often it renews itself", (v) => set({ every: v })))),
      r.of > 1 ? h("div", { class: "knob" }, h("div", { class: "t" }, "Songs that change", out), range, h("div", { class: "e" }, h("span", {}, "one song"), h("span", {}, "all of them"))) : null,
      h("p", { class: "dim" }, "Songs you've heard and those there the longest go first. What you starred stays longest" + (p.radio?.listening ? "." : ", and the starting song always stays.")),
      h("div", { class: "row" }, h("span", { class: "dim grow" }, r.running ? "Finding new songs for it" : r.next ? `Next ${when(r.next)}` : ""),
        h("button", { class: "btn", disabled: r.running, onclick: act(async () => { await api(`/playlists/${id}/renew`, {}); toast("Finding new songs for it. That can take a minute."); await load(); }) }, r.running ? "Renewing" : "Renew now")),
      r.failed && !r.running ? h("p", { class: "note" }, `It couldn't be renewed last time: ${r.failed}`) : null);
  }
  function view(p) {
    const all = [...p.songs, ...p.left_out.filter((s) => s.status !== "removed")].sort((a, b) => a.position - b.position);
    const parts = [`${p.songs.length} here`, p.coming && `${p.coming} on their way`, p.to_review && `${p.to_review} to review`, p.missing && `${p.missing} not found`, p.over_limit && `${p.over_limit} over the download limit`];
    const plays = (s) => (s.reactions?.plays ? h("div", { class: "dim" }, `played ${s.reactions.plays === 1 ? "once" : `${s.reactions.plays} times`}`) : null);
    const keep = h("button", { type: "button", role: "switch", "aria-checked": String(p.keep_added), "aria-label": "Keep songs I add",
      onclick: act(async () => { await api(`/playlists/${id}/keep-added`, { keep: !p.keep_added }); await load(); }) }, h("i"));
    return [
      h("div", {}, h("a", { class: "small", href: "#/playlists" }, "All playlists")),
      h("div", { class: "head" }, h("h1", {}, p.name),
        p.radio && (p.missing || p.over_limit) && !p.coming ? h("button", { class: "btn", onclick: act(async () => { await api(`/playlists/${id}/more`, {}); toast("Asking for them again"); await load(); }) }, `Try the other ${p.missing + p.over_limit} again`) : null,
        p.radio ? h("a", { class: "btn", href: "#/radio", onclick: () => {
          R = { ...freshRadio(), starts: p.radio.starts.map(([artist, title]) => ({ artist, title })), listening: Boolean(p.radio.listening), style: p.radio.style, set: { ...p.radio.settings }, seed: p.radio.seed, every: p.renewal.every, playlist: { id: p.id, name: p.name } };
          keepRadio();
        } }, "Change this radio") : null),
      h("div", { class: "two" },
        h("div", { class: "stack" },
          h("div", {}, h("h2", {}, songs(all.length)), h("p", { class: "dim" }, parts.filter(Boolean).join(", "))),
          h("div", { class: "panel box" }, h("table", { class: "t fold play" },
            h("thead", {}, h("tr", {}, h("th", { class: "p", scope: "col" }, h("span", { class: "sr" }, "Listen")), ["Song", "Why it's here", "Status"].map((t) => h("th", { scope: "col" }, t)), h("th", { class: "x", scope: "col" }, h("span", { class: "sr" }, "Artist")))),
            h("tbody", {}, all.map((s) => h("tr", {}, h("td", { class: "p" }, playButton(s)),
              h("th", { scope: "row" }, h("div", { class: "strong" }, s.title), h("div", { class: "dim" }, s.artist)), h("td", { class: "small" }, capital(s.reason)),
              h("td", {}, h("span", { class: `state ${(STATES[s.status] || STATES.skipped)[1]}` }, (STATES[s.status] || [s.status])[0]),
                s.status === "waiting" ? h("div", {}, h("a", { class: "small", href: "#/review" }, "Review it")) : null,
                s.why_not && s.status !== "offered" ? h("div", { class: "dim" }, s.why_not) : null, plays(s)),
              h("td", { class: "x" }, p.radio ? neverButton(s, () => toast(`${s.artist} won't be suggested any more. ${p.renewal?.every ? "What's here goes when the radio renews." : ""}`)) : null))),
            p.added.map((s) => h("tr", {}, h("td", { class: "p" }, playButton(s)), h("th", { scope: "row" }, h("div", { class: "strong" }, s.title), h("div", { class: "dim" }, s.artist)),
              h("td", { class: "small" }, "You added this one"), h("td", {}, h("span", { class: "state here" }, "here")), h("td", { class: "x" })))))),
          p.removed.length ? [h("div", {}, h("h2", {}, "You took out"), h("p", { class: "dim" }, "They don't come back to this playlist, but other playlists can still have them.")),
            h("div", { class: "panel" }, h("table", { class: "t" }, h("tbody", {}, p.removed.map((s) => h("tr", {}, h("th", { scope: "row" }, h("div", { class: "strong" }, s.title), h("div", { class: "dim" }, s.artist)),
              h("td", { width: "130px" }, h("button", { class: "btn", onclick: act(async () => { await api(`/playlists/${id}/restore`, { id: s.id }); toast(`${s.title} can come back when the playlist is next made`); await load(); }) }, "Let it back in")))))))] : null),
        h("section", { class: "panel pad stack", "aria-label": "This playlist" },
          h("div", { class: "switch" }, h("span", {}, h("span", { class: "strong" }, "Keep songs I add"), h("br"), h("span", { class: "dim" }, "They stay when it's made again")), keep),
          h("div", {}, h("div", { class: "strong" }, "Made from"), h("div", { class: "small" }, source(p)), h("div", { class: "dim" }, `Last changed ${when(p.updated)}`)),
          h("label", { class: "field" }, h("span", { class: "strong" }, "When trawlerr isn't sure of a song"), unsure(p)),
          p.renewal ? renewal(p) : null,
          p.songs.length ? h("div", { class: "row" }, h("span", { class: "dim grow" }, "Keep it as it is now, as a playlist that doesn't change"), h("button", { class: "btn", onclick: act(async () => {
            const day = new Date().toLocaleDateString([], { day: "numeric", month: "long" });
            const name = await askFor("Keep a copy", "It gets the songs that are here now, and reckonerr leaves it alone from then on.", `${p.name}, ${day}`, "Make the copy");
            if (!name) return;
            const made = await api(`/playlists/${id}/copy`, { name });
            toast(`${made.name} is in Navidrome, with ${songs(made.songs)}`);
          }) }, "Keep a copy")) : null,
          p.subscription ? h("p", { class: "dim" }, "It's renewed on a schedule, from the config.") : h("div", {}, h("button", { class: "btn danger", onclick: act(async () => {
            if (!(await ask("Delete this playlist?", `“${p.name}” disappears from Navidrome. Its songs stay in the library for now, like any others.`, "Delete it", true))) return;
            await api(`/playlists/${id}/delete`, {});
            toast(`${p.name} is deleted`);
            location.hash = "#/playlists";
          }) }, "Delete playlist")))),
    ];
  }
  await load();
  return box;
}

// -- what they listen to, in a music app -------------------------------------------------
const HOW = { played: ["played", "here"], skipped: ["skipped", "ask"], left: ["stopped", "dim"] };
/** The rules for skips. Each is saved as soon as it's changed. */
function skipRules(now, redraw) {
  const save = async (settings, say) => { try { redraw(await api("/skips", { settings })); toast(say); } catch (e) { complain(e); redraw(now); } };
  const number = (name, before, after, dim) => {
    const [low, high] = now.limits[name];
    const input = h("input", { class: "in", type: "number", min: low, max: high, step: name.endsWith("_hours") ? "any" : 1, required: true, value: now.settings[name], width: "84px", id: `skip-${name}`,
      onchange: () => { if (!input.checkValidity()) return void input.reportValidity(); save({ [name]: Number(input.value) }, "Saved."); } });
    return h("div", { class: "rule" }, h("label", { for: `skip-${name}` }, before, dim ? h("span", { class: "dim" }, dim) : null), h("span", { class: "unit" }, input, h("span", { class: "dim" }, after)));
  };
  const forgive = h("button", { type: "button", role: "switch", "aria-checked": String(now.settings.forgive), "aria-label": "Playing a song makes up for skipping it",
    onclick: () => save({ forgive: !now.settings.forgive }, "Saved.") }, h("i"));
  return [
    h("h2", {}, "What a skip does"),
    number("song_times", "A song stays out once it's skipped", "times"),
    number("song_days", "and that lasts for", "days", "0: it may come back at once"),
    number("artist_times", "An artist has a rest after", "skips", "0: never"),
    number("artist_hours", "if they happen within", "hours", "the rest is as long"),
    h("div", { class: "switch" }, h("span", {}, "Playing a song makes up for skipping it", h("span", { class: "dim" }, "and for skipping others by its artist")), forgive),
    number("repeat_hours", "Songs just heard or offered don't repeat for", "hours"),
    h("h2", {}, "What counts as a skip"),
    number("played_percent", "It counts as played after", "% of it"),
    number("played_seconds", "or after this, if that's sooner", "seconds", "0: only the percentage counts"),
    number("ignore_seconds", "Ignore songs left sooner than", "seconds", "going through the queue"),
    number("moved_on_seconds", "A song I stop is skipped if another starts within", "seconds"),
    h("p", { class: "dim" }, "What counts as a skip is decided when a song ends, so changes there are for songs from now on."),
    now.own.length ? h("div", {}, h("button", { class: "btn", onclick: () => save(null, "Back to the server's settings.") }, "Back to the server's settings")) : null,
  ];
}
async function pageListening() {
  const [{ plays }, rules] = await Promise.all([api("/live/heard"), api("/skips")]);
  const $rules = h("section", { class: "panel pad stack", "aria-label": "Skips" }), $plays = h("div", {});
  const redraw = (now) => {
    const at = $rules.contains(document.activeElement) ? document.activeElement.id : null;
    fill($rules, skipRules(now, redraw));
    if (at) document.getElementById(at)?.focus();
  };
  const list = (all) => fill($plays, all.length ? h("div", { class: "panel box" }, h("table", { class: "t fold" },
    h("thead", {}, h("tr", {}, ["Song", "What it counted as", "When"].map((t) => h("th", { scope: "col" }, t)))),
    h("tbody", {}, all.map((s) => h("tr", {}, h("th", { scope: "row" }, h("span", { class: "strong" }, s.title), h("div", { class: "dim" }, s.artist)),
      h("td", {}, h("span", { class: `state ${HOW[s.how][1]}` }, HOW[s.how][0]), h("span", { class: "dim" }, ` at ${mmss(s.position) || "0:00"}${s.length ? ` of ${mmss(s.length)}` : ""}`)),
      h("td", { class: "small" }, when(s.at)))))))
    : h("div", { class: "panel wait" }, h("p", {}, "Nothing yet. This fills up when Navidrome has reckonerr's plugin and you play something in your music app."),
      h("a", { class: "btn", href: "https://github.com/DaCull/reckonerr/blob/main/docs/navidrome.md", target: "_blank", rel: "noreferrer" }, "How to install it")));
  const look = async () => { list((await api("/live/heard")).plays); again(20000, look); };
  list(plays);
  redraw(rules);
  again(20000, look);
  return [h("h1", {}, "Listening"),
    h("p", { class: "dim" }, "What you played in your music app, and what the radio there (its Instant Mix) makes of it."),
    h("div", { class: "two" }, $plays, $rules)];
}

// -- activity --------------------------------------------------------------------------
async function bugReport() {
  let text;
  try { text = (await api("/report")).text; } catch (e) { return complain(e); }
  const area = h("textarea", { class: "in report", readonly: true, rows: 16, "aria-label": "The report" });
  area.value = text;
  const copy = h("button", { class: "btn primary", onclick: async () => {
    try { await navigator.clipboard.writeText(text); } catch { area.select(); document.execCommand("copy"); } // no clipboard over plain HTTP
    copy.textContent = "Copied";
  } }, "Copy");
  const d = h("dialog", { "aria-label": "Bug report", class: "wide" }, h("div", { class: "stack" }, h("h2", {}, "Bug report"),
    h("p", { class: "dim" }, "Paste this into an issue on GitHub, with what you did and what happened. It names no songs, people or addresses, but have a look before you post it."),
    area, h("div", { class: "row" }, h("button", { class: "btn", onclick: () => d.close() }, "Close"),
      h("a", { class: "btn", href: "https://github.com/DaCull/reckonerr/issues/new/choose", target: "_blank", rel: "noreferrer" }, "Open an issue"), copy)));
  d.addEventListener("close", () => d.remove());
  document.body.append(d);
  d.showModal();
}
async function pageActivity() {
  const [{ limits }, { runs }, { playlists }, u] = await Promise.all([api("/limits"), api("/runs?count=30"), api("/playlists"), api("/unsure")]);
  const l = limits[0], review = playlists.reduce((n, p) => n + p.to_review, 0), seen = new Set();
  if (playlists.some((p) => p.coming)) again(8000, render);
  const latest = (r) => { const first = !seen.has(r.playlist); seen.add(r.playlist); return first ? playlists.find((p) => p.id === r.playlist) : null; };
  const kind = { radio: "Radio", listenbrainz: "ListenBrainz", file: "Imported list" };
  return [
    h("div", { class: "head" }, h("h1", {}, "Activity"), h("button", { class: "btn", onclick: bugReport }, "Bug report")),
    h("section", { class: "panel pad stack" },
      h("div", { class: "row" }, h("h2", {}, l.limit === null ? `${songs(l.used)} downloaded in the last 24 hours` : `${l.used} of ${l.limit} downloads used in the last 24 hours`),
        l.more_at ? h("span", { class: "push dim" }, `room for more from ${when(l.more_at)}`) : null),
      l.limit ? h("div", { class: "meter", role: "img", "aria-label": `${l.used} of ${l.limit} used` }, h("div", { width: `${Math.min(100, (100 * l.used) / l.limit)}%` })) : null),
    review ? h("section", { class: "panel pad row" }, h("div", { class: "grow" }, h("h2", {}, `${songs(review)} to review`), h("p", { class: "dim" }, "trawlerr found something, but isn't sure it's the right one.")), h("a", { class: "btn primary", href: "#/review" }, "Review")) : null,
    h("section", { class: "panel pad" }, unsureChoice(u, render)),
    h("h2", {}, "What was made or renewed"),
    runs.length ? h("div", { class: "panel box" }, h("table", { class: "t fold" },
      h("thead", {}, h("tr", {}, ["Playlist", "How it went", "When"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, runs.map((r) => {
        const p = latest(r);
        return h("tr", {}, h("th", { scope: "row" }, p ? h("a", { href: `#/playlist/${r.playlist}` }, r.name) : r.name, h("div", { class: "dim" }, kind[r.tool] || r.tool)),
          h("td", {}, p ? progress(p) : h("span", { class: "dim" }, `${r.offered} of ${songs(r.songs)}`)), h("td", { class: "small" }, when(r.at)));
      })))) : h("p", { class: "dim" }, "Nothing yet."),
  ];
}

// -- reviews ---------------------------------------------------------------------------
async function pageReview() {
  const [{ reviews }, u] = await Promise.all([api("/reviews"), api("/unsure")]);
  const choice = h("section", { class: "panel pad" }, unsureChoice(u, render));
  const all = h("button", { class: "btn primary", onclick: async () => {
    all.disabled = true;
    try { const r = await api("/reviews/accept", {}); toast(`${songs(r.taken)} on the way`); setTimeout(render, 500); } catch (e) { complain(e); all.disabled = false; }
  } }, "Take all of its picks");
  const $all = h("div", { class: "stack" });
  const none = () => h("div", { class: "panel wait" }, h("p", {}, "Nothing to review. Songs trawlerr isn't sure of show up here."));
  if (!reviews.length) return [h("h1", {}, "Review"), choice, none()];
  for (const r of reviews) {
    const card = h("section", { class: "panel review", "aria-label": r.wanted.title });
    const say = (body, text) => async () => {
      for (const b of card.querySelectorAll("button")) b.disabled = true;
      try {
        await api(`/reviews/${r.plan}/${r.row}`, body);
        card.remove();
        toast(`${r.wanted.title}: ${text}`);
        if (!$all.children.length) $all.append(none());
      } catch (e) { complain(e); for (const b of card.querySelectorAll("button")) b.disabled = false; }
    };
    const rec = r.recording;
    add(card, [
      h("div", { class: "row" }, playButton(r.wanted), h("div", { class: "grow" }, h("div", { class: "strong" }, r.wanted.title), h("div", { class: "dim" }, [r.wanted.artist, mmss(r.wanted.length), `for ${r.playlist_name}`].filter(Boolean).join(" · "))),
        r.expires_at ? h("span", { class: "dim" }, `answer by ${when(r.expires_at)}`) : null),
      h("p", { class: "small" }, `Why it's waiting: ${r.why}`),
      rec.title ? h("p", { class: "small" }, "trawlerr's pick: ", h("span", { class: "strong" }, `${rec.artist} - ${rec.title}`), ` ${mmss(rec.length)}`, rec.identified ? "" : " (not on MusicBrainz)") : null,
      r.candidates.length ? h("ol", { class: "cands" }, r.candidates.map((c) => h("li", {},
        h("span", { class: "file" }, String(c.file || "").split(/[\\/]/).slice(-2).join(" / ")), h("span", { class: "dim" }, [c.format, mmss(c.length)].filter(Boolean).join(" · ")),
        c.length_matches === false ? h("span", { class: "state no" }, "length differs") : c.length_matches ? h("span", { class: "state here" }, "length fits") : null,
        h("button", { class: "btn", onclick: say({ action: "pick", candidate: c.candidate }, "getting that one") }, "Get this one")))) : null,
      r.alternatives.length ? h("details", {}, h("summary", { class: "small" }, "It's another recording"), h("ol", { class: "cands" }, r.alternatives.map((a) => h("li", {},
        h("span", { class: "file" }, `${a.title}${a.disambiguation ? ` (${a.disambiguation})` : ""}`, a.album ? h("span", { class: "dim" }, ` · ${a.album}`) : null), h("span", { class: "dim" }, mmss(a.length)),
        h("button", { class: "btn", onclick: say({ action: "retry", mbid: a.mbid }, "looking for that recording") }, "Look for this"))))) : null,
      h("div", { class: "row" }, h("button", { class: "btn primary", onclick: say({ action: "accept" }, "getting it") }, "Take trawlerr's pick"),
        h("button", { class: "btn", onclick: say({ action: "another" }, "looking further") }, "Look further"), h("button", { class: "btn danger", onclick: say({ action: "cancel" }, "left out") }, "Leave it out")),
    ]);
    $all.append(card);
  }
  return [h("div", { class: "head" }, h("h1", {}, "Review"), all), choice, h("p", { class: "dim" }, "Songs trawlerr found something for, without being sure. The play button is Deezer's 30 seconds of the song that was wanted."), $all];
}

// -- off it goes -----------------------------------------------------------------------
window.addEventListener("hashchange", render);
api("/me").then((r) => { me = r.users.length === 1 && r.signed_in ? r.name : null; }).catch(() => {}).finally(render);
