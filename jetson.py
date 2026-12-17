"""Jetson-side helpers for the managed dashboard: recorded runs, saved maps, the
camera mount in robot.env, and system load. Everything here is off unless the
Jetson setup (Go2-Jetson-Robot scripts/dashboard.sh) sets the paths."""

import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
RUN_FOLDER = re.compile(r"\d{8}_\d{6}_[A-Za-z0-9_-]{1,40}")
MOUNT_LIMITS = (1.0, 1.0, 1.0, math.pi, math.pi, math.pi)  # |x y z| in m, |roll pitch yaw| in rad


class Refused(Exception):
    """Shown to the person; the server turns it into its own Refused."""


def _dir(var):
    value = os.environ.get(var)
    return Path(value).expanduser() if value else None


def runs_dir():
    return _dir("RUNS_DIR")


def maps_dir():
    return _dir("MAPS_DIR")


def _size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def list_runs():
    root = runs_dir()
    if not root or not root.is_dir():
        return []
    runs = []
    for p in sorted(root.iterdir(), reverse=True):
        if p.is_dir() and RUN_FOLDER.fullmatch(p.name):
            runs.append({"name": p.name, "bytes": _size(p), "map": (p / "map").is_dir(),
                         "modified": int(p.stat().st_mtime)})
    return runs


MAP_FILES = {"zed": (".area", ".yaml"), "lidar": (".posegraph",)}


def map_source():
    """MAP_SOURCE in robot.env: zed (the ZED SDK's tracking and depth grid, default) or lidar."""
    value = (read_env("MAP_SOURCE") or os.environ.get("MAP_SOURCE") or "zed").strip().lower()
    return value if value in MAP_FILES else "zed"


def list_maps():
    """Saved maps the robot can localize on with the current MAP_SOURCE."""
    root = maps_dir()
    if not root or not root.is_dir():
        return []
    needed = MAP_FILES[map_source()]
    names = sorted({p.stem for p in root.glob(f"*{needed[0]}")})
    return [{"name": n, "image": (root / f"{n}.pgm").exists(),
             "modified": int((root / f"{n}{needed[0]}").stat().st_mtime)} for n in names
            if RUN_NAME.fullmatch(n) and all((root / f"{n}{ext}").exists() for ext in needed)]


def disk_free():
    root = runs_dir() or Path.home()
    try:
        return shutil.disk_usage(root if root.exists() else Path.home()).free
    except OSError:
        return None


def map_exists(name):
    root = maps_dir()
    return bool(root and RUN_NAME.fullmatch(name)
                and all((root / f"{name}{ext}").exists() for ext in MAP_FILES[map_source()]))


def delete_run(name, active=None):
    root = runs_dir()
    if not root or not RUN_FOLDER.fullmatch(name):
        raise Refused("That is not a run folder.")
    if name == active:
        raise Refused("This run is still recording. Disconnect first.")
    path = root / name
    if not path.is_dir():
        raise Refused("That run is already gone.")
    shutil.rmtree(path)


def delete_map(name, in_use=None):
    root = maps_dir()
    if not root or not RUN_NAME.fullmatch(name):
        raise Refused("That is not a map name.")
    if name == in_use:
        raise Refused("The robot is using this map. Disconnect first.")
    files = [p for p in root.glob(f"{name}.*")
             if p.suffix in (".area", ".posegraph", ".data", ".pgm", ".yaml")]
    if not files:
        raise Refused("That map is already gone.")
    for p in files:
        p.unlink()


def active_run(record):
    """The newest run folder ending in _<record>: the one being written now."""
    root = runs_dir()
    if not record or not root or not root.is_dir():
        return None
    found = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name.endswith(f"_{record}")
                   and RUN_FOLDER.fullmatch(p.name))
    return found[-1] if found else None


# Camera mount -------------------------------------------------------------

def _env_file():
    return _dir("DASHBOARD_ROBOT_ENV")


def read_env(key):
    """A KEY=value from robot.env (quotes stripped), or None."""
    path = _env_file()
    if not path or not path.exists():
        return None
    for line in path.read_text().splitlines():
        m = re.fullmatch(rf'\s*{re.escape(key)}=["\']?([^"\']*)["\']?\s*', line)
        if m:
            return m.group(1)
    return None


def read_mount():
    """ZED_MOUNT from robot.env as six floats, or None."""
    text = read_env("ZED_MOUNT")
    if text is None:
        return None
    try:
        values = [float(v) for v in text.split()]
    except ValueError:
        return None
    return values if len(values) == 6 else None


def check_mount(values):
    if not isinstance(values, list) or len(values) != 6:
        raise Refused("The camera mount needs six numbers.")
    out = []
    for v, limit, name in zip(values, MOUNT_LIMITS, ("x", "y", "z", "roll", "pitch", "yaw")):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise Refused(f"Camera mount {name} is not a number.")
        if abs(v) > limit:
            raise Refused(f"Camera mount {name} must be within ±{limit:g}.")
        out.append(round(float(v), 4))
    return out


def write_mount(values):
    path = _env_file()
    if not path or not path.exists():
        raise Refused("robot.env was not found on the Jetson.")
    values = check_mount(values)
    line = 'ZED_MOUNT="' + " ".join(f"{v:g}" for v in values) + '"'
    lines = path.read_text().splitlines()
    for i, old in enumerate(lines):
        if re.match(r"\s*ZED_MOUNT=", old):
            lines[i] = line
            break
    else:
        lines.append(line)
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return values


# System load ----------------------------------------------------------------

def parse_tegrastats(line):
    """One tegrastats line -> {ram_used, ram_total (MB), cpu (%), gpu (%), temp (°C)}."""
    out = {}
    m = re.search(r"RAM (\d+)/(\d+)MB", line)
    if m:
        out["ram_used"], out["ram_total"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"CPU \[([^\]]+)\]", line)
    if m:
        loads = [int(x) for x in re.findall(r"(\d+)%@", m.group(1))]
        if loads:
            out["cpu"] = round(sum(loads) / len(loads))
            out["cpu_max"] = max(loads)
    m = re.search(r"GR3D_FREQ (\d+)%", line)
    if m:
        out["gpu"] = int(m.group(1))
    temps = [float(t) for t in re.findall(r"(?:cpu|gpu|tj|soc\d)@(-?[\d.]+)C", line)]
    if temps:
        out["temp"] = round(max(temps))
    return out


def wifi_signal(text=None):
    """Signal level in dBm from /proc/net/wireless, or None."""
    if text is None:
        try:
            text = Path("/proc/net/wireless").read_text()
        except OSError:
            return None
    for line in text.splitlines()[2:]:
        parts = line.split()
        if len(parts) >= 4:
            try:
                return int(float(parts[3]))
            except ValueError:
                pass
    return None


class SystemStats:
    """Reads tegrastats once a second in a thread. Empty on machines without it."""

    def __init__(self):
        self.stats = {}
        self._process = None
        if shutil.which("tegrastats"):
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self._process = subprocess.Popen(["tegrastats", "--interval", "1000"],
                                             stdout=subprocess.PIPE, text=True)
            for line in self._process.stdout:
                self.stats = {**parse_tegrastats(line), "at": time.monotonic()}
        except OSError:
            self.stats = {}

    def snapshot(self):
        now = time.monotonic()
        if now - getattr(self, "_snap_at", 0) < 1.0:
            return self._snap
        self._snap_at, self._snap = now, self._read()
        return self._snap

    def _read(self):
        s = dict(self.stats)
        if s and time.monotonic() - s.pop("at", 0) > 5:
            s = {}
        signal = wifi_signal()
        if signal is not None:
            s["wifi"] = signal
        free = disk_free()
        if free is not None:
            s["disk_free"] = free
        return s

    def close(self):
        if self._process and self._process.poll() is None:
            self._process.terminate()
