#!/usr/bin/env bash
# Native ROS startup. Demo mode needs no ROS installation.
set -eo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
case " $* " in *" --demo "*) exec "${DASHBOARD_PYTHON:-python3}" "$here/server.py" "$@" ;; esac
if [[ -z "${ROS_DISTRO:-}" ]]; then
  for distro in jazzy humble; do
    if [[ -f "/opt/ros/$distro/setup.bash" ]]; then
      source "/opt/ros/$distro/setup.bash"
      break
    fi
  done
fi
[[ -n "${ROS_DISTRO:-}" ]] || { echo 'ROS 2 not found; use --demo or source ROS first.' >&2; exit 1; }
workspace="${GO2_WS:-$HOME/ros2_ws}"
[[ -f "$workspace/install/setup.bash" ]] || { echo "Missing Go2 workspace: $workspace" >&2; exit 1; }
source "$workspace/install/setup.bash"
if [[ -n "${ROBOT_WS:-}" && -f "$ROBOT_WS/install/setup.bash" ]]; then
  source "$ROBOT_WS/install/setup.bash"
fi
export CONN_TYPE=webrtc
exec "${DASHBOARD_PYTHON:-python3}" "$here/server.py" "$@"
