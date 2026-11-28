"use strict";

const $ = (id) => document.getElementById(id);
let api = null;
let state = null;          // from api.get_state()
let targets = [];          // chosen speaker names, empty means the relay default
let theme = "system";
let running = false;
let saveTimer = null;

function values() {
  const picked = $("device").value;
  return {
    addresses: $("addresses").value.trim(),
    cf_id: $("cf-id").value.trim(),
    cf_secret: $("cf-secret").value.trim(),
    targets: targets,
    device: picked === "" ? "" : picked,
    theme: theme,
  };
}

function saveSoon() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => api.save_settings(values()), 400);
}

// Theme

function applyTheme(choice) {
  theme = choice;
  const root = document.documentElement;
  if (choice === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", choice);
  document.querySelectorAll(".segment button").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.theme === choice)));
  tellTitleBar();
}

function isDark() {
  return theme === "dark" || (theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
}

function tellTitleBar() {
  if (api && api.title_bar_dark) api.title_bar_dark(isDark());
}

// Audio devices

function fillDevices(names, selected) {
  const list = names.slice();
  if (selected && !list.includes(selected)) list.push(selected);  // keep a saved device that is unplugged
  const select = $("device");
  select.replaceChildren();
  select.add(new Option(state.default_label, ""));
  list.forEach((n) => select.add(new Option(n, n)));
  select.value = selected && list.includes(selected) ? selected : "";
}

async function loadDevices() {
  const res = await api.get_devices();
  fillDevices(res.names, $("device").value || state.settings.device);
  const note = $("device-error");
  note.textContent = res.error;
  note.hidden = !res.error;
}

// Speakers

function showTargets() {
  const box = $("speakers-value");
  box.replaceChildren();
  if (!targets.length) {
    const b = document.createElement("span");
    b.className = "badge";
    b.textContent = "Relay default";
    box.appendChild(b);
    return;
  }
  targets.forEach((name) => {
    const b = document.createElement("span");
    b.className = "badge info";
    b.textContent = name;
    box.appendChild(b);
  });
}

function speakersNote(text, isError) {
  const note = $("speakers-note");
  note.textContent = text;
  note.hidden = !text;
  note.className = "help" + (isError ? " error" : "");
}

async function chooseSpeakers() {
  const button = $("choose");
  button.disabled = true;
  speakersNote("Looking for speakers...", false);
  let res;
  try {
    res = await api.fetch_speakers($("addresses").value, $("cf-id").value, $("cf-secret").value);
  } finally {
    button.disabled = false;
  }
  if (!res.devices) return speakersNote(res.error, true);
  if (!res.devices.length) return speakersNote("The relay sees no AirPlay speakers", true);
  speakersNote("", false);
  openDialog(res.devices);
}

function openDialog(devices) {
  const list = $("speaker-list");
  list.replaceChildren();
  const known = devices.map((d) => d.name);
  const rows = devices.map((d) => ({ name: d.name, meta: [d.address, d.model].filter(Boolean).join(", ") }));
  targets.filter((t) => !known.includes(t)).forEach((t) => rows.push({ name: t, meta: "not found right now" }));
  rows.forEach((row) => {
    const label = document.createElement("label");
    label.className = "speaker";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = row.name;
    box.checked = targets.includes(row.name);
    const text = document.createElement("span");
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = row.name;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = row.meta;
    text.append(name, meta);
    label.append(box, text);
    list.appendChild(label);
  });
  $("speaker-dialog").showModal();
}

function closeDialog(result) {
  $("speaker-dialog").close();
  if (result === null) return;
  targets = result;
  showTargets();
  saveSoon();
}

// Status

function lock(on) {
  ["form"].forEach((id) => $(id).classList.toggle("locked", on));
}

async function poll() {
  try {
    const s = await api.get_status();
    running = s.running;
    $("status-text").textContent = s.text;
    $("dot").className = "dot " + s.state;
    $("status").classList.toggle("error", s.state === "error");
    $("status").classList.toggle("notice", s.state === "notice");
    $("meter").style.width = s.level + "%";
    const go = $("go");
    go.textContent = s.stopping ? "Stopping..." : s.running ? "Stop" : "Start casting";
    go.disabled = s.stopping;
    go.classList.toggle("primary", !s.running);
    go.classList.toggle("danger", s.running);
    lock(s.running);
  } catch (e) {
    // the window is closing
  }
}

async function onGo() {
  if (running) {
    await api.stop();
  } else {
    await api.start(values());
  }
  poll();
}

// Start

async function init() {
  api = window.pywebview.api;
  state = await api.get_state();
  const s = state.settings;
  $("version").textContent = "v" + state.version;
  $("addresses").value = s.addresses;
  $("cf-id").value = s.cf_id;
  $("cf-secret").value = s.cf_secret;
  targets = s.targets;
  showTargets();
  applyTheme(s.theme);
  fillDevices([], s.device);
  $("go").disabled = false;
  poll();
  setInterval(poll, 250);
  loadDevices();
  window.addEventListener("focus", () => { if (!running) loadDevices(); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", tellTitleBar);
}

function toggleAdvanced(open) {
  const box = $("advanced");
  const on = open === undefined ? !box.classList.contains("open") : open;
  box.classList.toggle("open", on);
  $("advanced-toggle").setAttribute("aria-expanded", String(on));
}

document.querySelectorAll(".segment button").forEach((b) =>
  b.addEventListener("click", () => { applyTheme(b.dataset.theme); saveSoon(); }));
["addresses", "cf-id", "cf-secret"].forEach((id) => $(id).addEventListener("input", saveSoon));
$("device").addEventListener("change", saveSoon);
$("advanced-toggle").addEventListener("click", () => toggleAdvanced());
$("choose").addEventListener("click", chooseSpeakers);
$("go").addEventListener("click", onGo);
$("speaker-form").addEventListener("submit", (e) => {
  e.preventDefault();
  closeDialog([...document.querySelectorAll("#speaker-list input:checked")].map((b) => b.value));
});
$("speaker-default").addEventListener("click", () => closeDialog([]));
$("speaker-cancel").addEventListener("click", () => closeDialog(null));
window.addEventListener("pywebviewready", init);
