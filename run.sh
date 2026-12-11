#!/usr/bin/env bash
# Start the Go2 dashboard. Run it from the normal terminal or from devbox.
#   ./run.sh          real robot
#   ./run.sh --demo   pretend robot
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"

case " $* " in *" --demo "*) exec python3 "$here/server.py" "$@" ;; esac

if [[ ! -d /opt/ros/humble ]]; then
  exec distrobox enter devbox -- "$here/run.sh" "$@"
fi

source /opt/ros/humble/setup.bash
source "$HOME/go2_ws/install/setup.bash"
export PYTHONPATH="$HOME/go2_ws/.venv/lib/python3.10/site-packages:$PYTHONPATH"
export CONN_TYPE=webrtc
unset ROS_LOCALHOST_ONLY CYCLONEDDS_URI
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export FASTRTPS_DEFAULT_PROFILES_FILE="$here/dds.xml"
exec /usr/bin/python3 "$here/server.py" "$@"
