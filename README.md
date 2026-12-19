# Go2 dashboard

Controls the Go2 from a browser, through the `go2_ros2_sdk` ROS driver.

![Dashboard on a laptop: camera, lidar view from above, drive pad and action panels](docs/images/dashboard.png)

Screenshots come from demo mode (`./run.sh --demo`), so the camera and room are simulated.

```mermaid
flowchart LR
    B["Browser<br/>static/ (index.html, app.js)"] <-->|"WebSocket /ws<br/>commands, 0.5 s heartbeat"| S["server.py<br/>safety rules, Stop / Resume"]
    B -->|"/camera, /map.png"| S
    S <--> BR["bridge.py<br/>ROS 2 link (or demo robot)"]
    BR -->|"/go2/input/manual, /go2/input/request"| G["Hardware gate<br/>(Go2-Jetson-Robot)<br/>0.2 m/s, 0.5 rad/s"]
    G --> D["go2_ros2_sdk driver"] -->|WebRTC| R["Unitree Go2"]
    BR <-->|"/go2_jetson/explore,<br/>/go2_jetson/exploration"| E["Explorer + Nav2"]
    E -->|"Nav2 velocity"| G
    BR <-->|"/task/command, /task/status"| P["Scene graph planner<br/>(lab server)"]
```

## Autonomous exploration

With **ZED camera**, **Build map** and **Navigation** ticked, Connect shows an
**Explore** button. Press **Resume**, then **Explore**: the robot maps the room by
itself with the explorer in Go2-Jetson-Robot. A status strip under the header shows
the phase, viewpoints, known floor area, elapsed time and how much of the walls and
furniture the camera has seen from close by. **Stop exploring** or **Stop** ends it.

![Exploration status strip while the robot takes closer looks (sample values)](docs/images/exploration.png)

The screenshot shows sample values injected into demo mode, not a real run.

## Jetson setup (Jazzy)

Use the sibling `Go2-Jetson-Robot` repository to configure the installed driver
and hardware control gate:

```bash
cd ~/Go2-Jetson-Robot
scripts/setup_dashboard.sh
scripts/start.sh dashboard
```

On your laptop: `ssh -N -L 8090:127.0.0.1:8090 jetson`, then open
http://localhost:8090. Enter the robot's current phone-hotspot IPv4 address.
The browser remembers the last entered address; change it when DHCP changes it.
No driver starts until Connect. Wait for telemetry and press Resume before use.

The Jetson uses the complete dashboard: all posture, trick, gait and acrobatics
panels, body tilt, obstacle avoidance, light/sound, custom commands, and the
mapping/Nav2 startup checkboxes. The original enclosure restrictions and
confirmations still apply. Blocked commands remain visible with their reasons.

The hardware gate reads this repository's `commands.py`, so the UI and robot
share the same action catalog instead of a second reduced allowlist. The gate
also enforces Stop, telemetry/command freshness, 0.2 m/s planar and 0.5 rad/s
turn limits, and the acrobatics unlock. Custom velocity requests use those same
limits and expiry. Stop cancels Nav2 goals; manual driving takes priority over
navigation. One browser owns control; everyone can Stop.

Build map makes the map from the ZED by default (`MAP_SOURCE=zed` in the hardware
repository; `lidar` uses slam_toolbox). Navigation starts the Jazzy-compatible Nav2
servers through the gate. Navigation needs a valid map and localization TF;
select Build map as well when making a new map. Startup/configuration checks
are separate from validating autonomous movement on the real robot.

The driver is launched through the hardware repository; no separate `ros2 launch`
is needed. Disconnect stops the owned driver. See the hardware repository's
[setup guide](https://github.com/Scene-Graph-Navigation-Dynamic-Sensing/Go2-Jetson-Robot/blob/main/docs/dashboard_setup.md)
for environment variables, tests and deployment details. Physical movement and
stopping still need robot validation; keep the Unitree remote available.

## Demo and standalone startup

`./run.sh --demo` previews simulated sensors without ROS. It shows the same full action panels. `python3 test_server.py` checks their original behavior;
`python3 test_managed.py` checks the full hardware profile using a simulated bridge.
`python3 test_commands.py` verifies the shared command policy.

The native launcher supports Jazzy or Humble and configurable `GO2_WS`,
`ROBOT_WS`, and `DASHBOARD_PYTHON`. It no longer requires distrobox/devbox.
Use `requirements.txt` in a separate environment for a new demo installation;
the Jetson setup reuses its existing dependencies.

Standalone real-robot use without `GO2_MANAGED_CONTROL=1` retains the original
ROS topics and controls described below. Use the hardware launcher on the Jetson.

## Robot address

- Robot hotspot (AP mode): `192.168.12.1`
- Wi-Fi (STA mode): the address shown in the Unitree app

Firmware 1.1.15 and newer may need a key: `export ROBOT_AES_KEY=...` in the private hardware `robot.env` file.

## Safety

- Space or Stop halts walking and blocks every command except Lie down and Go limp until
  you press Resume. The Jetson hardware gate also cancels Nav2 goals, so Resume does not
  restart the old goal. Standalone use without the gate only holds Nav2 back.
- Stop travels over Wi-Fi. It cannot work if the link is down, and may not interrupt a
  flip. Keep the remote control in hand.
- The robot stops if the page closes or its signal is lost for 0.4 seconds.
- `--host 0.0.0.0` lets a phone or tablet open the page. It has no password, so anyone on
  that network could drive the robot.

<img src="docs/images/phone.png" width="300" alt="Dashboard on a phone: Stop on top, then camera, lidar view and drive pad">

## Enclosure

`ENCLOSURE_ATTACHED = True` in `commands.py` blocks every action marked `harm` (red), also
as a custom command. Actions marked `caution` (amber) need a second press. To change a
rating, edit the `harm` or `caution` text of that action, then restart `./run.sh`.
The ratings are judgement, not tests with the real enclosure. The remote control and the
Unitree app are not covered: they can still start any of these moves.

![Action panels with the enclosure attached: risky moves striped red and crossed out, gentler ones amber](docs/images/enclosure-guard.png)

## Files

- `commands.py`: the buttons and their command numbers. Add your own here.
- `bridge.py`: ROS link, and the pretend robot.
- `server.py`: web server and safety rules.
- `static/`: the page.
- `dds.xml`: keeps ROS packets small. This PC lost UDP packets over about 4 KB on kernel
  7.3.7, which hid ROS nodes from each other.

To use `ros2` commands next to the dashboard, run `source ROS and the Go2 workspace, then:

```zsh
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export FASTRTPS_DEFAULT_PROFILES_FILE="$HOME/Go2 Robot Function/dds.xml"
```

The `dds.xml` profile above is optional laptop-specific tuning; the native launcher preserves host middleware settings.
