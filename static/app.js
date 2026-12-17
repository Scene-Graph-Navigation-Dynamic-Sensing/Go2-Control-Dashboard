"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, text, props = {}) => Object.assign(document.createElement(tag), { textContent: text }, props);
let ws = null, state = null, cameraOn = false, built = false, enclosure = false, view = "go2";

function send(message) {
  if (ws && ws.readyState === WebSocket.OPEN) { ws.send(JSON.stringify(message)); return true; }
  notify("Dashboard server is not reachable. Use the remote control.");
  return false;
}

let noticeTimer;
function notify(text) {
  $("notice").textContent = text;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 5000);
}

function open() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (event) => {
    const m = JSON.parse(event.data);
    if (m.type === "setup") build(m);
    else if (m.type === "state") show(m);
    else if (m.type === "refused") { releaseAll(); notify(m.text); }
  };
  ws.onclose = () => {
    releaseAll();
    state = null;
    $("link").textContent = "Dashboard server is not running";
    setCamera(false);
    setTimeout(open, 1500);
  };
}

/* Buttons from commands.py */
function build(setup) {
  if (built) return;
  built = true;
  try { $("ip").value = localStorage.getItem("go2RobotIP") || setup.ip; }
  catch (_) { $("ip").value = setup.ip; }
  $("speed").max = setup.max_linear;
  $("turn").max = setup.max_turn;
  $("speed").value = Math.min(+$("speed").value, setup.max_linear);
  $("turn").value = Math.min(+$("turn").value, setup.max_turn);
  speeds();
  enclosure = setup.enclosure;
  $("enclosure").hidden = !enclosure;
  for (const group of setup.groups) {
    const actions = group.actions;
    const section = el("section", "");
    section.append(el("h2", group.title));
    const allBlocked = enclosure && group.actions.every((a) => a.harm);
    if (allBlocked) {
      section.append(el("p", "Not available while the enclosure is attached. Press a button to see why.", { className: "why" }));
    } else if (group.locked) {
      const lock = el("div", "", { className: "lock" });
      const button = el("button", "Unlock", { id: "unlock" });
      button.onclick = () => send({ type: "unlock", on: !(state && state.unlocked) });
      lock.append(el("p", "Needs 3 m of clear, flat floor on every side. Keep people away."), button);
      section.append(lock);
    }
    const keys = el("div", "", { className: "keys" });
    for (const action of actions) keys.append(actionKey(action, group.locked));
    section.append(keys);
    $("actions").append(section);
  }
  for (const color of setup.colors) {
    const button = el("button", color[0].toUpperCase() + color.slice(1));
    button.onclick = () => send({ type: "light", color });
    $("colors").append(button);
  }
  for (const topic of setup.topics) $("topic").append(el("option", topic));
}

/* Enclosure rules: red explains why it is blocked, amber runs on the second press. */
function guard(button, action, go) {
  if (enclosure && action.harm) {
    button.classList.add("harm");
    (button.querySelector("button") || button).setAttribute("aria-disabled", "true");
    return () => notify(`${action.label} is blocked. ${action.harm}`);
  }
  if (enclosure && action.caution && action.kind !== "hold") {
    button.classList.add("caution");
    let timer = null;
    const reset = () => { clearTimeout(timer); timer = null; button.classList.remove("asking"); };
    return () => {
      if (timer) { reset(); go(); return; }
      button.classList.add("asking");
      notify(`${action.caution} Press ${action.label} again to go ahead.`);
      timer = setTimeout(reset, 5000);
    };
  }
  return go;
}

function actionKey(action, locked) {
  const run = (on) => send({ type: "action", id: action.id, on });
  if (enclosure && action.harm) locked = false;  // blocked outright, so the lock does not matter
  if (action.kind === "switch") {
    const pair = el("span", action.label, { className: "pair" });
    const start = el("button", "Start"), end = el("button", "End");
    start.setAttribute("aria-label", `Start ${action.label}`);
    end.setAttribute("aria-label", `End ${action.label}`);
    end.onclick = () => run(false);
    if (locked) start.dataset.locked = "";
    pair.append(start, end);
    start.onclick = guard(pair, action, () => run(true));
    return pair;
  }
  const button = el("button", action.label);
  if (locked) button.dataset.locked = "";
  if (action.kind === "hold") {
    button.textContent = `${action.label} (hold 1 s)`;
    button.className = enclosure && action.caution ? "hold caution" : "hold";
    button.title = "Motors switch off and the robot drops. Lie down first.";
    let timer;
    const cancel = () => { clearTimeout(timer); timer = null; button.classList.remove("held"); };
    const begin = () => {
      if (timer) return;
      button.classList.add("held");
      timer = setTimeout(() => { cancel(); run(true); }, 1000);
    };
    button.onpointerdown = begin;
    button.onpointerup = button.onpointerleave = button.onpointercancel = button.onblur = cancel;
    button.onkeydown = (e) => { if (e.key === "Enter") begin(); };
    button.onkeyup = cancel;
  } else {
    button.onclick = guard(button, action, () => run(true));
  }
  return button;
}

/* Driving: buttons and keys both fill `held`, sent ten times a second. */
const MOVES = {
  forward: [1, 0, 0], back: [-1, 0, 0], left: [0, 1, 0], right: [0, -1, 0],
  turnleft: [0, 0, 1], turnright: [0, 0, -1],
};
const KEYS = { KeyW: "forward", KeyS: "back", KeyA: "left", KeyD: "right", KeyQ: "turnleft", KeyE: "turnright",
  ArrowUp: "forward", ArrowDown: "back", ArrowLeft: "turnleft", ArrowRight: "turnright" };
const held = new Map();  // input source -> move
let driving = false;

function drive() {
  const sum = [0, 0, 0];
  for (const move of new Set(held.values())) MOVES[move].forEach((v, i) => { sum[i] += v; });
  const moving = sum.some(Boolean);
  if (moving || driving) {
    send({ type: "drive", x: sum[0], y: sum[1], yaw: sum[2], speed: +$("speed").value, turn: +$("turn").value });
  }
  driving = moving;
}
function hold(source, move) {
  if (held.has(source)) return;
  held.set(source, move);
  paintPad(); drive();
}
function release(source) { if (held.delete(source)) { paintPad(); drive(); } }
function releaseAll() {
  held.clear(); paintPad();
  if (driving && ws && ws.readyState === WebSocket.OPEN) drive();
  driving = false;
}
function paintPad() {
  const moves = new Set(held.values());
  document.querySelectorAll("[data-move]").forEach((b) => b.classList.toggle("held", moves.has(b.dataset.move)));
}
setInterval(() => { if (held.size) drive(); }, 100);

document.querySelectorAll("[data-move]").forEach((button) => {
  button.onpointerdown = (e) => {
    if (e.button) return;
    button.setPointerCapture(e.pointerId);
    hold(`pointer${e.pointerId}`, button.dataset.move);
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = (e) => release(`pointer${e.pointerId}`);
  button.oncontextmenu = (e) => e.preventDefault();
  button.onkeydown = (e) => { if (e.key === "Enter") hold("enter", button.dataset.move); };
  button.onkeyup = (e) => { if (e.key === "Enter") release("enter"); };
  button.onblur = () => release("enter");
});

const typing = (t) => t.matches("input:not([type=range], [type=checkbox]), select");
addEventListener("keydown", (e) => {
  if (typing(e.target)) return;
  if (e.code === "Space") { e.preventDefault(); if (!e.repeat) stop(); return; }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.type === "range" && e.code.startsWith("Arrow")) return;
  if (KEYS[e.code]) { e.preventDefault(); hold(e.code, KEYS[e.code]); }
});
addEventListener("keyup", (e) => {
  if (e.code === "Space" && !typing(e.target)) e.preventDefault();
  release(e.code);
});
addEventListener("blur", releaseAll);
document.addEventListener("visibilitychange", () => { if (document.hidden) releaseAll(); });

function stop() { held.clear(); paintPad(); driving = false; send({ type: "stop" }); }
$("stop").onclick = () => (state && state.stopped ? send({ type: "resume" }) : stop());

/* Other controls */
$("connect").onsubmit = (e) => {
  e.preventDefault();
  try { localStorage.setItem("go2RobotIP", $("ip").value.trim()); } catch (_) {}
  send({ type: "connect", ip: $("ip").value, slam: $("slam").checked, nav: $("nav").checked,
         zed: $("zed").checked, record: $("record").value.trim() });
};
setInterval(() => {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "heartbeat" }));
}, 500);
$("disconnect").onclick = () => send({ type: "disconnect" });
$("savemap").onclick = () => send({ type: "save_map" });
function pickView(v) {
  view = v;
  document.querySelectorAll("[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === v)));
  if (cameraOn) { cameraOn = false; setCamera(true); }  // reopen the stream on the new source
}
document.querySelectorAll("[data-view]").forEach((b) => { b.onclick = () => pickView(b.dataset.view); });
$("avoid").onclick = () => send({ type: "avoid", on: !(state && state.avoid) });
const speeds = () => {
  $("speedout").textContent = `${(+$("speed").value).toFixed(2)} m/s`;
  $("turnout").textContent = `${(+$("turn").value).toFixed(1)} rad/s`;
};
$("speed").oninput = $("turn").oninput = speeds;
speeds();

let tiltTimer = null;
const tilt = () => send({ type: "tilt", roll: +$("roll").value, pitch: +$("pitch").value, yaw: +$("yaw").value });
document.querySelectorAll(".tilt").forEach((input) => {
  input.oninput = () => { tiltTimer ??= setTimeout(() => { tiltTimer = null; tilt(); }, 120); };
});
$("level").onclick = () => { document.querySelectorAll(".tilt").forEach((i) => { i.value = 0; }); tilt(); };
document.querySelectorAll("[data-pace]").forEach((b) => {
  b.onclick = () => send({ type: "speed_level", value: +b.dataset.pace });
});
$("brightness").onchange = (e) => send({ type: "brightness", value: +e.target.value });
$("volume").onchange = (e) => send({ type: "volume", value: +e.target.value });
$("custom").onsubmit = (e) => {
  e.preventDefault();
  send({ type: "custom", topic: $("topic").value, api: +$("api").value, parameter: $("parameter").value });
};

/* Showing robot state */
function setCamera(on) {
  if (on === cameraOn) return;
  cameraOn = on;
  if (on) $("camera").src = `/camera?src=${view}&t=${Date.now()}`; else $("camera").removeAttribute("src");
  $("camera").hidden = !on;
  $("nocamera").hidden = on;
}

function show(s) {
  state = s;
  $("link").textContent = s.demo ? "Demo robot" : s.busy ? "Connecting / disconnecting"
    : s.live ? `Connected${s.recording ? " · recording " + s.recording : ""}${s.control.reason ? " · " + s.control.reason : ""}`
    : s.driver || s.owned ? "Waiting for robot · telemetry missing or stale" : "Not connected";
  $("connect").hidden = s.demo || s.driver || s.owned;
  $("disconnect").hidden = !s.owned;
  $("disconnect").disabled = s.busy;
  $("savemap").hidden = !s.owned || !s.mapping;
  $("savemap").disabled = s.busy;
  $("stop").classList.toggle("resume", s.stopped);
  $("stop").replaceChildren(...(s.stopped ? ["Resume"] : ["Stop ", el("kbd", "Space")]));
  $("avoid").setAttribute("aria-checked", s.avoid);
  $("avoid").textContent = s.avoid ? "On" : "Off";
  document.querySelectorAll("[data-locked]").forEach((b) => { b.disabled = !s.unlocked; });
  const unlock = $("unlock");
  if (unlock) unlock.textContent = s.unlocked ? `Lock (${s.unlocked} s)` : "Unlock";
  $("views").hidden = !s.zed_live;
  if (view === "zed" && !s.zed_live) pickView("go2");
  setCamera(s.demo ? s.live : view === "zed" ? s.zed_live : s.camera_live);
  $("nocamera").textContent = s.live ? "Camera data missing or stale." : "Camera appears here when the robot connects.";

  const r = s.live ? s.robot : {};
  const fmt = (v, unit) => (v === undefined ? "–" : `${v}${unit}`);
  $("readings").replaceChildren(...[
    ["Speed", fmt(r.speed, " m/s")], ["Height", fmt(r.height, " m")],
    ["Heading", fmt(r.yaw, "°")], ["Roll", fmt(r.roll, "°")], ["Pitch", fmt(r.pitch, "°")],
    ["Position", r.x === undefined ? "–" : `${r.x}, ${r.y} m`], ["Board", fmt(r.temp, " °C")],
  ].map(([name, value]) => { const d = el("div", ""); d.append(el("dt", name), el("dd", value)); return d; }));

  for (const e of s.events) {
    const item = el("li", "", { className: e.kind });
    item.append(el("time", e.time), el("span", e.text));
    $("log").prepend(item);
    while ($("log").children.length > 80) $("log").lastChild.remove();
  }
  drawPlan(s.scan, r.feet);
}

/* Robot from above: nose points up, foot discs grow with load. */
function drawPlan(scan, feet) {
  const canvas = $("plan"), dpr = devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  }
  const g = canvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const cx = w / 2, cy = h / 2, scale = Math.min(w, h) / 2 / 3.3;
  const at = (x, y) => [cx - y * scale, cy - x * scale];
  g.font = "13px sans-serif";
  for (const metres of [1, 2, 3]) {
    g.strokeStyle = "#a9b6bc"; g.beginPath(); g.arc(cx, cy, metres * scale, 0, 7); g.stroke();
    g.fillStyle = "#4b5d66"; g.fillText(`${metres} m`, cx + 4, cy + metres * scale - 4);
  }
  g.fillStyle = "#0b6477";
  for (const [x, y] of scan) { const [px, py] = at(x, y); g.fillRect(px - 2, py - 2, 4, 4); }
  g.fillStyle = "#1c2b33";
  const [left, top] = at(0.33, 0.1);
  g.beginPath(); g.roundRect(left, top, 0.2 * scale, 0.66 * scale, 5); g.fill();
  const [nx, ny] = at(0.48, 0);
  g.beginPath(); g.moveTo(nx, ny); g.lineTo(nx - 6, ny + 9); g.lineTo(nx + 6, ny + 9); g.fill();
  // Unitree foot order: front right, front left, rear right, rear left.
  [[0.2, -0.2], [0.2, 0.2], [-0.2, -0.2], [-0.2, 0.2]].forEach(([x, y], i) => {
    const force = Math.max(0, Math.min(150, feet ? feet[i] : 0));
    const [px, py] = at(x, y);
    g.beginPath(); g.arc(px, py, 3 + force / 18, 0, 7); g.fill();
  });
}

open();
