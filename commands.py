"""Every command the dashboard can send. Edit this file to add or remove buttons.

IDs come from Unitree's sport API (unitree_sdk2, sport_api.hpp). IDs of 1061-1063
and 2041 upward exist only on firmware 1.1.7 and newer.
"""

SPORT = "rt/api/sport/request"
AVOID = "rt/api/obstacles_avoid/request"
VUI = "rt/api/vui/request"

# True while the enclosure is mounted on the robot's back. Actions with "harm" are then
# refused. Set it to False only after taking the enclosure off, then restart ./run.sh.
ENCLOSURE_ATTACHED = True

BALANCE_STAND = 1002
STOP_MOVE = 1003

# kind: "once" plays and ends, "switch" has Start and End, "hold" needs a long press.
# harm: why it can damage the enclosure. Shown in red and blocked.
# caution: a lesser risk to the enclosure. Shown in amber and needs a second press.
# then: (delay in seconds, api id) sent afterwards.
GROUPS = [
    {
        "title": "Posture",
        "actions": [
            {"id": "stand_up", "label": "Stand up", "api": 1004, "then": (1.5, BALANCE_STAND)},
            {"id": "lie_down", "label": "Lie down", "api": 1005, "when_stopped": True},
            {"id": "balance", "label": "Ready to walk", "api": BALANCE_STAND},
            {"id": "sit", "label": "Sit", "api": 1009,
             "caution": "Tilts the back steeply. Check the enclosure is fastened."},
            {"id": "rise", "label": "Rise from sit", "api": 1010},
            {"id": "recover", "label": "Recover from fall", "api": 1006,
             "caution": "If the robot is on its side or back, it rolls over the enclosure. Lift it upright by hand instead."},
            {"id": "limp", "label": "Go limp", "api": 1001, "kind": "hold", "when_stopped": True,
             "caution": "The robot drops if it is standing. Lie down first."},
        ],
    },
    {
        "title": "Tricks",
        "actions": [
            {"id": "hello", "label": "Wave hello", "api": 1016,
             "caution": "Sits back and tilts. Check the enclosure is fastened."},
            {"id": "stretch", "label": "Stretch", "api": 1017,
             "caution": "Tilts the back. Check the enclosure is fastened."},
            {"id": "happy", "label": "Happy", "api": 1020,
             "caution": "Shakes the body. Check the enclosure is fastened."},
            {"id": "heart", "label": "Finger heart", "api": 1036,
             "harm": "Rears up on the hind legs. The enclosure can tip the robot over backwards."},
            {"id": "greet", "label": "New Year greeting", "api": 1029,
             "harm": "Rears up on the hind legs. The enclosure can tip the robot over backwards."},
            {"id": "dance1", "label": "Dance 1", "api": 1022,
             "harm": "Fast shaking and tilting can loosen the enclosure or tip the robot."},
            {"id": "dance2", "label": "Dance 2", "api": 1023,
             "harm": "Fast shaking and tilting can loosen the enclosure or tip the robot."},
            {"id": "pose", "label": "Pose", "api": 1028, "kind": "switch",
             "caution": "Tilts the body. Check the enclosure is fastened."},
        ],
    },
    {
        "title": "Walking style",
        "actions": [
            {"id": "static_walk", "label": "Slow walk", "api": 1061},
            {"id": "trot", "label": "Trot run", "api": 1062,
             "caution": "Faster gait shakes the enclosure more."},
            {"id": "economic", "label": "Battery saver", "api": 1063},
            {"id": "free_walk", "label": "Agile walk", "api": 2045,
             "caution": "Agile gait shakes the enclosure more."},
            {"id": "classic", "label": "Classic walk", "api": 2049, "kind": "switch"},
            {"id": "cross", "label": "Cross step", "api": 2051, "kind": "switch"},
        ],
    },
    {
        "title": "Acrobatics",
        "locked": True,
        "actions": [
            {"id": "jump", "label": "Jump forward", "api": 1031,
             "harm": "Hard landing shakes the enclosure and its mounts."},
            {"id": "pounce", "label": "Pounce", "api": 1032,
             "harm": "Rears up and lands hard. The enclosure can tip the robot."},
            {"id": "front_flip", "label": "Front flip", "api": 1030,
             "harm": "Turns the robot upside down. The enclosure can hit the floor."},
            {"id": "left_flip", "label": "Left flip", "api": 2041,
             "harm": "Turns the robot upside down. The enclosure can hit the floor."},
            {"id": "back_flip", "label": "Back flip", "api": 2043,
             "harm": "Turns the robot upside down. The enclosure can hit the floor."},
            {"id": "handstand", "label": "Handstand", "api": 2044, "kind": "switch",
             "harm": "Tips the robot onto its front legs. A fall lands on the enclosure."},
            {"id": "upright", "label": "Walk upright", "api": 2050, "kind": "switch",
             "harm": "Stands the robot on its hind legs. A fall lands on the enclosure."},
            {"id": "bound", "label": "Bound", "api": 2046, "kind": "switch",
             "harm": "Repeated hard landings shake the enclosure and its mounts."},
            {"id": "free_jump", "label": "Jumping gait", "api": 2047, "kind": "switch",
             "harm": "Repeated hard landings shake the enclosure and its mounts."},
        ],
    },
]

ACTIONS = {
    a["id"]: {**a, "locked": g.get("locked", False)} for g in GROUPS for a in g["actions"]
}


def blocked(action):
    """Why this action may not start now, or None."""
    return action.get("harm") if ENCLOSURE_ATTACHED else None


def custom_motion_ok(api):
    """With the enclosure on, a custom motion must be a known harmless one.

    Stop and the "get" requests are fine. Older IDs for flips and similar are not listed.
    """
    if not ENCLOSURE_ATTACHED:
        return True
    return api in {STOP_MOVE, 1026, 1034, 2055} or any(
        a["api"] == api and not a.get("harm") and not a.get("caution") for a in ACTIONS.values())


# Topics the "Custom command" box may use.
CUSTOM_TOPICS = {"Motion": SPORT, "Obstacle avoidance": AVOID, "Light and volume": VUI}

LIGHT_COLORS = ["white", "red", "yellow", "blue", "green", "cyan", "purple"]


def request_allowed(topic, api, parameter, *, enabled, unlocked=False):
    """Shared dashboard/gate rules for the complete original command catalog.

    `parameter` is decoded JSON. Physical velocity caps and expiry are enforced
    separately by the hardware gate, including custom movement requests.
    """
    import math

    if isinstance(api, bool) or not isinstance(api, int) or not 1000 <= api <= 9999:
        return False
    if topic == SPORT and api == STOP_MOVE:
        return parameter is None or parameter == {}
    if topic == VUI:
        return True  # Original light/sound and custom VUI controls.
    if topic == AVOID:
        if api == 1003:
            if not isinstance(parameter, dict) or set(parameter) - {"x", "y", "yaw", "mode"}:
                return False
            values = [parameter.get(k, 0) for k in ("x", "y", "yaw")]
            valid = all(not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)
                        for v in values)
            return valid and parameter.get("mode", 0) == 0 and (enabled or not any(values))
        if not enabled or not isinstance(parameter, dict):
            return False
        key = {1001: "enable", 1004: "is_remote_commands_from_api"}.get(api)
        return key is not None and set(parameter) == {key} and isinstance(parameter[key], bool)
    if topic != SPORT:
        return False
    if api == 1007:  # Body tilt sliders.
        return enabled and isinstance(parameter, dict) and set(parameter) == {"x", "y", "z"} and all(
            not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and abs(v) <= 0.5
            for v in parameter.values())
    if api == 1015:
        return enabled and isinstance(parameter, dict) and set(parameter) == {"data"} and type(parameter["data"]) is int and parameter["data"] in (-1, 0, 1)
    action = next((a for a in ACTIONS.values() if a["api"] == api), None)
    if action is not None:
        off = action.get("kind") == "switch" and parameter == {"data": False}
        if not enabled and not action.get("when_stopped", False):
            return False
        if (blocked(action) or (action["locked"] and not unlocked)) and not off:
            return False
        if action.get("kind") == "switch":
            return isinstance(parameter, dict) and set(parameter) == {"data"} and type(parameter["data"]) is bool
        return parameter is None or parameter == {}
    if api in (1026, 1034, 2055):
        return enabled
    return enabled and not ENCLOSURE_ATTACHED and unlocked
