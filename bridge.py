"""Links to the robot. RosBridge talks to go2_ros2_sdk; DemoBridge fakes a robot."""

import asyncio
import json
import math
import os
import threading
import time

import cv2
import numpy as np

JPEG_QUALITY = [cv2.IMWRITE_JPEG_QUALITY, 75]
ZED_TOPIC = "/zed/zed_node/rgb/color/rect/image/compressed"  # already JPEG: passed through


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
        from sensor_msgs.msg import CompressedImage, Image, LaserScan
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
        p = m.pose.pose
        self.robot.update(x=round(p.position.x, 2), y=round(p.position.y, 2),
                          yaw=round(math.degrees(yaw_of(p.orientation)), 1))

    def _on_scan(self, m):
        self.scan_at = time.monotonic()
        points = []
        for i, r in enumerate(m.ranges):
            if math.isfinite(r) and m.range_min <= r <= min(m.range_max, 8.0):
                a = m.angle_min + i * m.angle_increment
                points.append([round(r * math.cos(a), 2), round(r * math.sin(a), 2)])
        self.scan = points

    def _on_zed(self, m):
        now = time.monotonic()
        self.zed_at = now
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
