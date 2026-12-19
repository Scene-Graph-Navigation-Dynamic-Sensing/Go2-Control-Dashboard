"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, text, props = {}) => Object.assign(document.createElement(tag), { textContent: text }, props);
let ws = null, state = null, cameraOn = false, built = false, enclosure = false, view = "go2";
let managed = false, tab = "near", lastRecording = null;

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
    else if (m.type === "files") showFiles(m);
    else if (m.type === "refused") { releaseAll(); notify(m.text); }
  };
  ws.onclose = () => {
    releaseAll();
    state = null;
    $("link").textContent = "Dashboard server is not running";
    $("link").dataset.state = "down";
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
  managed = setup.managed;
  for (const id of ["healthpanel", "filespanel", "mountpanel"]) $(id).hidden = !managed;
  if (managed) send({ type: "files" });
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
  send({ type: "connect", ip: $("ip").value, mode: $("mode").value, map: $("mapname").value,
         nav: $("nav").checked, zed: $("zed").checked, record: $("record").value.trim() });
};
setInterval(() => {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "heartbeat" }));
}, 500);
$("disconnect").onclick = () => send({ type: "disconnect" });
$("savemap").onclick = () => send({ type: "save_map" });
$("explore").onclick = () => {
  const e = state && state.exploration;
  const running = e && (e.state === "exploring" || e.state === "returning");
  send({ type: "explore", action: running ? "stop" : "start" });
};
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
  $("link").dataset.state = s.demo ? "demo" : s.busy ? "wait" : s.live ? "live" : s.driver || s.owned ? "wait" : "off";
  $("connect").hidden = s.demo || s.driver || s.owned;
  $("disconnect").hidden = !s.owned;
  $("disconnect").disabled = s.busy;
  $("savemap").hidden = !s.owned || !s.mapping;
  showExploration(s);
  $("savemap").disabled = s.busy;
  $("stop").classList.toggle("resume", s.stopped);
  $("stop").replaceChildren(...(s.stopped ? ["Resume"] : ["Stop ", el("kbd", "Space")]));
  $("avoid").setAttribute("aria-checked", s.avoid);
  $("avoid").textContent = s.avoid ? "On" : "Off";
  document.querySelectorAll("[data-locked]").forEach((b) => { b.disabled = !s.unlocked; });
  const unlock = $("unlock");
  if (unlock) unlock.textContent = s.unlocked ? `Lock (${s.unlocked} s)` : "Unlock";
  $("views").hidden = !s.zed_live;
  if (view !== "go2" && !s.zed_live) pickView("go2");
  setCamera(s.demo ? s.live : view === "go2" ? s.camera_live : s.zed_live);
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
  if (managed) showHealth(s.health);
  showTask(s.task);
  showMap(s);
  if (managed && s.recording !== lastRecording) { lastRecording = s.recording; send({ type: "files" }); }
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

/* Map mode in the Connect form */
$("mode").onchange = () => {
  $("mapname").hidden = $("mode").value !== "localize";
  if (!$("mapname").hidden && !$("mapname").options.length) notify("No saved maps yet. Build a map and press Save map.");
};

/* Health */
function showHealth(h) {
  if (!h) return;
  const rows = [];
  const rate = (label, key, low) => {
    const v = h.rates[key];
    rows.push([label, v ? `${v} Hz` : "–", !v || v < low]);
  };
  rate("ZED colour", "zed", 5); rate("ZED depth", "depth", 3); rate("Odometry", "odom", 5);
  rate("Lidar", "lidar", 1); rate("Scan", "scan", 1);
  const loc = h.localization;
  if (loc) rows.push(["Position (ZED)", `${loc.state}, confidence ${loc.confidence}%` +
                      (loc.motion_prior && loc.motion_prior !== "off" ? `, legs ${loc.motion_prior}` : ""), !loc.ok]);
  const sys = h.system || {};
  if (sys.cpu !== undefined) rows.push(["Jetson CPU", `${sys.cpu}% (max core ${sys.cpu_max}%)`, sys.cpu_max > 95]);
  if (sys.gpu !== undefined) rows.push(["Jetson GPU", `${sys.gpu}%`, false]);
  if (sys.ram_used !== undefined) rows.push(["Memory", `${(sys.ram_used / 1024).toFixed(1)} / ${(sys.ram_total / 1024).toFixed(1)} GB`, sys.ram_used / sys.ram_total > 0.9]);
  if (sys.temp !== undefined) rows.push(["Hottest part", `${sys.temp} °C`, sys.temp > 85]);
  if (sys.wifi !== undefined) rows.push(["Wi-Fi signal", `${sys.wifi} dBm`, sys.wifi < -75]);
  if (sys.disk_free !== undefined) rows.push(["Disk free", `${(sys.disk_free / 1e9).toFixed(0)} GB`, sys.disk_free < 20e9]);
  $("health").replaceChildren(...rows.flatMap(([name, value, bad]) => [el("dt", name), el("dd", value, { className: bad ? "bad" : "" })]));
}

/* Runs, maps and camera mount */
const gb = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`);
function confirmButton(label, go) {
  const b = el("button", label);
  let timer = null;
  b.onclick = () => {
    if (timer) { clearTimeout(timer); timer = null; b.classList.remove("asking"); b.textContent = label; go(); return; }
    b.classList.add("asking"); b.textContent = "Press again";
    timer = setTimeout(() => { timer = null; b.classList.remove("asking"); b.textContent = label; }, 4000);
  };
  return b;
}
function showFiles(f) {
  $("disk").textContent = f.free ? `${gb(f.free)} free on the Jetson` : "";
  $("runs").replaceChildren(...(f.runs.length ? f.runs.map((r) => {
    const li = el("li", "");
    const text = `${r.name} · ${gb(r.bytes)}${r.map ? " · map" : ""}${r.name === f.active_run ? " · recording" : ""}`;
    li.append(el("span", text));
    if (r.name !== f.active_run) li.append(confirmButton("Delete", () => send({ type: "delete_run", name: r.name })));
    return li;
  }) : [el("li", "No recorded runs.")]));
  $("maps").replaceChildren(...(f.maps.length ? f.maps.map((m) => {
    const li = el("li", "");
    li.append(el("span", m.name + (m.image ? "" : " · no image")),
              confirmButton("Delete", () => send({ type: "delete_map", name: m.name })));
    return li;
  }) : [el("li", "No saved maps.")]));
  const keep = $("mapname").value;
  $("mapname").replaceChildren(...f.maps.map((m) => el("option", m.name, { value: m.name })));
  if (f.maps.some((m) => m.name === keep)) $("mapname").value = keep;
  if (f.mount) {
    const inputs = $("mountform").querySelectorAll("input");
    if (![...inputs].some((i) => i === document.activeElement)) f.mount.forEach((v, i) => { inputs[i].value = v; });
  }
}
$("refreshfiles").onclick = () => send({ type: "files" });
$("mountform").onsubmit = (e) => {
  e.preventDefault();
  send({ type: "mount", values: [...$("mountform").querySelectorAll("input")].map((i) => +i.value) });
};

/* Map tab: saved or growing map, robot, Nav2 path. Click to place a goal, drag to aim it. */
function pickTab(t) {
  tab = t;
  $("tabnear").setAttribute("aria-selected", String(t === "near"));
  $("tabmap").setAttribute("aria-selected", String(t === "map"));
  $("plan").hidden = t !== "near";
  $("mappanel").hidden = t !== "map";
  if (state) showMap(state);
}
$("tabnear").onclick = () => pickTab("near");
$("tabmap").onclick = () => pickTab("map");

const mapImg = new Image();
let mapSeq = 0, mapView = null, pending = null, dragFrom = null;
function showMap(s) {
  if (s.map && s.map.seq !== mapSeq) { mapSeq = s.map.seq; mapImg.src = `/map.png?${mapSeq}-${Date.now()}`; }
  const g = s.goal;
  $("goaltext").textContent = pending ? `New goal ${pending.x.toFixed(2)}, ${pending.y.toFixed(2)} m`
    : g ? `${g.text}${g.remaining != null && g.state === "active" ? ` · ${g.remaining} m left` : ""}` : "No goal";
  $("sendgoal").hidden = !pending;
  $("sendgoal").disabled = !s.nav_ready;
  $("cancelgoal").hidden = !(g && (g.state === "active" || g.state === "sent"));
  $("mapnote").textContent = !s.map ? "No map yet. Connect with Build map or Use saved map."
    : !s.nav ? "Connect with Navigation on to send goals."
    : !s.nav_ready ? "Navigation is starting…"
    : s.stopped ? "Click to place a goal, drag to aim it. The robot moves only after Resume."
    : "Click to place a goal, drag to aim it.";
  if (tab === "map") drawMap(s);
}
mapImg.onload = () => { if (state && tab === "map") drawMap(state); };

function drawMap(s) {
  const canvas = $("mapview"), dpr = devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  }
  const g = canvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const m = s.map;
  if (!m || !mapImg.complete || !mapImg.naturalWidth) { mapView = null; return; }
  const scale = Math.min(w / m.width, h / m.height);   // screen px per map cell
  const ox = (w - m.width * scale) / 2, oy = (h - m.height * scale) / 2;
  g.imageSmoothingEnabled = false;
  g.drawImage(mapImg, ox, oy, m.width * scale, m.height * scale);
  const toScreen = (x, y) => [ox + (x - m.x) / m.resolution * scale, oy + (m.height - (y - m.y) / m.resolution) * scale];
  mapView = { toWorld: (px, py) => [m.x + (px - ox) / scale * m.resolution, m.y + (m.height - (py - oy) / scale) * m.resolution] };
  if (s.path && s.path.length > 1) {
    g.strokeStyle = "#0b6477"; g.lineWidth = 3; g.beginPath();
    s.path.forEach(([x, y], i) => { const [px, py] = toScreen(x, y); i ? g.lineTo(px, py) : g.moveTo(px, py); });
    g.stroke();
  }
  const arrow = (x, y, yaw, color, size) => {
    const [px, py] = toScreen(x, y);
    g.save(); g.translate(px, py); g.rotate(-yaw); g.fillStyle = color;
    g.beginPath(); g.moveTo(size, 0); g.lineTo(-size * 0.6, size * 0.6); g.lineTo(-size * 0.3, 0); g.lineTo(-size * 0.6, -size * 0.6); g.fill();
    g.restore();
  };
  const goal = pending || (s.goal && ["sent", "active"].includes(s.goal.state) ? s.goal : null);
  if (goal) arrow(goal.x, goal.y, goal.yaw, pending ? "#8a5200" : "#0b6477", 12);
  if (s.pose) arrow(s.pose[0], s.pose[1], s.pose[2], "#c3201b", 14);
}

const mapPoint = (e) => { const r = $("mapview").getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
$("mapview").onpointerdown = (e) => {
  if (!mapView || !state || !state.nav) return;
  $("mapview").setPointerCapture(e.pointerId);
  dragFrom = mapPoint(e);
  const [x, y] = mapView.toWorld(...dragFrom);
  const p = state.pose;
  pending = { x, y, yaw: p ? Math.atan2(y - p[1], x - p[0]) : 0 };
  showMap(state);
};
$("mapview").onpointermove = (e) => {
  if (!dragFrom || !pending) return;
  const [px, py] = mapPoint(e);
  if (Math.hypot(px - dragFrom[0], py - dragFrom[1]) > 8) pending.yaw = Math.atan2(-(py - dragFrom[1]), px - dragFrom[0]);
  drawMap(state);
};
$("mapview").onpointerup = $("mapview").onpointercancel = () => { dragFrom = null; };
$("sendgoal").onclick = () => {
  if (pending && send({ type: "goal", x: pending.x, y: pending.y, yaw: pending.yaw })) pending = null;
};
$("cancelgoal").onclick = () => { pending = null; send({ type: "cancel_goal" }); };
addEventListener("keydown", (e) => { if (e.key === "Escape" && pending) { pending = null; if (state) showMap(state); } });

/* Text commands: the planner reads /task/command and reports on /task/status. */
let taskSeen = "";
function showTask(t) {
  if (!t) return;
  $("planner").textContent = t.online ? `Planner online${t.planner ? ` (${t.planner})` : ""}.`
    : "Planner offline: commands need the planner on the server (or the test planner on the Jetson).";
  $("taskform").querySelector("button").disabled = !t.online;
  $("canceltask").disabled = !t.id;
  const key = JSON.stringify(t.log.at(-1) || "") + t.log.length;
  if (key === taskSeen) return;
  taskSeen = key;
  $("tasklog").replaceChildren(...t.log.slice().reverse().map((e) => {
    const li = el("li", "");
    li.append(el("time", e.time), el("span", e.state || "", { className: `state ${e.state || ""}` }),
              el("span", `${e.id ? `#${e.id} ` : ""}${e.text}`));
    return li;
  }));
}
$("taskform").onsubmit = (e) => {
  e.preventDefault();
  const text = $("tasktext").value.trim();
  if (text && send({ type: "task", text })) $("tasktext").value = "";
};
$("canceltask").onclick = () => send({ type: "cancel_task" });

open();

/* Frontier exploration: the explorer on the Jetson reports on /go2_jetson/exploration. */
function showExploration(s) {
  const e = s.exploration;
  const running = !!e && (e.state === "exploring" || e.state === "returning");
  $("explore").hidden = !s.owned || !s.nav;
  $("explore").disabled = s.busy || (!running && !s.nav_ready);
  $("explore").textContent = running ? "Stop exploring" : "Explore";
  $("explore").classList.toggle("running", running);
  $("explore").classList.toggle("primary", !running);
  const line = $("exploration");
  line.hidden = !e || e.state === "idle";
  if (line.hidden) return;
  line.dataset.state = e.state;
  const min = Math.floor(e.elapsed_s / 60), sec = String(e.elapsed_s % 60).padStart(2, "0");
  const phase = e.phase === "quality" ? "closer looks" : e.phase === "frontier" ? "frontiers" : e.phase;
  const chips = [`${min}:${sec}`, `${e.viewpoints} viewpoints`, `${e.known_m2} m² known`];
  if (e.failed) chips.push(`${e.failed} skipped`);
  if (running && e.frontiers) chips.push(`${e.frontiers} areas left`);
  if (running && phase) chips.push(phase);
  const stats = el("span", "", { className: "xstats" });
  stats.append(...chips.map((c) => el("span", c, { className: "chip" })));
  const title = { exploring: "Exploring", returning: "Walking back", done: "Explored", stopped: "Exploration stopped",
                  failed: "Exploration failed" }[e.state] || `Exploration ${e.state}`;
  const parts = [el("span", title, { className: "xstate" }), el("span", e.message, { className: "xmsg" }), stats];
  if (e.seen_close) {
    const pct = Math.round(e.seen_close * 100);
    const meter = el("span", "", { className: "meter", title: "Walls and furniture seen from within 1.5 m" });
    const bar = el("span", "");
    bar.append(el("i", "", { style: `width: ${pct}%` }));
    meter.append(bar, el("span", `${pct}% seen close`));
    parts.push(meter);
  }
  line.replaceChildren(...parts);
}
