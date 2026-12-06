// @ts-check
/**
 * jobbot dashboard. Everything under data/ is encrypted by the bot (jobbot/site.py):
 *   key  = PBKDF2-SHA256(password, salt, iterations) -> AES-256-GCM
 *   blob = 12-byte nonce || ciphertext+tag, with the blob's path as additional data.
 * The password never leaves this page; the derived key is non-extractable and, with
 * "remember me", kept in this browser's IndexedDB (it can be used, never read back).
 */

/**
 * @typedef {{format:number, kdf:string, iterations:number, salt:string, cipher:string, build:string}} Meta
 * @typedef {{blob:string, name:string, type:string, size:number}} FileRef
 * @typedef {{resume:FileRef|null, letter:FileRef|null, screenshot:FileRef|null}} Files
 * @typedef {{id:string, company:string, title:string, location:string, remote:boolean, source:string,
 *            score:number, posted:number, url:string|null, apply:string|null, status:string, label:string,
 *            detail:string, questions:string[], ai:boolean, files:Files, letter_text:string|null}} Job
 * @typedef {{id:string, title:string, company:string, url:string|null, status:string, label:string, ts:number}} Waiting
 * @typedef {{submitted?:number, attempts?:number, today?:number, target?:number, minutes?:number,
 *            mode?:string, ai_calls?:number, ai_answered?:number}} Run
 * @typedef {{format:number, generated:string, run:Run, jobs:Job[], waiting:Waiting[]}} Manifest
 */

const REMEMBER_DAYS = 30;
const IDLE_LOCK_MINUTES = 30;
const NEEDS_YOU = ["verification", "captcha", "needs_answers", "manual", "unconfirmed", "rejected", "error"];
const ORDER = ["needs_answers", "verification", "captcha", "manual", "unconfirmed", "rejected", "error",
               "submitted", "dry_run_ok", "ineligible", "closed"];
const TONE = /** @type {Record<string,string>} */ ({
  submitted: "ok", dry_run_ok: "ok", verification: "warn", captcha: "warn", needs_answers: "warn",
  manual: "info", unconfirmed: "info", rejected: "bad", error: "bad", ineligible: "", closed: "",
});
const FILTERS = [
  { id: "all", label: "All", test: (/** @type {Job} */ j) => true },
  { id: "you", label: "Needs you", test: (/** @type {Job} */ j) => NEEDS_YOU.includes(j.status) },
  { id: "submitted", label: "Submitted", test: (/** @type {Job} */ j) => j.status === "submitted" || j.status === "dry_run_ok" },
  { id: "manual", label: "Apply yourself", test: (/** @type {Job} */ j) => j.status === "manual" },
  { id: "needs_answers", label: "Needs answers", test: (/** @type {Job} */ j) => j.status === "needs_answers" },
  { id: "verification", label: "Email code", test: (/** @type {Job} */ j) => j.status === "verification" },
  { id: "captcha", label: "CAPTCHA", test: (/** @type {Job} */ j) => j.status === "captcha" },
  { id: "other", label: "Other", test: (/** @type {Job} */ j) => ["unconfirmed", "rejected", "error", "ineligible", "closed"].includes(j.status) },
];

/** @template {HTMLElement} T @param {string} id @returns {T} */
const $ = (id) => /** @type {T} */ (document.getElementById(id));
const enc = new TextEncoder();

/* ---------------------------------------------------------------- storage helpers */

/** localStorage that never throws (private windows, blocked storage) */
const store = {
  /** @param {string} k */ get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  /** @param {string} k @param {string} v */ set(k, v) { try { localStorage.setItem(k, v); } catch { /* ignore */ } },
  /** @param {string} k */ del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
};

/** @returns {Promise<IDBDatabase|null>} */
function db() {
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open("jobbot", 1);
      req.onupgradeneeded = () => req.result.createObjectStore("keys");
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch { resolve(null); }
  });
}

/** @param {string} salt @param {CryptoKey|null} key */
async function rememberKey(salt, key) {
  const d = await db();
  if (!d) return;
  await new Promise((resolve) => {
    const tx = d.transaction("keys", "readwrite");
    const os = tx.objectStore("keys");
    if (key) os.put({ key, salt, expires: Date.now() + REMEMBER_DAYS * 864e5 }, "main");
    else os.delete("main");
    tx.oncomplete = tx.onerror = () => resolve(null);
  });
}

/** @param {string} salt @returns {Promise<CryptoKey|null>} */
async function recalledKey(salt) {
  const d = await db();
  if (!d) return null;
  return new Promise((resolve) => {
    const req = d.transaction("keys").objectStore("keys").get("main");
    req.onsuccess = () => {
      const v = req.result;
      resolve(v && v.salt === salt && v.expires > Date.now() ? v.key : null);
    };
    req.onerror = () => resolve(null);
  });
}

/* ---------------------------------------------------------------- crypto */

/** @param {string} b64 */
const b64bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));

/** @param {string} password @param {Meta} meta @returns {Promise<CryptoKey>} */
async function deriveKey(password, meta) {
  const base = await crypto.subtle.importKey("raw", enc.encode(password), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey(
    { name: "PBKDF2", hash: "SHA-256", salt: b64bytes(meta.salt), iterations: meta.iterations },
    base, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
}

/** Fetch data/<name> and decrypt it. @param {CryptoKey} key @param {string} name @returns {Promise<ArrayBuffer>} */
async function openBlob(key, name) {
  const res = await fetch(`data/${name}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`${name}: HTTP ${res.status}`);
  const buf = new Uint8Array(await res.arrayBuffer());
  return crypto.subtle.decrypt(
    { name: "AES-GCM", iv: buf.slice(0, 12), additionalData: enc.encode(name) }, key, buf.slice(12));
}

/* ---------------------------------------------------------------- state */

/** @type {{meta: Meta|null, key: CryptoKey|null, data: Manifest|null, filter: string, query: string,
 *          sort: string, hideDone: boolean, current: number, visible: Job[], urls: Map<string,string>,
 *          idle: number}} */
const S = {
  meta: null, key: null, data: null, filter: store.get("jobbot.filter") || "you", query: "",
  sort: store.get("jobbot.sort") || "status", hideDone: store.get("jobbot.hideDone") === "1",
  current: -1, visible: [], urls: new Map(), idle: 0,
};

/** @returns {Set<string>} */
function doneSet() {
  try { return new Set(JSON.parse(store.get("jobbot.done") || "[]")); } catch { return new Set(); }
}
/** @param {string} id */
function toggleDone(id) {
  const s = doneSet();
  s.has(id) ? s.delete(id) : s.add(id);
  store.set("jobbot.done", JSON.stringify([...s].slice(-2000)));
  render();
}

/* ---------------------------------------------------------------- small UI helpers */

/**
 * Create an element. Text is always set with textContent: nothing from the data is parsed as HTML.
 * @param {string} tag @param {Record<string, any>} [attrs] @param {(Node|string|null|undefined|false)[]} [kids]
 */
function h(tag, attrs = {}, kids = []) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids) if (kid) el.append(kid);
  return el;
}

/** Only http(s) links are ever rendered. @param {string|null} url */
const safe = (url) => (url && /^https?:\/\//i.test(url) ? url : null);

let toastTimer = 0;
/** @param {string} msg */
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => (t.hidden = true), 2400);
}

/** @param {number} ms */
function ago(ms) {
  const s = Math.max(0, (Date.now() - ms) / 1000);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

/** @param {string} text */
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { toast("Copy failed - select and copy manually"); }
}

/* ---------------------------------------------------------------- files */

/** @param {FileRef} ref @returns {Promise<string>} an object URL for the decrypted file */
async function fileUrl(ref) {
  const hit = S.urls.get(ref.blob);
  if (hit) return hit;
  if (!S.key) throw new Error("locked");
  const data = await openBlob(S.key, ref.blob);
  const url = URL.createObjectURL(new Blob([data], { type: ref.type }));
  S.urls.set(ref.blob, url);
  return url;
}

/** @param {FileRef} ref */
async function view(ref) {
  const dlg = /** @type {HTMLDialogElement} */ ($("viewer"));
  const body = $("viewer-body");
  body.replaceChildren(h("div", { class: "spinner", "aria-label": "Decrypting" }));
  $("viewer-title").textContent = ref.name;
  if (!dlg.open) dlg.showModal();
  try {
    const url = await fileUrl(ref);
    const dl = /** @type {HTMLAnchorElement} */ ($("viewer-download"));
    const op = /** @type {HTMLAnchorElement} */ ($("viewer-open"));
    dl.href = url; dl.download = ref.name; op.href = url;
    body.replaceChildren(ref.type.startsWith("image/")
      ? h("img", { src: url, alt: ref.name })
      : h("iframe", { src: url, title: ref.name }));
  } catch (e) {
    body.replaceChildren(h("p", { class: "error", text: `Could not open the file (${/** @type {Error} */ (e).message}).` }));
  }
}

/** @param {FileRef} ref */
async function download(ref) {
  try {
    const a = h("a", { href: await fileUrl(ref), download: ref.name });
    document.body.append(a); a.click(); a.remove();
  } catch { toast("Download failed"); }
}

/* ---------------------------------------------------------------- rendering */

function visibleJobs() {
  if (!S.data) return [];
  const f = FILTERS.find((x) => x.id === S.filter) || FILTERS[0];
  const q = S.query.trim().toLowerCase();
  const done = doneSet();
  const rank = (/** @type {string} */ s) => { const i = ORDER.indexOf(s); return i < 0 ? 99 : i; };
  const list = S.data.jobs.filter((j) => f.test(j)
    && (!S.hideDone || !done.has(j.id))
    && (!q || `${j.company} ${j.title} ${j.location} ${j.label}`.toLowerCase().includes(q)));
  const by = {
    status: (/** @type {Job} */ a, /** @type {Job} */ b) => rank(a.status) - rank(b.status) || b.score - a.score,
    score: (/** @type {Job} */ a, /** @type {Job} */ b) => b.score - a.score,
    company: (/** @type {Job} */ a, /** @type {Job} */ b) => a.company.localeCompare(b.company) || a.title.localeCompare(b.title),
    newest: (/** @type {Job} */ a, /** @type {Job} */ b) => (b.posted || 0) - (a.posted || 0),
  };
  return list.sort(by[/** @type {keyof typeof by} */ (S.sort)] || by.status);
}

/** Set through the CSSOM: the Content-Security-Policy blocks inline style attributes. @param {number} pct */
function barFill(pct) {
  const span = h("span");
  span.style.width = `${pct}%`;
  return span;
}

function renderStats() {
  const d = /** @type {Manifest} */ (S.data);
  const r = d.run || {};
  const count = (/** @type {(j: Job) => boolean} */ t) => d.jobs.filter(t).length;
  const target = r.target || 0, today = r.today || 0;
  const pct = target ? Math.min(100, Math.round((today / target) * 100)) : 0;
  const cards = [
    ["Submitted this run", String(r.submitted ?? count((j) => j.status === "submitted"))],
    ["Today", target ? `${today} / ${target}` : String(today), pct],
    ["Needs you", String(count((j) => NEEDS_YOU.includes(j.status)))],
    ["Apply yourself", String(count((j) => j.status === "manual"))],
    ["Waiting (14 days)", String(d.waiting.length)],
  ];
  $("stats").replaceChildren(...cards.map(([label, value, bar]) => h("div", { class: "stat" }, [
    h("span", { class: "muted", text: String(label) }), h("b", { text: String(value) }),
    typeof bar === "number" ? h("div", { class: "bar", role: "progressbar", "aria-valuenow": bar, "aria-valuemin": 0, "aria-valuemax": 100 },
      [barFill(bar)]) : null,
  ])));
  const when = new Date(d.generated);
  $("run-line").textContent = `Last run ${ago(when.getTime())}` + (r.mode ? ` · ${r.mode}` : "")
    + (r.ai_calls ? ` · AI answered ${r.ai_answered ?? 0}/${r.ai_calls}` : "");
  $("generated").textContent = `Updated ${when.toLocaleString()}`;
}

function renderChips() {
  const d = /** @type {Manifest} */ (S.data);
  $("chips").replaceChildren(...FILTERS.map((f, i) => h("button", {
    class: "chip", role: "tab", "aria-selected": String(S.filter === f.id), title: `${f.label} (${i + 1})`,
    onclick: () => { S.filter = f.id; store.set("jobbot.filter", f.id); S.current = -1; render(); },
  }, [f.label + " ", h("span", { class: "n", text: String(d.jobs.filter(f.test).length) })])));
}

/** @param {Job} j @param {number} i @param {Set<string>} done */
function card(j, i, done) {
  const isDone = done.has(j.id);
  const tone = TONE[j.status] || "";
  const apply = safe(j.apply) || safe(j.url);
  const f = j.files || { resume: null, letter: null, screenshot: null };
  const actions = [
    apply && h("a", { class: "button primary", href: apply, target: "_blank", rel: "noopener noreferrer",
      text: j.status === "submitted" ? "Open posting" : "Apply ↗" }),
    safe(j.url) && j.apply && h("a", { class: "button ghost", href: safe(j.url), target: "_blank", rel: "noopener noreferrer", text: "Posting ↗" }),
    f.resume && h("button", { onclick: () => view(/** @type {FileRef} */ (f.resume)), text: "Resume" }),
    f.resume && h("button", { class: "ghost", "aria-label": "Download resume", title: "Download resume",
      onclick: () => download(/** @type {FileRef} */ (f.resume)), text: "⬇" }),
    f.letter && h("button", { onclick: () => view(/** @type {FileRef} */ (f.letter)), text: "Cover letter" }),
    j.letter_text && h("button", { class: "ghost", onclick: () => copy(/** @type {string} */ (j.letter_text)), text: "Copy letter" }),
    f.screenshot && h("button", { class: "ghost", onclick: () => view(/** @type {FileRef} */ (f.screenshot)), text: "Where it stopped" }),
    h("button", { class: "ghost", "aria-pressed": String(isDone), onclick: () => toggleDone(j.id), text: isDone ? "✓ Done" : "Mark done" }),
  ];
  const extra = [];
  if (j.questions && j.questions.length) {
    extra.push(h("details", { open: j.status === "needs_answers" }, [h("summary", { text: `${j.questions.length} question${j.questions.length > 1 ? "s" : ""} to answer` }),
      h("div", {}, [h("ul", { class: "questions" }, j.questions.map((q) => h("li", {}, [q + " ",
        h("button", { class: "ghost", "aria-label": "Copy question", onclick: () => copy(q), text: "Copy" })])))])]));
  }
  if (j.letter_text) {
    extra.push(h("details", {}, [h("summary", { text: "Cover letter text" }),
      h("div", {}, [h("div", { class: "letter", text: j.letter_text })])]));
  }
  return h("article", {
    class: `card${isDone ? " done" : ""}${i === S.current ? " current" : ""}`, "data-i": i, tabindex: -1,
    "aria-label": `${j.title} at ${j.company}`,
  }, [
    h("div", { class: "card-head" }, [
      h("div", { class: "who" }, [
        h("div", { class: "company", text: j.company }),
        h("h3", { text: j.title }),
        h("div", { class: "meta" }, [
          j.location && h("span", { text: `📍 ${j.location}` }),
          h("span", { text: `Match ${Math.round((j.score || 0) * 100)}%` }),
          j.posted ? h("span", { text: `Posted ${ago(j.posted * 1000)}` }) : null,
          h("span", { text: j.source }),
          j.ai ? h("span", { text: "AI-tailored" }) : null,
        ]),
      ]),
      h("span", { class: `badge ${tone}`, text: j.label }),
    ]),
    j.detail && j.status !== "submitted" ? h("p", { class: "detail", text: j.detail }) : null,
    h("div", { class: "actions" }, actions),
    ...extra,
  ]);
}

function renderWaiting() {
  const d = /** @type {Manifest} */ (S.data);
  $("waiting-wrap").hidden = !d.waiting.length;
  $("waiting-count").textContent = `(${d.waiting.length})`;
  $("waiting").replaceChildren(...d.waiting.map((w) => h("li", {}, [
    h("span", { class: `badge ${TONE[w.status] || ""}`, text: w.label }),
    h("span", { class: "t" }, [h("strong", { text: w.company }), ` · ${w.title}`]),
    h("span", { class: "muted", text: ago(w.ts * 1000) }),
    safe(w.url) && h("a", { class: "button ghost", href: safe(w.url), target: "_blank", rel: "noopener noreferrer", text: "Open ↗" }),
  ])));
}

function render() {
  if (!S.data) return;
  renderStats();
  renderChips();
  S.visible = visibleJobs();
  const done = doneSet();
  const list = $("list");
  if (!S.visible.length) {
    list.replaceChildren(h("p", { class: "empty", text: S.data.jobs.length ? "Nothing matches these filters." : "This run found no new postings." }));
  } else {
    list.replaceChildren(...S.visible.map((j, i) => card(j, i, done)));
  }
  renderWaiting();
}

/* ---------------------------------------------------------------- unlock / lock */

/** @param {CryptoKey} key */
async function unlockWith(key) {
  const raw = await openBlob(key, "manifest.bin");  // throws on a wrong key (GCM tag mismatch)
  S.key = key;
  S.data = /** @type {Manifest} */ (JSON.parse(new TextDecoder().decode(raw)));
  $("lock").hidden = true;
  $("app").hidden = false;
  /** @type {HTMLInputElement} */ ($("search")).value = S.query;
  /** @type {HTMLSelectElement} */ ($("sort")).value = S.sort;
  /** @type {HTMLInputElement} */ ($("hide-done")).checked = S.hideDone;
  render();
  bumpIdle();
}

function lock() {
  S.key = null; S.data = null;
  for (const url of S.urls.values()) URL.revokeObjectURL(url);
  S.urls.clear();
  $("list").replaceChildren();
  $("app").hidden = true;
  $("lock").hidden = false;
  /** @type {HTMLInputElement} */ ($("password")).value = "";
  /** @type {HTMLInputElement} */ ($("password")).focus();
}

function bumpIdle() {
  clearTimeout(S.idle);
  if (store.get("jobbot.remember") === "1") return;  // a remembered device does not auto-lock
  S.idle = window.setTimeout(() => { lock(); toast("Locked after inactivity"); }, IDLE_LOCK_MINUTES * 60e3);
}

async function onUnlock(/** @type {SubmitEvent} */ ev) {
  ev.preventDefault();
  const btn = /** @type {HTMLButtonElement} */ ($("unlock"));
  const err = $("lock-error");
  const pw = /** @type {HTMLInputElement} */ ($("password")).value;
  const remember = /** @type {HTMLInputElement} */ ($("remember")).checked;
  if (!S.meta || !pw) return;
  btn.disabled = true; btn.textContent = "Unlocking…"; err.hidden = true;
  try {
    const key = await deriveKey(pw, S.meta);
    await unlockWith(key);
    if (remember) { await rememberKey(S.meta.salt, key); store.set("jobbot.remember", "1"); }
  } catch {
    err.textContent = "Wrong password (or the site is being updated - try again in a minute).";
    err.hidden = false;
    /** @type {HTMLInputElement} */ ($("password")).select();
  } finally {
    btn.disabled = false; btn.textContent = "Unlock";
  }
}

/* ---------------------------------------------------------------- export, theme, keys */

function exportCsv() {
  const rows = [["Status", "Company", "Title", "Location", "Match", "Apply link", "Posting", "Questions"]];
  for (const j of S.visible) rows.push([j.label, j.company, j.title, j.location, String(Math.round(j.score * 100)),
    j.apply || "", j.url || "", (j.questions || []).join(" | ")]);
  const csv = rows.map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(",")).join("\r\n");
  const a = h("a", { href: URL.createObjectURL(new Blob(["﻿" + csv], { type: "text/csv" })),
    download: `jobbot-${new Date().toISOString().slice(0, 10)}.csv` });
  document.body.append(a); a.click(); a.remove();
}

function applyTheme() {
  const t = store.get("jobbot.theme");
  if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
}
function toggleTheme() {
  const dark = document.documentElement.dataset.theme
    ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  store.set("jobbot.theme", dark ? "light" : "dark");
  applyTheme();
}

/** @param {number} i */
function focusCard(i) {
  if (!S.visible.length) return;
  S.current = Math.max(0, Math.min(S.visible.length - 1, i));
  document.querySelectorAll(".card.current").forEach((c) => c.classList.remove("current"));
  const el = /** @type {HTMLElement|null} */ (document.querySelector(`.card[data-i="${S.current}"]`));
  if (el) { el.classList.add("current"); el.focus({ preventScroll: true }); el.scrollIntoView({ block: "nearest" }); }
}

/** @param {KeyboardEvent} e */
function onKey(e) {
  bumpIdle();
  if (!S.data || e.metaKey || e.ctrlKey || e.altKey) return;
  const typing = /** @type {HTMLElement} */ (e.target).closest("input, textarea, select");
  if (typing) { if (e.key === "Escape") /** @type {HTMLElement} */ (e.target).blur(); return; }
  if (document.querySelector("dialog[open]")) return;
  const j = S.visible[S.current];
  const keys = /** @type {Record<string, () => void>} */ ({
    "/": () => $("search").focus(),
    j: () => focusCard(S.current + 1),
    k: () => focusCard(S.current - 1),
    o: () => { const u = j && (safe(j.apply) || safe(j.url)); if (u) window.open(u, "_blank", "noopener"); },
    r: () => { if (j && j.files && j.files.resume) view(j.files.resume); },
    c: () => { if (j && j.letter_text) copy(j.letter_text); },
    x: () => { if (j) toggleDone(j.id); },
    t: toggleTheme,
    L: lock,
    "?": () => /** @type {HTMLDialogElement} */ ($("help-dialog")).showModal(),
  });
  const n = Number(e.key);
  if (n >= 1 && n <= FILTERS.length) { e.preventDefault(); S.filter = FILTERS[n - 1].id; S.current = -1; render(); return; }
  const fn = keys[e.key];
  if (fn) { e.preventDefault(); fn(); }
}

/* ---------------------------------------------------------------- start */

async function main() {
  applyTheme();
  $("lock-form").addEventListener("submit", onUnlock);
  $("pw-toggle").addEventListener("click", () => {
    const input = /** @type {HTMLInputElement} */ ($("password"));
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    $("pw-toggle").textContent = show ? "Hide" : "Show";
    $("pw-toggle").setAttribute("aria-pressed", String(show));
  });
  $("lock-btn").addEventListener("click", lock);
  $("theme").addEventListener("click", toggleTheme);
  $("help").addEventListener("click", () => /** @type {HTMLDialogElement} */ ($("help-dialog")).showModal());
  $("forget").addEventListener("click", async (e) => {
    e.preventDefault();
    if (!S.meta) return;
    await rememberKey(S.meta.salt, null);
    store.del("jobbot.remember");
    lock();
    toast("This device is forgotten");
  });
  $("search").addEventListener("input", (e) => { S.query = /** @type {HTMLInputElement} */ (e.target).value; S.current = -1; render(); });
  $("sort").addEventListener("change", (e) => { S.sort = /** @type {HTMLSelectElement} */ (e.target).value; store.set("jobbot.sort", S.sort); render(); });
  $("hide-done").addEventListener("change", (e) => {
    S.hideDone = /** @type {HTMLInputElement} */ (e.target).checked; store.set("jobbot.hideDone", S.hideDone ? "1" : "0"); render();
  });
  $("export").addEventListener("click", exportCsv);
  document.querySelectorAll("dialog [data-close]").forEach((b) =>
    b.addEventListener("click", () => /** @type {HTMLDialogElement} */ (b.closest("dialog")).close()));
  document.querySelectorAll("dialog").forEach((d) => d.addEventListener("click", (e) => { if (e.target === d) d.close(); }));
  document.addEventListener("keydown", onKey);
  ["pointerdown", "scroll"].forEach((t) => document.addEventListener(t, bumpIdle, { passive: true }));
  /** @type {HTMLInputElement} */ ($("remember")).checked = store.get("jobbot.remember") === "1";

  try {
    const res = await fetch("data/meta.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    S.meta = /** @type {Meta} */ (await res.json());
  } catch {
    $("lock").hidden = false;
    $("lock-error").textContent = "No data yet - the dashboard appears after the bot's next run.";
    $("lock-error").hidden = false;
    return;
  }
  const remembered = await recalledKey(S.meta.salt);
  if (remembered) {
    try { await unlockWith(remembered); return; } catch { await rememberKey(S.meta.salt, null); }
  }
  $("lock").hidden = false;
  /** @type {HTMLInputElement} */ ($("password")).focus();
}

main();
