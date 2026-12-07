"use strict";

const $ = (id) => document.getElementById(id);
let api = null;
let state = null;          // from api.get_state()
let targets = [];          // chosen speaker names; for a relay, empty means the relay default
let targetModels = {};     // model code of each chosen speaker, so its picture survives a restart
let foundModels = {};      // the same, for every speaker in the latest list
let mode = "auto";         // "direct": this PC sends AirPlay itself, "relay": a relay does, "auto": either
let pairing = null;        // the speaker row being paired
let theme = "system";
let running = false;
let starting = false;      // waiting for api.start, which may first look for the relay
let delayTimer = null;
let saveTimer = null;
let speakersRev = 0;       // goes up when speakers are ticked in the tray menu
let phoneShown = false;    // the phone panel's lines and tokens, hidden until Show
let phoneAsked = 0;

function values() {
  const picked = $("device").value;
  return {
    mode: mode,
    addresses: $("addresses").value.trim(),
    cf_id: $("cf-id").value.trim(),
    cf_secret: $("cf-secret").value.trim(),
    targets: targets,
    target_models: targetModels,
    device: picked === "" ? "" : picked,
    theme: theme,
    delay: Number($("delay").value),
    keep_in_tray: $("keep-in-tray").checked,
    start_in_tray: $("start-in-tray").checked,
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
  document.querySelectorAll("#theme button").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.theme === choice)));
  tellTitleBar();
}

function isDark() {
  return theme === "dark" || (theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
}

function tellTitleBar() {
  if (api && api.title_bar_dark) api.title_bar_dark(isDark());
}

// Where the sound goes out from

const MODE_TEXT = {
  auto: {
    help: "Uses your relay when it answers, so your devices can take turns on the speakers. Otherwise this PC sends the sound itself. It looks when you press Start casting or Choose speakers.",
    speakers: "With none chosen, a relay plays on the speakers it was started with. This PC needs at least one chosen.",
    none: "None chosen",
  },
  direct: {
    help: "This PC sends the sound to the speakers itself. The PC and the speakers must be on the same network.",
    speakers: "Press Choose to pick from the speakers on this network.",
    none: "None chosen",
    empty: "No AirPlay speakers found on this network yet. Try again in a few seconds.",
  },
  relay: {
    help: "A relay (SoundRipple running on another computer) sends the sound to the speakers. Use it when this PC cannot reach them itself, or so that your devices take turns on the speakers.",
    speakers: "Relay default means the speakers the relay was started with. Press Choose to pick others from the ones the relay can see.",
    none: "Relay default",
    empty: "The relay sees no AirPlay speakers",
  },
};

function applyMode(choice) {
  mode = choice;
  document.querySelectorAll("#mode button").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.mode === choice)));
  $("relay-fields").hidden = choice === "direct";
  $("mode-help").textContent = MODE_TEXT[choice].help;
  $("speakers-help").textContent = MODE_TEXT[choice].speakers;
  speakersNote("", false);
  showTargets();
  showPhone();
}

async function switchMode(choice) {
  if (choice === mode) return;
  applyMode(choice);
  clearTimeout(saveTimer);
  await api.save_settings(values());
  api.prepare();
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
    b.textContent = MODE_TEXT[mode].none;
    box.appendChild(b);
    return;
  }
  targets.forEach((name) => {
    const kind = deviceKind({ model: targetModels[name] });
    const chosen = el("span", "chosen");
    chosen.title = kind.label;
    const icon = el("img", "");
    icon.src = "devices/" + kind.icon + ".svg";
    icon.alt = "";
    icon.width = 34;
    icon.height = 34;
    chosen.append(icon, el("span", "", name));
    box.appendChild(chosen);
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
  const asked = mode;
  let res;
  try {
    clearTimeout(saveTimer);  // a late save would wipe the path line this look is about to set
    await api.save_settings(values());
    res = await api.fetch_speakers($("addresses").value, $("cf-id").value, $("cf-secret").value, asked);
  } finally {
    button.disabled = false;
  }
  if (asked !== mode) return;
  if (!res.devices) return speakersNote(res.error, true);
  if (!res.devices.length) return speakersNote(MODE_TEXT[res.via].empty, true);
  speakersNote("", false);
  openDialog(res.devices, res.via);
}

// What a receiver is, from the model code in the speaker list: [pattern, icon, name].
const DEVICE_KINDS = [
  [/^AudioAccessory(Single)?5,/, "homepod-mini", "HomePod mini"],
  [/^AudioAccessory6,/, "homepod", "HomePod (2nd generation)"],
  [/^AudioAccessory/, "homepod", "HomePod"],
  [/^AppleTV/, "appletv", "Apple TV"],
  [/^(i?Mac|MacBook)/, "computer", "Mac"],
  [/^AirPort/, "speaker", "AirPort Express"],
];

function deviceKind(device) {
  const hit = DEVICE_KINDS.find(([pattern]) => pattern.test(device.model || ""));
  return {
    icon: hit ? hit[1] : "speaker",
    // an older relay sends no model_name, and the raw code means nothing to a person
    label: device.model_name || (hit ? hit[2] : "AirPlay speaker"),
  };
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text) node.textContent = text;
  return node;
}

function showPicked() {
  const n = document.querySelectorAll("#speaker-list input:checked").length;
  $("speaker-count").textContent =
    (n === 0 ? "Pick one or more." : n === 1 ? "1 picked." : n + " picked.") + " Audio plays on all of them.";
}

function speakerTile(row, via) {
  const tile = el("div", "speaker-row" + (row.missing ? " missing" : ""));
  const label = el("label", "speaker");

  const stage = el("span", "stage");
  const icon = el("img", "");
  icon.src = "devices/" + row.kind.icon + ".svg";
  icon.alt = "";
  icon.width = 56;
  icon.height = 56;
  stage.append(icon);

  const info = el("span", "info");
  info.append(el("span", "name", row.name));
  if (row.kind.label) info.append(el("span", "kind", row.kind.label));
  if (row.address) info.append(el("span", "address", row.address));
  const status = el("span", "chip");
  if (row.missing) status.textContent = "Not found right now";
  else if (row.needsPairing) {
    status.textContent = via === "direct" ? "Needs pairing" : "Needs pairing on the relay";
    status.classList.add("warn");
  }
  status.hidden = !status.textContent;
  info.append(status);

  const box = el("input", "");
  box.type = "checkbox";
  box.value = row.name;
  box.checked = targets.includes(row.name) && !row.needsPairing;
  box.disabled = !!row.needsPairing;  // it cannot play until paired

  label.append(stage, info, box);
  tile.append(label);
  if (row.needsPairing && via === "direct") {
    const pair = el("button", "btn", "Pair");
    pair.type = "button";
    pair.addEventListener("click", () => beginPairing({ name: row.name, button: pair, status, box }));
    tile.append(pair);
  }
  return tile;
}

// via is who listed the speakers: "direct" this PC, "relay" a relay
function openDialog(devices, via) {
  $("speaker-default").hidden = via !== "relay";
  const known = devices.map((d) => d.name);
  foundModels = Object.fromEntries(devices.map((d) => [d.name, d.model || ""]));
  // speakers chosen before their model was saved get their picture as soon as they are listed
  const learned = targets.filter((t) => foundModels[t] && targetModels[t] !== foundModels[t]);
  if (learned.length) {
    learned.forEach((t) => (targetModels[t] = foundModels[t]));
    showTargets();
    saveSoon();
  }
  const rows = devices.map((d) => ({
    name: d.name,
    address: d.address,
    kind: deviceKind(d),
    needsPairing: d.pairing === "needed",
  }));
  targets.filter((t) => !known.includes(t)).forEach((t) =>
    rows.push({ name: t, kind: targetModels[t] ? deviceKind({ model: targetModels[t] }) : { icon: "speaker", label: "" }, missing: true }));
  $("speaker-list").replaceChildren(...rows.map((row) => speakerTile(row, via)));
  endPairing();
  pairNote("", false);
  showPicked();
  $("speaker-dialog").showModal();
  const first = document.querySelector("#speaker-list input");
  if (first) first.focus();  // or a list long enough to scroll takes the focus and draws a box round itself
}

// Pairing (this PC sending): the receiver shows a code, the user types it here

function pairNote(text, isError) {
  const note = $("pair-note");
  note.textContent = text;
  note.hidden = !text;
  note.className = "help" + (isError ? " error" : "");
}

function pairButtons(disabled) {
  document.querySelectorAll("#speaker-list .speaker-row button").forEach((b) => (b.disabled = disabled));
}

function endPairing() {
  pairing = null;
  $("pair-box").hidden = true;
  $("pair-code").value = "";
  $("pair-confirm").disabled = false;
  pairButtons(false);
}

async function beginPairing(row) {
  pairButtons(true);
  pairNote("Asking " + row.name + " to show a code...", false);
  const error = await api.begin_pairing(row.name);
  if (!$("speaker-dialog").open) return api.cancel_pairing();
  if (error) {
    pairButtons(false);
    return pairNote(error, true);
  }
  pairing = row;
  pairNote("", false);
  $("pair-text").textContent = "Enter the code shown by " + row.name;
  $("pair-box").hidden = false;
  $("pair-code").focus();
}

async function confirmPairing() {
  const row = pairing;
  const code = $("pair-code").value.trim();
  if (!row || !code || $("pair-confirm").disabled) return;
  $("pair-confirm").disabled = true;
  const error = await api.finish_pairing(code);
  endPairing();
  if (error) return pairNote(error, true);
  row.button.remove();
  row.status.textContent = "Paired";
  row.status.className = "chip ok";
  row.box.disabled = false;
  row.box.checked = true;
  showPicked();
  pairNote("Paired with " + row.name, false);
}

function cancelPairing() {
  if (!pairing) return;
  api.cancel_pairing();
  endPairing();
}

function closeDialog(result) {
  $("speaker-dialog").close();
  if (result === null) return;
  targets = result;
  targetModels = Object.fromEntries(result.map((name) => [name, foundModels[name] || targetModels[name] || ""]));
  showTargets();
  saveSoon();
}

// Set up your phone: only a relay on another computer can serve a phone

function phoneNote(count) {
  const thisPc = "This PC mode listens only on this PC itself (127.0.0.1), with a new token each run, so your phone cannot use it.";
  if (!count) {
    const need = " For the phone you need a relay on another computer.";
    if (mode === "direct") return thisPc + need + " To see its address here, switch Send through to Auto or Relay and enter it under Relay addresses.";
    return "No relay address is saved. When this PC sends the sound itself, your phone cannot use it." + need
      + " Enter its address under Relay addresses to see it here.";
  }
  const how = " In the phone app, put each line under Relay addresses, one per line.";
  if (mode === "direct") return thisPc + " What is below is for the relay saved in this app, which is a separate one." + how;
  if (mode === "auto") return "This is for your saved relay. When this app says it is using This PC, your phone cannot use that." + how;
  return "This is the relay saved in this app." + how;
}

async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "Copied";
  } catch (e) {
    button.textContent = "Select and press Ctrl+C";
  }
}

function secretRow(text, label) {
  const row = el("div", "row");
  const copy = el("button", "btn", label);
  copy.type = "button";
  copy.addEventListener("click", () => copyText(text, copy));
  row.append(el("code", "secret", text), copy);
  return row;
}

function phoneRelay(relay) {
  const box = el("div", "phone-relay");
  box.append(el("div", "name", relay.name));
  if (relay.only_here) box.append(el("p", "help error", "This address means this PC itself, so a phone cannot use it."));
  if (phoneShown) {
    box.append(secretRow(relay.line, "Copy line"));
    if (relay.token) box.append(el("p", "help", "The token on its own:"), secretRow(relay.token, "Copy token"));
    else box.append(el("p", "help error", "This address has no token in it."));
  }
  return box;
}

async function showPhone() {
  const asked = ++phoneAsked;
  const relays = await api.phone_setup($("addresses").value);
  if (asked !== phoneAsked) return;  // the box changed while we asked
  $("phone-note").textContent = phoneNote(relays.length);
  $("phone-relays").replaceChildren(...relays.map(phoneRelay));
  $("phone-access").hidden = !relays.length || !$("cf-id").value.trim();
  $("phone-warning").hidden = !relays.length || !phoneShown;
  const button = $("phone-show");
  button.hidden = !relays.length;
  button.textContent = phoneShown ? "Hide" : "Show address and token";
  button.setAttribute("aria-expanded", String(phoneShown));
}

// Tray

// The tray menu ticks speakers too. Take its choice, or the next save would undo it.
async function takeTraySpeakers() {
  const saved = (await api.get_state()).settings;
  targets = saved.targets;
  targetModels = saved.target_models;
  showTargets();
}

function showTrayOptions() {
  $("start-in-tray").disabled = !$("keep-in-tray").checked;
}

function trayOptionChanged() {
  showTrayOptions();
  api.save_settings(values());  // at once: closing the window may be the next thing
}

// Delay: the label follows the slider, the value is sent once it is let go

function showDelay(ms) {
  $("delay-value").textContent = ms + " ms";
}

function delayLetGo() {
  clearTimeout(delayTimer);  // arrow keys report every step, so wait for the last one
  delayTimer = setTimeout(() => api.set_delay(Number($("delay").value)), 500);
}

// Status

function lock(on) {
  ["form"].forEach((id) => $(id).classList.toggle("locked", on));
}

async function poll() {
  try {
    const s = await api.get_status();
    if (s.speakers_rev !== speakersRev) {
      speakersRev = s.speakers_rev;
      await takeTraySpeakers();
    }
    running = s.running;
    $("status-text").textContent = s.text;
    $("dot").className = "dot " + s.state;
    $("status").classList.toggle("error", s.state === "error");
    $("status").classList.toggle("notice", s.state === "notice");
    $("meter").style.width = s.level + "%";
    const go = $("go");
    go.textContent = s.stopping ? "Stopping..." : s.running ? "Stop" : "Start casting";
    go.disabled = starting || s.stopping;
    go.classList.toggle("primary", !s.running);
    go.classList.toggle("danger", s.running);
    lock(starting || s.running);
    $("path").textContent = s.path;
    $("path").hidden = !s.path;
  } catch (e) {
    // the window is closing
  }
}

async function onGo() {
  if (running) {
    await api.stop();
  } else if (!starting) {
    starting = true;
    $("go").disabled = true;
    try {
      await api.start(values());
    } finally {
      starting = false;
    }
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
  targetModels = s.target_models;
  $("delay").value = s.delay;
  showDelay(s.delay);
  $("keep-in-tray").checked = s.keep_in_tray;
  $("start-in-tray").checked = s.start_in_tray;
  showTrayOptions();
  applyMode(s.mode);
  applyTheme(s.theme);
  api.prepare();
  fillDevices([], s.device);
  $("go").disabled = false;
  poll();
  setInterval(poll, 250);
  loadDevices();
  findNearby();
  window.addEventListener("focus", () => { if (!running) loadDevices(); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", tellTitleBar);
  $("tour-button").addEventListener("click", startTour);
  if (!s.tour_seen) startTour();
}

// A relay on the home network or the VPN, offered on launch. The token is only ever used
// for a relay that proved it holds it; a relay found without one asks for its setup link.
async function findNearby() {
  let found = null;
  try {
    found = await api.find_nearby();
  } catch (e) {
    return;
  }
  if (!found) return;
  if (found.state === "joined") {
    $("addresses").value = found.addresses;
    $("nearby-text").textContent = "Connected to " + found.name + " (" + found.host + "). Nothing to type.";
    $("nearby-connect").hidden = true;
    $("nearby").hidden = false;
    saveSoon();
    showPhone();
    return;
  }
  const ready = found.state === "ready";
  $("nearby-text").textContent = ready
    ? "Relay found: " + found.name + " (" + found.host + ")"
    : "Relay found: " + found.name + " (" + found.host + "). Paste its setup link under Relay addresses to connect.";
  $("nearby-connect").hidden = !ready;
  $("nearby").hidden = false;
}

async function connectNearby() {
  const text = await api.use_nearby();
  if (!text) return;
  $("addresses").value = text;
  $("nearby").hidden = true;
  saveSoon();
  showPhone();
  onGo();
}

async function importSetupLink() {
  const box = $("addresses");
  if (!box.value.includes("soundripple://")) return;
  box.value = await api.import_setup(box.value);
  saveSoon();
  showPhone();
}

function toggleAdvanced(open) {
  const box = $("advanced");
  const on = open === undefined ? !box.classList.contains("open") : open;
  box.classList.toggle("open", on);
  $("advanced-toggle").setAttribute("aria-expanded", String(on));
}

document.querySelectorAll("#theme button").forEach((b) =>
  b.addEventListener("click", () => { applyTheme(b.dataset.theme); saveSoon(); }));
document.querySelectorAll("#mode button").forEach((b) =>
  b.addEventListener("click", () => switchMode(b.dataset.mode)));
$("pair-confirm").addEventListener("click", confirmPairing);
$("pair-cancel").addEventListener("click", cancelPairing);
$("pair-code").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();  // not the dialog's Save
  confirmPairing();
});
$("speaker-dialog").addEventListener("close", cancelPairing);
$("speaker-list").addEventListener("change", showPicked);
["addresses", "cf-id", "cf-secret"].forEach((id) => $(id).addEventListener("input", saveSoon));
$("device").addEventListener("change", saveSoon);
$("nearby-connect").addEventListener("click", connectNearby);
$("addresses").addEventListener("input", importSetupLink);
["addresses", "cf-id"].forEach((id) => $(id).addEventListener("input", showPhone));
$("phone-show").addEventListener("click", () => { phoneShown = !phoneShown; showPhone(); });
["keep-in-tray", "start-in-tray"].forEach((id) => $(id).addEventListener("change", trayOptionChanged));
$("delay").addEventListener("input", () => showDelay($("delay").value));
$("delay").addEventListener("change", delayLetGo);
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
