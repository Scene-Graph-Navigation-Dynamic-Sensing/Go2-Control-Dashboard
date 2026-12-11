# Go2 dashboard

Controls the Go2 from a browser, through the `go2_ros2_sdk` driver in `~/go2_ws`.

![Dashboard on a laptop: camera, lidar view from above, drive pad and action panels](docs/images/dashboard.png)

Screenshots come from demo mode (`./run.sh --demo`), so the camera and room are simulated.

## Start

1. Join the robot's network and close the Unitree phone app.
2. Run `./run.sh`. It enters `devbox` by itself.
3. Open http://localhost:8090, check the robot address, and press Connect.

`./run.sh --demo` runs a pretend robot. `python3 test_server.py` runs the safety checks.

If you already started the driver with `ros2 launch`, the dashboard uses that one.
The driver needs its teleop part (on by default), because driving goes through `twist_mux`.

## Robot address

- Robot hotspot (AP mode): `192.168.12.1`
- Wi-Fi (STA mode): the address shown in the Unitree app

Firmware 1.1.15 and newer may need a key: `export ROBOT_AES_KEY=...` before `./run.sh`,
inside devbox.

## Safety

- Space or Stop halts walking and blocks every command except Lie down and Go limp until
  you press Resume. It also holds back Nav2, but does not cancel the Nav2 goal: the robot
  may continue to that goal after Resume.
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

To use `ros2` commands next to the dashboard, run `go2env` in devbox, then:

```zsh
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export FASTRTPS_DEFAULT_PROFILES_FILE="$HOME/Go2 Robot Function/dds.xml"
```
