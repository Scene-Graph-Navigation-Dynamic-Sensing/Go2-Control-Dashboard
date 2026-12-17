"""Go2 dashboard server. Start it with ./run.sh"""

import argparse
import asyncio
import collections
import ipaddress
import json
import math
import os
import re
import signal
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

import commands as c
import jetson

STATIC = Path(__file__).parent / "static"
MAX_LINEAR = 0.2    # m/s
MAX_TURN = 0.5      # rad/s
MAX_TILT = 0.5      # rad
DRIVE_TIMEOUT = 0.4  # s without a drive message before the robot is stopped
UNLOCK_SECONDS = 60
RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")  # recorded runs and saved maps


class Refused(Exception):
    """A command was not sent. The message is shown to the person."""


def number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Refused("That value is not a number.")
    return max(low, min(high, value))


class Driver:
    """Starts and stops `ros2 launch go2_robot_sdk robot.launch.py`."""

    def __init__(self, log):
        self.process = None
        self.log = log
        self.slam = False
        self.nav = False
        self.record = ""
        self.localize = ""

    def running(self):
        return self.process is not None and self.process.returncode is None

    async def start(self, ip, slam, nav, zed=False, record="", localize=""):
        flag = lambda on: "true" if on else "false"
        managed_script = os.environ.get("DASHBOARD_DRIVER_SCRIPT")
        # The ZED camera, recording and saved maps exist only in the managed (Jetson) driver script.
        named = [f"slam={flag(slam)}", f"nav2={flag(nav)}", f"zed={flag(zed)}",
                 f"record={record}", f"map={localize}"]
        command = ([managed_script, ip, *named] if managed_script else [
            "ros2", "launch", "go2_robot_sdk", "robot.launch.py", "rviz2:=false",
            f"slam:={flag(slam)}", f"nav2:={flag(nav)}", "joystick:=false"])
        self.process = await asyncio.create_subprocess_exec(
            *command,
            env={**os.environ, "ROBOT_IP": ip, "CONN_TYPE": "webrtc"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True, limit=1 << 20)
        self.slam, self.nav = slam, nav
        self.record, self.localize = (record, localize) if managed_script else ("", "")
        asyncio.create_task(self._read(self.process))

    async def _read(self, process):
        while True:
            try:
                line = await process.stdout.readline()
            except ValueError:  # one line longer than the buffer
                continue
            if not line:
                break
            text = line.decode(errors="replace").rstrip()
            print(text, flush=True)
            if any(w in text for w in ("ERROR", "Error", "Failed", "validated", "process has died")):
                self.log(text[-300:], "robot")
        code = await process.wait()
        self.log(f"Robot driver ended (code {code}).", "robot")

    async def stop(self):
        process = self.process
        if not self.running():
            return
        for sig, wait in ((signal.SIGINT, 8), (signal.SIGTERM, 4), (signal.SIGKILL, 2)):
            try:
                os.killpg(process.pid, sig)
                await asyncio.wait_for(process.wait(), wait)
                return
            except ProcessLookupError:
                return
            except asyncio.TimeoutError:
                pass


class Dashboard:
    def __init__(self, bridge, demo):
        self.bridge, self.demo = bridge, demo
        self.managed = bridge.managed
        self.owner = None
        self.owner_at = 0.0
        self._was_live = False
        self._last_gate_refusal = 0
        self.clients = []
        self.events = collections.deque(maxlen=80)
        self.event_id = 0
        self.driver = Driver(self.log)
        self.busy = False          # driver is starting or stopping
        self.stopped = self.managed  # hardware requires explicit Resume
        self.unlocked_until = 0.0
        self.avoid = False
        self.drive = None          # (x, y, yaw) while someone drives
        self.drive_at = 0.0
        self.drive_by = None
        self.stop_ticks = 0
        self.follow_up = None
        self.system = jetson.SystemStats() if self.managed else None
        self.mount = jetson.read_mount()
        self.task_id = 0

    def log(self, text, kind="info"):
        self.event_id += 1
        self.events.append(
            {"id": self.event_id, "time": time.strftime("%H:%M:%S"), "text": text, "kind": kind})

    # Motion ---------------------------------------------------------------

    def halt(self):
        """Stop walking. Repeated over a few ticks so it lands after the last move."""
        self.drive = self.drive_by = None
        if self.follow_up:
            self.follow_up.cancel()
            self.follow_up = None
        self.stop_ticks = 4
        self._send_stop()

    def _send_stop(self):
        # The driver ignores all-zero velocities, so stopping needs its own command.
        self.bridge.request(c.SPORT, c.STOP_MOVE)
        if self.avoid:
            self.bridge.request(c.AVOID, 1003, {"x": 0, "y": 0, "yaw": 0, "mode": 0})

    async def motion_loop(self):
        while True:
            await asyncio.sleep(0.1)
            try:
                if self.managed:
                    refusal = self.bridge.control.get("refusal_id", 0)
                    if refusal != self._last_gate_refusal:
                        self._last_gate_refusal = refusal
                        self.log(self.bridge.control.get("last_refusal", "Command refused"), "warn")
                    # Signal gaps (browser heartbeat, robot telemetry) no longer stop the
                    # robot or need a Resume: the gate halts motion while data is missing.
                    # Closing or reloading the page still stops it (see the socket handler).
                    self._was_live = self.bridge.live()
                    if self.bridge.control.get("enabled") is False:
                        self.stopped = True
                if self.drive and time.monotonic() - self.drive_at > DRIVE_TIMEOUT:
                    self.halt()   # no drive messages: stand still until the next one, no Resume
                if self.stopped and not self.managed:
                    # Zero velocity on the higher-priority input holds Nav2 back.
                    self.bridge.twist(0, 0, 0)
                elif self.drive and not self.stopped:
                    self.bridge.twist(*self.drive)
                if self.stop_ticks:
                    self.stop_ticks -= 1
                    self._send_stop()
            except Exception as e:
                print(f"Motion loop: {e}", flush=True)

    # Messages from the page -------------------------------------------------

    def need_ready(self, when_stopped=False):
        if not self.bridge.live():
            raise Refused("Robot is not connected.")
        if self.stopped and not when_stopped:
            raise Refused("Robot is stopped. Press Resume first.")

    def unlocked(self):
        return time.monotonic() < self.unlocked_until

    async def handle(self, client, m):
        kind = m.get("type")
        if kind == "heartbeat":
            if self.owner is client:
                self.owner_at = time.monotonic()
            return
        if self.managed and kind not in ("stop", "files"):
            if self.owner is not None and self.owner is not client:
                raise Refused("Another window controls the robot. Stop is available to everyone.")
            self.owner, self.owner_at = client, time.monotonic()
        handler = getattr(self, f"on_{kind}", None) if isinstance(kind, str) else None
        if handler is None:
            raise Refused("Unknown command.")
        result = handler(client, m)
        if asyncio.iscoroutine(result):
            await result

    async def on_stop(self, client, m):
        explore = self.bridge.exploration_state()
        if explore and explore["state"] in ("exploring", "returning"):
            self.bridge.explore("stop")
        if not self.stopped:
            self.log("Stopped.", "warn")
        self.stopped = True
        self.unlocked_until = 0.0
        self.halt()
        if self.managed and not await self.bridge.set_enabled(False):
            self.log("Control gate did not acknowledge Stop. Use the remote control.", "warn")

    async def on_resume(self, client, m):
        self.need_ready(when_stopped=True)
        if self.managed and not await self.bridge.set_enabled(True):
            raise Refused("Control gate is unavailable or robot telemetry is stale.")
        self.stopped = False
        self.log("Resumed.")

    def on_drive(self, client, m):
        x, y, yaw = (number(m.get(k, 0), -1, 1) for k in ("x", "y", "yaw"))
        if not (x or y or yaw):
            if self.drive and self.drive_by is client:
                self.halt()
            return
        self.need_ready()
        if self.drive and self.drive_by is not client:
            raise Refused("Another window is driving the robot.")
        speed = number(m.get("speed", 0.2), 0.1, MAX_LINEAR)
        turn = number(m.get("turn", 0.5), 0.2, MAX_TURN)
        self.stop_ticks = 0
        norm = max(1.0, math.hypot(x, y))
        self.drive = (x / norm * speed, y / norm * speed, yaw * turn)
        self.drive_at, self.drive_by = time.monotonic(), client

    def on_action(self, client, m):
        a = c.ACTIONS.get(m.get("id"))
        if a is None:
            raise Refused("Unknown action.")
        if c.blocked(a) and m.get("on") is not False:
            raise Refused(f"Blocked to protect the enclosure. {a['harm']}")
        self.need_ready(a.get("when_stopped", False))
        if a["locked"] and not self.unlocked() and m.get("on") is not False:
            raise Refused("Unlock acrobatics first.")
        if self.drive:
            raise Refused("Stop driving before starting an action.")
        parameter, label = None, a["label"]
        if a.get("kind") == "switch":
            on = m.get("on") is not False
            parameter, label = {"data": on}, f"{label}: {'start' if on else 'end'}"
        if self.follow_up:
            self.follow_up.cancel()
            self.follow_up = None
        self.stop_ticks = 0
        self.bridge.request(c.SPORT, a["api"], parameter)
        if "then" in a:
            delay, api = a["then"]
            self.follow_up = asyncio.get_running_loop().call_later(
                delay, self.bridge.request, c.SPORT, api)
        self.log(f"Sent: {label}")

    async def on_unlock(self, client, m):
        if m.get("on"):
            if c.ENCLOSURE_ATTACHED:
                raise Refused("Acrobatics are blocked while the enclosure is attached.")
            self.need_ready()
            if self.managed and not await self.bridge.set_unlocked(True):
                raise Refused("The hardware gate did not acknowledge unlock.")
            self.unlocked_until = time.monotonic() + UNLOCK_SECONDS
            self.log(f"Acrobatics unlocked for {UNLOCK_SECONDS} seconds.", "warn")
        else:
            self.unlocked_until = 0.0
            if self.managed:
                await self.bridge.set_unlocked(False)

    def on_avoid(self, client, m):
        self.need_ready()
        if self.drive:
            raise Refused("Stop driving before changing obstacle avoidance.")
        on, loop = bool(m.get("on")), asyncio.get_running_loop()

        def finish(ok):
            if ok and not self.stopped:
                self.bridge.request(c.AVOID, 1001, {"enable": on})
                self.avoid = on
                self.log(f"Sent: obstacle avoidance {'on' if on else 'off'}")
            else:
                self.log("Obstacle avoidance was not changed. The driver did not answer.", "error")
        self.bridge.set_avoid_routing(on, lambda ok: loop.call_soon_threadsafe(finish, ok))

    def on_tilt(self, client, m):
        self.need_ready()
        if self.drive:
            raise Refused("Stop driving before tilting the body.")
        x, y, z = (number(m.get(k, 0), -MAX_TILT, MAX_TILT) for k in ("roll", "pitch", "yaw"))
        self.bridge.request(c.SPORT, 1007, {"x": x, "y": y, "z": z})

    def on_speed_level(self, client, m):
        self.need_ready()
        level = int(number(m.get("value"), -1, 1))
        self.bridge.request(c.SPORT, 1015, {"data": level})
        self.log(f"Sent: robot pace {('slow', 'normal', 'fast')[level + 1]}")

    def on_light(self, client, m):
        self.need_ready(True)
        if m.get("color") not in c.LIGHT_COLORS:
            raise Refused("Unknown light color.")
        self.bridge.request(c.VUI, 1007, {"color": m["color"], "time": 10})
        self.log(f"Sent: {m['color']} light for 10 seconds")

    def on_brightness(self, client, m):
        self.need_ready(True)
        value = int(number(m.get("value"), 0, 10))
        self.bridge.request(c.VUI, 1005, {"brightness": value})
        self.log(f"Sent: headlight {value}/10")

    def on_volume(self, client, m):
        self.need_ready(True)
        value = int(number(m.get("value"), 0, 10))
        self.bridge.request(c.VUI, 1003, {"volume": value})
        self.log(f"Sent: volume {value}/10")

    def on_custom(self, client, m):
        self.need_ready()
        topic = c.CUSTOM_TOPICS.get(m.get("topic"))
        if topic is None:
            raise Refused("Unknown service.")
        if topic == c.SPORT and not c.custom_motion_ok(m.get("api")):
            raise Refused("Blocked to protect the enclosure. Only known gentle motions are allowed.")
        if topic != c.VUI and not c.ENCLOSURE_ATTACHED and not self.unlocked():
            raise Refused("Unlock acrobatics first. A custom command can trigger any motion.")
        api = m.get("api")
        if isinstance(api, bool) or not isinstance(api, int) or not 1000 <= api <= 9999:
            raise Refused("Command number must be between 1000 and 9999.")
        text = str(m.get("parameter") or "").strip()
        try:
            parameter = json.loads(text) if text else None
        except ValueError:
            raise Refused('Parameters must be JSON, for example {"data": true}.')
        if self.managed and not c.request_allowed(topic, api, parameter,
                                                  enabled=not self.stopped,
                                                  unlocked=self.unlocked()):
            raise Refused("Custom command refused by the hardware command policy.")
        self.bridge.request(topic, api, parameter)
        self.log(f"Sent: custom command {api} {text}")

    async def on_connect(self, client, m):
        if self.demo:
            raise Refused("Demo mode has no driver to start.")
        if self.busy or self.driver.running():
            raise Refused("The robot driver is already running.")
        if self.bridge.driver_running():
            raise Refused("A driver is already running in another terminal.")
        try:
            ip = str(ipaddress.IPv4Address(str(m.get("ip", "")).strip()))
        except ValueError:
            raise Refused("Enter a robot address such as 192.168.12.1.")
        record = str(m.get("record") or "").strip()
        if record and not RUN_NAME.fullmatch(record):
            raise Refused("Run name: up to 40 letters, digits, - or _.")
        mode = m.get("mode") or ("map" if m.get("slam") else "free")
        if mode not in ("free", "map", "localize"):
            raise Refused("Unknown map mode.")
        localize = str(m.get("map") or "").strip() if mode == "localize" else ""
        if mode == "localize" and not jetson.map_exists(localize):
            raise Refused("Pick a saved map to localize on.")
        if (record or m.get("zed") or localize) and not os.environ.get("DASHBOARD_DRIVER_SCRIPT"):
            raise Refused("The ZED camera, recording and saved maps need the Jetson driver script.")
        zed = bool(m.get("zed"))
        if mode != "free" and jetson.map_source() == "zed" and not zed:
            zed = True     # the map and the robot's position come from the ZED
            self.log("The ZED camera starts too: the map and position come from it.")
        self.busy = True
        try:
            self.avoid = False
            if self.managed:
                self.stopped = True
            self.log(f"Starting robot driver for {ip}. Close the phone app if it is open.")
            await self.driver.start(ip, mode == "map", bool(m.get("nav")), zed, record, localize)
            if record:
                self.log(f"Recording run '{record}'. It stops when you disconnect.")
        except FileNotFoundError:
            raise Refused("ros2 was not found. Start the dashboard with ./run.sh.")
        finally:
            self.busy = False

    async def on_disconnect(self, client, m):
        if self.busy or not self.driver.running():
            raise Refused("This dashboard did not start the driver, so it cannot close it.")
        self.busy = True
        try:
            self.halt()
            await asyncio.sleep(0.5)
            await self.driver.stop()
            self.avoid = False
        finally:
            self.busy = False

    async def on_save_map(self, client, m):
        script = os.environ.get("DASHBOARD_SAVE_MAP_SCRIPT")
        if not script:
            raise Refused("Saving maps needs the Jetson setup.")
        if self.busy or not self.driver.running() or not self.driver.slam:
            raise Refused("Connect with Build map on first.")
        name = self.driver.record or "map"
        self.busy = True
        try:
            self.log(f"Saving map '{name}'.")
            process = await asyncio.create_subprocess_exec(
                script, name, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                out, _ = await asyncio.wait_for(process.communicate(), 60)
            except asyncio.TimeoutError:
                process.kill()
                raise Refused("Saving the map took over 60 s and was stopped.")
            text = out.decode(errors="replace").strip()
            print(text, flush=True)
            if process.returncode:
                raise Refused(f"Map not saved: {text[-200:]}")
            self.log(f"Map '{name}' saved.")
        finally:
            self.busy = False

    # Navigation goals -------------------------------------------------------

    def on_goal(self, client, m):
        if not self.driver.running() or not self.driver.nav:
            raise Refused("Connect with Navigation on first.")
        x, y = number(m.get("x"), -500, 500), number(m.get("y"), -500, 500)
        yaw = number(m.get("yaw"), -math.pi, math.pi)
        if not self.bridge.send_goal(x, y, yaw):
            raise Refused("Nav2 is not ready yet. Wait a few seconds.")
        self.log(f"Goal sent: {x:.2f}, {y:.2f} m." + (" Press Resume to let the robot move."
                                                      if self.stopped else ""))

    def on_cancel_goal(self, client, m):
        if not self.bridge.cancel_goal():
            raise Refused("No goal is running.")
        self.log("Goal canceled.")

    # Text commands ---------------------------------------------------------------

    # Exploration --------------------------------------------------------------

    async def on_explore(self, client, m):
        """Start or stop frontier exploration. Starting also resumes, since Nav2 drives."""
        action = m.get("action")
        if action == "stop":
            self.bridge.explore("stop")
            self.log("Exploration stopped.")
            return
        if action != "start":
            raise Refused("Unknown exploration command.")
        if not (self.driver.running() and self.driver.nav):
            raise Refused("Connect with Navigation on (and Build map) to explore.")
        if not self.bridge.navigation_ready():
            raise Refused("Nav2 is still starting. Try again in a few seconds.")
        if self.stopped:
            await self.on_resume(client, m)
        if not self.bridge.explore("start"):
            raise Refused("The explorer is not reachable.")
        self.log("Exploration started: the robot maps the room by itself. Stop halts it at any time.")

    def on_task(self, client, m):
        text = " ".join(str(m.get("text", "")).split())
        if not text:
            raise Refused("Type what the robot should do.")
        if len(text) > 200:
            raise Refused("Keep the command under 200 characters.")
        if not self.bridge.planner_online():
            raise Refused("The planner is not running, so nobody would read the command.")
        self.task_id += 1
        self.bridge.send_task({"id": self.task_id, "text": text, "time": time.time()})
        self.log(f"Command {self.task_id}: {text}" + (" Press Resume to let the robot move."
                                                      if self.stopped else ""))

    def on_cancel_task(self, client, m):
        if not self.task_id:
            raise Refused("No command was sent.")
        self.bridge.cancel_task(self.task_id)
        self.bridge.cancel_goal()
        self.log(f"Command {self.task_id} canceled.")

    # Runs, maps and camera mount -----------------------------------------------

    async def _send_files(self, client):
        await client["ws"].send_json({
            "type": "files", "runs": jetson.list_runs(), "maps": jetson.list_maps(),
            "free": jetson.disk_free(), "mount": self.mount,
            "active_run": jetson.active_run(self.driver.record if self.driver.running() else "")})

    async def on_files(self, client, m):
        await self._send_files(client)

    async def on_delete_run(self, client, m):
        active = jetson.active_run(self.driver.record) if self.driver.running() else None
        try:
            jetson.delete_run(str(m.get("name", "")), active)
        except jetson.Refused as e:
            raise Refused(str(e))
        self.log(f"Run {m.get('name')} deleted.")
        await self._send_files(client)

    async def on_delete_map(self, client, m):
        in_use = self.driver.localize if self.driver.running() else None
        try:
            jetson.delete_map(str(m.get("name", "")), in_use)
        except jetson.Refused as e:
            raise Refused(str(e))
        self.log(f"Map {m.get('name')} deleted.")
        await self._send_files(client)

    async def on_mount(self, client, m):
        try:
            self.mount = jetson.write_mount(m.get("values"))
        except jetson.Refused as e:
            raise Refused(str(e))
        self.log("Camera mount saved. It applies from the next Connect with the ZED camera.")
        await self._send_files(client)

    # Web ------------------------------------------------------------------

    def state(self):
        return {
            "type": "state", "live": self.bridge.live(), "demo": self.demo,
            "driver": self.bridge.driver_running(), "owned": self.driver.running(),
            "busy": self.busy, "stopped": self.stopped, "avoid": self.avoid,
            "mapping": self.driver.running() and self.driver.slam,
            "recording": self.driver.record if self.driver.running() else "",
            "localize": self.driver.localize if self.driver.running() else "",
            "nav": self.driver.running() and self.driver.nav,
            "nav_ready": self.driver.running() and self.driver.nav and self.bridge.navigation_ready(),
            "map": self.bridge.map_info, "pose": self.bridge.map_pose, "path": self.bridge.path,
            "goal": self.bridge.goal,
            "exploration": self.bridge.exploration_state(),
            "task": {"online": self.bridge.planner_online(), "planner": self.bridge.planner_name,
                     "id": self.task_id, "log": list(self.bridge.task_log)},
            "health": {"rates": self.bridge.rates(), "system": self.system.snapshot() if self.system else {},
                       "localization": self.bridge.localization_state()},
            "unlocked": max(0, math.ceil(self.unlocked_until - time.monotonic())),
            "control": dict(self.bridge.control),
            "camera_live": self.bridge.live() and time.monotonic() - self.bridge.camera_at < 3.0,
            "zed_live": time.monotonic() - self.bridge.zed_at < 3.0,
            "scan_live": self.bridge.live() and time.monotonic() - self.bridge.scan_at < 3.0,
            "robot": dict(self.bridge.robot), "scan": self.bridge.scan if self.bridge.live()
            and time.monotonic() - self.bridge.scan_at < 3.0 else []}

    async def broadcast_loop(self):
        while True:
            await asyncio.sleep(0.2)
            if not self.clients:
                continue
            try:
                state = self.state()
            except Exception as e:
                print(f"State: {e}", flush=True)
                continue
            for client in list(self.clients):
                if client.get("busy"):
                    continue  # slow page: skip this update
                client["busy"] = True
                asyncio.create_task(self._push(client, state))

    async def _push(self, client, state):
        try:
            events = [e for e in self.events if e["id"] > client["seen"]]
            if events:
                client["seen"] = events[-1]["id"]
            await client["ws"].send_json({**state, "events": events})
        except (ConnectionError, RuntimeError):
            pass
        finally:
            client["busy"] = False

    async def websocket(self, request):
        ws = web.WebSocketResponse(heartbeat=5, max_msg_size=16384)
        await ws.prepare(request)
        client = {"ws": ws, "seen": 0, "busy": False}
        await ws.send_json({"type": "setup", "groups": c.GROUPS, "colors": c.LIGHT_COLORS,
                            "topics": list(c.CUSTOM_TOPICS), "enclosure": c.ENCLOSURE_ATTACHED,
                            "managed": self.managed,
                            "max_linear": MAX_LINEAR, "max_turn": MAX_TURN,
                            "ip": os.environ.get("ROBOT_IP", "")})
        self.clients.append(client)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                    if not isinstance(data, dict):
                        raise Refused("Unknown command.")
                    if data.get("type") in ("connect", "disconnect"):
                        asyncio.create_task(self._guard(client, data))  # slow; keep Stop responsive
                    else:
                        await self._guard(client, data)
                except (ValueError, Refused):
                    pass
        finally:
            self.clients.remove(client)
            if self.managed and self.owner is client:
                self.stopped = True
                self.halt()
                self.owner = None
                await self.bridge.set_enabled(False)
            if self.drive_by is client:
                self.halt()
                self.log("Driving window closed. Robot told to stop.", "warn")
        return ws

    async def _guard(self, client, data):
        try:
            await self.handle(client, data)
        except Refused as e:
            await self._refuse(client, str(e))
        except Exception as e:
            print(f"Command {data.get('type')}: {e!r}", flush=True)
            await self._refuse(client, f"Command failed: {e}")

    async def _refuse(self, client, text):
        try:
            await client["ws"].send_json({"type": "refused", "text": text})
        except (ConnectionError, RuntimeError):
            pass

    async def camera(self, request):
        b = self.bridge
        src = request.query.get("src", "go2")
        frame, viewers = {
            "zed": (lambda: (b.zed_seq, b.zed_jpeg), "zed_viewers"),
            "depth": (lambda: (b.depth_seq, b.depth_jpeg), "depth_viewers"),
        }.get(src, (lambda: (b.jpeg_seq, b.jpeg), "viewers"))
        res = web.StreamResponse(headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=frame", "Cache-Control": "no-store"})
        await res.prepare(request)
        seen = frame()[0]
        setattr(b, viewers, getattr(b, viewers) + 1)
        if src == "depth":
            b.watch_depth(True)
        try:
            while request.transport and not request.transport.is_closing():
                await asyncio.sleep(0.03)
                if frame()[0] == seen:
                    continue
                seen, jpeg = frame()
                await res.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
        except ConnectionError:
            pass
        finally:
            setattr(b, viewers, getattr(b, viewers) - 1)
            if src == "depth" and not b.depth_viewers:
                b.watch_depth(False)
        return res

    async def map_image(self, request):
        if not self.bridge.map_png:
            raise web.HTTPNotFound()
        return web.Response(body=self.bridge.map_png, content_type="image/png",
                            headers={"Cache-Control": "no-store"})


@web.middleware
async def local_pages_only(request, handler):
    """Refuse other websites. Without this, any open web page could drive the robot."""
    try:
        host = urlsplit(f"//{request.host}").hostname or ""
        if host != "localhost":
            ipaddress.ip_address(host)
    except ValueError:
        raise web.HTTPForbidden(text="Open the dashboard by its IP address or localhost.")
    origin = request.headers.get("Origin")
    cross_site = request.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")
    if cross_site or (origin and urlsplit(origin).netloc != request.host):
        raise web.HTTPForbidden(text="Requests from other sites are refused.")
    return await handler(request)


def make_app(bridge, demo):
    dash = Dashboard(bridge, demo)
    app = web.Application(middlewares=[local_pages_only])
    app["dash"] = dash

    async def index(request):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    async def background(app):
        tasks = [asyncio.create_task(dash.motion_loop()), asyncio.create_task(dash.broadcast_loop())]
        yield
        for task in tasks:
            task.cancel()

    async def shut_down(app):
        dash.halt()
        for client in list(dash.clients):
            await client["ws"].close()
        await asyncio.sleep(0.5)
        await dash.driver.stop()
        if dash.system:
            dash.system.close()
        bridge.close()

    app.router.add_get("/", index)
    app.router.add_get("/ws", dash.websocket)
    app.router.add_get("/camera", dash.camera)
    app.router.add_get("/map.png", dash.map_image)
    app.router.add_static("/static", STATIC)
    app.cleanup_ctx.append(background)
    app.on_shutdown.append(shut_down)
    return app


def main():
    p = argparse.ArgumentParser(description="Go2 dashboard")
    p.add_argument("--demo", action="store_true", help="pretend robot, no ROS needed")
    p.add_argument("--host", default="127.0.0.1",
                   help="0.0.0.0 lets other devices on the network control the robot (no password)")
    p.add_argument("--port", type=int, default=8090)
    args = p.parse_args()
    from bridge import DemoBridge, RosBridge
    bridge = DemoBridge() if args.demo else RosBridge()
    shown = "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    print(f"Go2 dashboard: http://{shown}:{args.port}", flush=True)
    web.run_app(make_app(bridge, args.demo), host=args.host, port=args.port,
                print=None, shutdown_timeout=2)


if __name__ == "__main__":
    main()
