"""Links to the robot. RosBridge talks to go2_ros2_sdk; DemoBridge fakes a robot."""

import asyncio
import collections
import json
import math
import os
import threading
import time

import cv2
import numpy as np

JPEG_QUALITY = [cv2.IMWRITE_JPEG_QUALITY, 75]
ZED_TOPIC = "/zed/zed_node/rgb/color/rect/image/compressed"  # already JPEG: passed through
DEPTH_TOPIC = "/zed/zed_node/depth/depth_registered"
DEPTH_MAX_M = 5.0  # colour scale of the depth view
# Rates shown in the health panel, by label.
RATE_TOPICS = {"zed": ZED_TOPIC, "depth": "/zed/zed_node/depth/camera_info", "odom": "odom",
               "lidar": "point_cloud2", "scan": "scan"}


def map_png(width, height, data):
    """OccupancyGrid cells -> PNG bytes: free white, occupied dark, unknown grey. Row 0 is the top (max y)."""
    grid = np.asarray(data, dtype=np.int16).reshape(height, width)
    img = np.full(grid.shape, 205, np.uint8)
    img[(grid >= 0) & (grid < 25)] = 254
    known = grid >= 25
    img[known] = (254 - np.clip(grid[known], 0, 100) * 2.2).astype(np.uint8)
    ok, png = cv2.imencode(".png", np.flipud(img))
    return png.tobytes() if ok else None


def depth_jpeg(depth_m):
    """Depth in metres -> colour JPEG (near warm, far cool), invalid black."""
    valid = np.isfinite(depth_m) & (depth_m > 0)
    scaled = np.zeros(depth_m.shape, np.uint8)
    scaled[valid] = (255 - np.clip(depth_m[valid] / DEPTH_MAX_M, 0, 1) * 255).astype(np.uint8)
    img = cv2.applyColorMap(scaled, cv2.COLORMAP_TURBO)
    img[~valid] = 0
    ok, data = cv2.imencode(".jpg", img, JPEG_QUALITY)
    return data.tobytes() if ok else None


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


class Bridge:
    def __init__(self):
        self.robot = {}
        self.scan = []
        self.last_data = 0.0
        self.viewers = 0
        self.jpeg = None
        self.jpeg_seq = 0
        self.managed = False
        self.control = {}
        self.camera_at = 0.0
        self.scan_at = 0.0
        self.zed_jpeg = None
        self.zed_seq = 0
        self.zed_at = 0.0
        self.zed_viewers = 0
        self.depth_jpeg = None
        self.depth_seq = 0
        self.depth_viewers = 0
        self.map_png = None
        self.map_info = None      # {seq, resolution, x, y, width, height}
        self.map_pose = None      # [x, y, yaw] of base_link in the map frame
        self.path = []            # Nav2 plan, map frame, at most 200 points
        self.goal = None          # {x, y, yaw, state, text, remaining}
        self._stamps = {k: collections.deque(maxlen=200) for k in RATE_TOPICS}
        self.task_log = collections.deque(maxlen=30)  # status messages from the planner
        self.planner_at = 0.0                         # last status or heartbeat from it
        self.planner_name = ""

    def _on_localization(self, msg):
        try:
            state = json.loads(msg.data)
        except (TypeError, ValueError):
            return
        if isinstance(state, dict):
            self._localization, self._localization_at = state, time.monotonic()

    def _on_exploration(self, msg):
        try:
            state = json.loads(msg.data)
        except (TypeError, ValueError):
            return
        if isinstance(state, dict):
            self._exploration = state

    def exploration_state(self):
        """The explorer's last status (Go2-Jetson-Robot explorer.py), or None without one."""
        s = getattr(self, "_exploration", None)
        if not s:
            return None
        goal = s.get("goal")
        return {"state": str(s.get("state", ""))[:20], "message": str(s.get("message", ""))[:200],
                "viewpoints": int(s.get("viewpoints") or 0), "failed": int(s.get("failed") or 0),
                "frontiers": int(s.get("frontiers") or 0), "known_m2": float(s.get("known_m2") or 0),
                "elapsed_s": int(s.get("elapsed_s") or 0),
                "phase": str(s.get("phase") or "")[:20],
                "seen_close": min(1.0, max(0.0, float(s.get("seen_close") or 0))),
                "goal": goal if isinstance(goal, list) and len(goal) == 4 else None}

    def explore(self, command):
        """Sends "start" or "stop" to the explorer. False without ROS."""
        pub = getattr(self, "_explore_pub", None)
        if pub is None:
            return False
        pub.publish(self._String(data=command))
        return True

    def localization_state(self):
        """The last report from zed_localization, or None when none came in 3 s."""
        s = getattr(self, "_localization", None)   # the demo bridge has no ROS
        if s is None or time.monotonic() - self._localization_at > 3.0:
            return None
        return {"ok": bool(s.get("ok")), "state": str(s.get("state", ""))[:120],
                "confidence": int(s.get("confidence") or 0), "motion_prior": str(s.get("motion_prior", ""))[:20]}

    def _tick(self, label):
        self._stamps[label].append(time.monotonic())

    def rates(self):
        now = time.monotonic()
        return {k: round(sum(1 for t in d if now - t < 3.0) / 3.0, 1) for k, d in self._stamps.items()}

    def navigation_ready(self):
        return False

    def send_goal(self, x, y, yaw):
        return False

    def cancel_goal(self):
        return False

    def watch_depth(self, on):
        pass

    def send_task(self, payload):
        return False

    def planner_online(self):
        return time.monotonic() - self.planner_at < 5.0

    def _on_task_status(self, text):
        try:
            status = json.loads(text)
        except (TypeError, ValueError):
            return
        if not isinstance(status, dict):
            return
        self.planner_at = time.monotonic()
        self.planner_name = str(status.get("planner", ""))[:40]
        if status.get("state") == "idle":  # heartbeat only
            return
        entry = {k: status[k] for k in ("id", "state", "text") if k in status}
        entry["text"] = str(entry.get("text", ""))[:300]
        entry["time"] = time.strftime("%H:%M:%S")
        self.task_log.append(entry)

    def live(self):
        return time.monotonic() - self.last_data < 3.0

    def _set_frame(self, bgr):
        ok, data = cv2.imencode(".jpg", bgr, JPEG_QUALITY)
        if ok:
            self.jpeg = data.tobytes()
            self.jpeg_seq += 1
            self.camera_at = time.monotonic()


class RosBridge(Bridge):
    def __init__(self):
        super().__init__()
        import rclpy
        from geometry_msgs.msg import Twist
        from go2_interfaces.msg import IMU, Go2State, WebRtcReq
        from nav_msgs.msg import Odometry
        from rcl_interfaces.srv import SetParameters
        from rclpy.qos import qos_profile_sensor_data
        from nav_msgs.msg import OccupancyGrid, Path
        from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
        from sensor_msgs.msg import CameraInfo, CompressedImage, Image, LaserScan, PointCloud2
        from std_msgs.msg import String
        from std_srvs.srv import SetBool

        self._rclpy, self._Twist, self._Req = rclpy, Twist, WebRtcReq
        # The web server owns Ctrl+C, so it can stop the robot before ROS closes.
        rclpy.init(signal_handler_options=rclpy.signals.SignalHandlerOptions.NO)
        self.node = rclpy.create_node("go2_dashboard")
        self.managed = os.environ.get("GO2_MANAGED_CONTROL") == "1"
        # twist_mux ranks cmd_vel_joy above Nav2's cmd_vel, so manual driving wins.
        self._twist_pub = self.node.create_publisher(
            Twist, "/go2/input/manual" if self.managed else "cmd_vel_joy", 1)
        self._req_pub = self.node.create_publisher(
            WebRtcReq, "/go2/input/request" if self.managed else "webrtc_req", 10)
        self._enable = self.node.create_client(SetBool, "/go2/control/set_enabled")
        self._unlock = self.node.create_client(SetBool, "/go2/control/set_unlocked")
        self._SetBool = SetBool
        self.node.create_subscription(String, "/go2/control/status", self._on_control, 1)
        self._params = self.node.create_client(SetParameters, "/go2_driver_node/set_parameters")
        self._last_frame = 0.0

        self.node.create_subscription(Go2State, "go2_states", self._on_state, 10)
        self.node.create_subscription(IMU, "imu", self._on_imu, 10)
        self.node.create_subscription(Odometry, "odom", self._on_odom, 10)
        self.node.create_subscription(LaserScan, "scan", self._on_scan, qos_profile_sensor_data)
        self.node.create_subscription(
            Image, "camera/image_raw", self._on_image, qos_profile_sensor_data)
        self._last_zed = 0.0
        self.node.create_subscription(
            CompressedImage, ZED_TOPIC, self._on_zed, qos_profile_sensor_data)
        # The robot's position source: zed_localization (Go2-Jetson-Robot) reports its state.
        self._localization, self._localization_at = None, 0.0
        self.node.create_subscription(String, "/go2_jetson/localization", self._on_localization, 10)
        # Lidar rate only: the cloud itself is not read here.
        self.node.create_subscription(
            PointCloud2, "point_cloud2", lambda m: self._tick("lidar"), qos_profile_sensor_data)
        # Depth rate from its small camera_info, so the 1 MB images are not read for it.
        self.node.create_subscription(
            CameraInfo, RATE_TOPICS["depth"], lambda m: self._tick("depth"), qos_profile_sensor_data)
        # Depth is 1 MB a frame: subscribed only while someone watches the depth view.
        self._Image, self._sensor_qos = Image, qos_profile_sensor_data
        self._depth_sub, self._last_depth = None, 0.0
        self._lock = threading.Lock()
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                             reliability=ReliabilityPolicy.RELIABLE)
        self.node.create_subscription(OccupancyGrid, "map", self._on_map, latched)
        # Frontier exploration (explorer.py in Go2-Jetson-Robot): status latched, commands plain.
        self._exploration = None
        self.node.create_subscription(String, "/go2_jetson/exploration", self._on_exploration, latched)
        self._explore_pub = self.node.create_publisher(String, "/go2_jetson/explore", 10)
        self.node.create_subscription(Path, "plan", self._on_path, 1)
        self._setup_navigation()
        self._task_pub = self.node.create_publisher(String, "/task/command", 10)
        self._cancel_pub = self.node.create_publisher(String, "/task/cancel", 10)
        self._String = String
        self.node.create_subscription(String, "/task/status", lambda m: self._on_task_status(m.data), 50)
        self.node.create_timer(0.2, self._update_pose)
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()

    def _spin(self):
        try:
            self._rclpy.spin(self.node)
        except Exception as e:
            if self._rclpy.ok():
                print(f"ROS link stopped: {e}", flush=True)

    def _on_state(self, m):
        self.last_data = time.monotonic()
        self.robot.update(
            mode=m.mode, gait=m.gait_type, height=round(float(m.body_height), 3),
            speed=round(math.hypot(m.velocity[0], m.velocity[1]), 2),
            feet=[int(f) for f in m.foot_force])

    def _on_imu(self, m):
        self.robot.update(roll=round(math.degrees(m.rpy[0]), 1),
                          pitch=round(math.degrees(m.rpy[1]), 1), temp=int(m.temperature))

    def _on_odom(self, m):
        self._tick("odom")
        p = m.pose.pose
        self.robot.update(x=round(p.position.x, 2), y=round(p.position.y, 2),
                          yaw=round(math.degrees(yaw_of(p.orientation)), 1))

    def _on_scan(self, m):
        self.scan_at = time.monotonic()
        self._tick("scan")
        points = []
        for i, r in enumerate(m.ranges):
            if math.isfinite(r) and m.range_min <= r <= min(m.range_max, 8.0):
                a = m.angle_min + i * m.angle_increment
                points.append([round(r * math.cos(a), 2), round(r * math.sin(a), 2)])
        self.scan = points

    def _setup_navigation(self):
        import tf2_ros
        from nav2_msgs.action import NavigateToPose
        from rclpy.action import ActionClient
        from rclpy.time import Time
        self._Time = Time
        self._tf = tf2_ros.Buffer()
        self._tf_listener = tf2_ros.TransformListener(self._tf, self.node, spin_thread=False)
        self._NavigateToPose = NavigateToPose
        self._nav = ActionClient(self.node, NavigateToPose, "navigate_to_pose")
        self._goal_handle = None

    def _update_pose(self):
        try:
            t = self._tf.lookup_transform("map", "base_link", self._Time())
        except Exception:
            self.map_pose = None
            return
        p, q = t.transform.translation, t.transform.rotation
        self.map_pose = [round(p.x, 3), round(p.y, 3), round(yaw_of(q), 3)]

    def _on_map(self, m):
        png = map_png(m.info.width, m.info.height, m.data)
        if png is None:
            return
        o = m.info.origin
        seq = (self.map_info or {}).get("seq", 0) + 1
        self.map_png = png
        self.map_info = {"seq": seq, "resolution": m.info.resolution, "width": m.info.width,
                         "height": m.info.height, "x": o.position.x, "y": o.position.y,
                         "yaw": yaw_of(o.orientation)}

    def _on_path(self, m):
        points = [(p.pose.position.x, p.pose.position.y) for p in m.poses]
        step = max(1, len(points) // 200)
        self.path = [[round(x, 2), round(y, 2)] for x, y in points[::step]]

    def navigation_ready(self):
        return self._nav.server_is_ready()

    def send_goal(self, x, y, yaw):
        from geometry_msgs.msg import PoseStamped
        if not self._nav.server_is_ready():
            return False
        pose = PoseStamped()
        pose.header.frame_id = "map"
        pose.header.stamp = self.node.get_clock().now().to_msg()
        pose.pose.position.x, pose.pose.position.y = float(x), float(y)
        pose.pose.orientation.z, pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        goal = self._NavigateToPose.Goal(pose=pose)
        self.goal = {"x": round(x, 2), "y": round(y, 2), "yaw": round(yaw, 2),
                     "state": "sent", "text": "Goal sent", "remaining": None}
        future = self._nav.send_goal_async(goal, feedback_callback=self._on_feedback)
        future.add_done_callback(self._on_accepted)
        return True

    def _on_accepted(self, future):
        try:
            handle = future.result()
        except Exception as e:
            self.goal = {**(self.goal or {}), "state": "failed", "text": f"Goal not sent: {e}"}
            return
        if not handle.accepted:
            self.goal = {**(self.goal or {}), "state": "failed", "text": "Nav2 refused the goal"}
            return
        self._goal_handle = handle
        self.goal = {**(self.goal or {}), "state": "active", "text": "Walking to the goal"}
        handle.get_result_async().add_done_callback(self._on_result)

    def _on_feedback(self, feedback):
        if self.goal and self.goal.get("state") == "active":
            self.goal = {**self.goal, "remaining": round(feedback.feedback.distance_remaining, 2)}

    def _on_result(self, future):
        from action_msgs.msg import GoalStatus
        try:
            status = future.result().status
        except Exception:
            status = GoalStatus.STATUS_UNKNOWN
        text = {GoalStatus.STATUS_SUCCEEDED: ("reached", "Goal reached"),
                GoalStatus.STATUS_CANCELED: ("canceled", "Goal canceled"),
                GoalStatus.STATUS_ABORTED: ("failed", "Nav2 gave up on the goal")}
        state, message = text.get(status, ("failed", f"Goal ended (status {status})"))
        self.goal = {**(self.goal or {}), "state": state, "text": message}
        self._goal_handle = None

    def cancel_goal(self):
        handle = self._goal_handle
        if handle is None:
            return False
        handle.cancel_goal_async()
        return True

    def send_task(self, payload):
        self._task_pub.publish(self._String(data=json.dumps(payload)))
        return True

    def cancel_task(self, task_id):
        self._cancel_pub.publish(self._String(data=json.dumps({"id": task_id})))

    def watch_depth(self, on):
        """Subscribe to depth only while the depth view is open."""
        with self._lock:
            if on and self._depth_sub is None:
                self._depth_sub = self.node.create_subscription(
                    self._Image, DEPTH_TOPIC, self._on_depth, self._sensor_qos)
            elif not on and self._depth_sub is not None:
                self.node.destroy_subscription(self._depth_sub)
                self._depth_sub = None

    def _on_depth(self, m):
        now = time.monotonic()
        if now - self._last_depth < 1 / 8 or m.encoding != "32FC1":
            return
        self._last_depth = now
        rows = np.frombuffer(m.data, np.uint8).reshape(m.height, m.step)
        depth = rows[:, :m.width * 4].copy().view("<f4").reshape(m.height, m.width)
        data = depth_jpeg(depth)
        if data:
            self.depth_jpeg = data
            self.depth_seq += 1

    def _on_zed(self, m):
        now = time.monotonic()
        self.zed_at = now
        self._tick("zed")
        if not self.zed_viewers or now - self._last_zed < 1 / 16:
            return
        data = bytes(m.data)
        if data[:3] != b"\xff\xd8\xff":  # only JPEG can go straight to the browser
            return
        self._last_zed = now
        self.zed_jpeg = data
        self.zed_seq += 1

    def _on_image(self, m):
        now = time.monotonic()
        if m.encoding in ("rgb8", "bgr8", "rgba8", "bgra8"):
            self.camera_at = now
        if not self.viewers or now - self._last_frame < 1 / 16:
            return
        self._last_frame = now
        if m.encoding not in ("rgb8", "bgr8", "rgba8", "bgra8"):
            return
        channels = 4 if "a8" in m.encoding else 3
        if m.step < m.width * channels or len(m.data) < m.height * m.step:
            return
        rows = np.frombuffer(m.data, np.uint8).reshape(m.height, m.step)
        frame = rows[:, :m.width * channels].reshape(m.height, m.width, channels)
        conversion = {"rgb8": cv2.COLOR_RGB2BGR, "rgba8": cv2.COLOR_RGBA2BGR,
                      "bgra8": cv2.COLOR_BGRA2BGR}.get(m.encoding)
        if conversion is not None:
            frame = cv2.cvtColor(frame, conversion)
        self._set_frame(frame)

    def _on_control(self, msg):
        try:
            self.control = json.loads(msg.data)
        except (TypeError, ValueError):
            self.control = {}

    async def set_enabled(self, enabled):
        success = await self._set_flag(self._enable, enabled)
        if success:
            self.control = {**self.control, "enabled": enabled}
        return success

    async def set_unlocked(self, unlocked):
        return await self._set_flag(self._unlock, unlocked)

    async def _set_flag(self, client, enabled):
        if not self.managed:
            return True
        if not client.service_is_ready():
            return False
        loop = asyncio.get_running_loop()
        result = loop.create_future()
        future = client.call_async(self._SetBool.Request(data=enabled))

        def done(f):
            try:
                success = f.result().success
            except Exception:
                success = False
            def deliver():
                if not result.done():
                    result.set_result(success)
            loop.call_soon_threadsafe(deliver)
        future.add_done_callback(done)
        try:
            success = await asyncio.wait_for(result, 2.0)
        except asyncio.TimeoutError:
            return False
        return success

    def driver_running(self):
        return "go2_driver_node" in self.node.get_node_names()

    def twist(self, x, y, yaw):
        m = self._Twist()
        m.linear.x, m.linear.y, m.angular.z = float(x), float(y), float(yaw)
        self._twist_pub.publish(m)

    def request(self, topic, api_id, parameter=None):
        m = self._Req()
        m.topic, m.api_id = topic, int(api_id)
        m.parameter = "" if parameter is None else json.dumps(parameter)
        self._req_pub.publish(m)

    def set_avoid_routing(self, on, done):
        """Tell the driver to send moves through the obstacle avoidance service."""
        from rcl_interfaces.msg import Parameter, ParameterType, ParameterValue
        from rcl_interfaces.srv import SetParameters
        if not self._params.service_is_ready():
            return done(False)
        value = ParameterValue(type=ParameterType.PARAMETER_BOOL, bool_value=on)
        req = SetParameters.Request(parameters=[Parameter(name="obstacle_avoidance", value=value)])

        def finished(future):
            try:
                done(all(r.successful for r in future.result().results))
            except Exception:
                done(False)
        self._params.call_async(req).add_done_callback(finished)

    def close(self):
        self._rclpy.shutdown()
        self._thread.join(timeout=2)


class DemoBridge(Bridge):
    """A pretend robot in a 6 x 5 m room, for trying the page without hardware."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self._cmd, self._cmd_at = (0.0, 0.0, 0.0), 0.0
        self._pose = [0.0, 0.0, 0.0]
        self._closed = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        t = 0.0
        while not self._closed:
            time.sleep(0.1)
            t += 0.1
            moving = time.monotonic() - self._cmd_at < 0.5
            vx, vy, w = self._cmd if moving else (0.0, 0.0, 0.0)
            x, y, a = self._pose
            x = max(-2.6, min(2.6, x + (vx * math.cos(a) - vy * math.sin(a)) * 0.1))
            y = max(-2.1, min(2.1, y + (vx * math.sin(a) + vy * math.cos(a)) * 0.1))
            self._pose = [x, y, math.remainder(a + w * 0.1, math.tau)]
            self.last_data = time.monotonic()
            step = 18 * math.sin(t * 12) if vx or vy or w else 0
            self.robot = dict(
                mode=3 if step else 1, gait=1, height=0.32, speed=round(math.hypot(vx, vy), 2),
                feet=[int(62 + step), int(60 - step), int(55 - step), int(57 + step)],
                roll=round(math.sin(t) * 0.6, 1), pitch=round(math.cos(t) * 0.8, 1), temp=41,
                x=round(x, 2), y=round(y, 2), yaw=round(math.degrees(self._pose[2]), 1))
            self.scan = self._room()
            self.scan_at = time.monotonic()
            if self.viewers:
                self._draw(t)

    def _room(self):
        x, y, a = self._pose
        points = []
        for i in range(240):
            b = i / 240 * math.tau
            c, s = math.cos(a + b), math.sin(a + b)
            rx = ((3 if c > 0 else -3) - x) / c if abs(c) > 1e-6 else 99
            ry = ((2.5 if s > 0 else -2.5) - y) / s if abs(s) > 1e-6 else 99
            r = min(rx, ry)
            points.append([round(r * math.cos(b), 2), round(r * math.sin(b), 2)])
        return points

    def _draw(self, t):
        img = np.full((360, 640, 3), (196, 190, 178), np.uint8)
        img[210:] = (120, 128, 134)
        shift = int(self._pose[2] * 200)
        for i in range(-8, 9):
            cv2.line(img, (320 + i * 40 + shift, 210), (320 + i * 160 + shift, 360), (98, 104, 110), 2)
        cv2.putText(img, "Demo camera", (24, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (60, 50, 40), 2)
        self._set_frame(img)

    def driver_running(self):
        return True

    def twist(self, x, y, yaw):
        self._cmd, self._cmd_at = (x, y, yaw), time.monotonic()
        self.sent.append(("twist", x, y, yaw))

    def request(self, topic, api_id, parameter=None):
        self.sent.append((topic, api_id, parameter))

    def set_avoid_routing(self, on, done):
        done(True)

    def close(self):
        self._closed = True
