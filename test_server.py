"""Safety checks with the pretend robot. Run: python3 test_server.py"""
import asyncio
import json
import time

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

import commands as c
from bridge import DemoBridge
from server import make_app

STOP = (c.SPORT, c.STOP_MOVE, None)


async def main():
    bridge = DemoBridge()
    app = make_app(bridge, demo=True)
    client = TestClient(TestServer(app))
    await client.start_server()
    dash = app["dash"]
    c.ENCLOSURE_ATTACHED = False  # first the rules without the enclosure
    ws = await client.ws_connect("/ws")
    await asyncio.sleep(0.3)

    async def say(**m):
        """Send one message; return the refusal text, if any."""
        bridge.sent.clear()
        await ws.send_str(json.dumps(m))
        end = time.monotonic() + 0.25
        refused = None
        while (left := end - time.monotonic()) > 0:
            try:
                reply = await ws.receive_json(timeout=left)
            except asyncio.TimeoutError:
                break
            if reply["type"] == "refused":
                refused = reply["text"]
        return refused

    assert await say(type="drive", x=5, y=0, yaw=0, speed=9) is None
    moves = [s for s in bridge.sent if s[0] == "twist"]
    assert moves and all(m == ("twist", 1.0, 0.0, 0.0) for m in moves), moves
    print("ok  speed is capped")

    bridge.sent.clear()
    await asyncio.sleep(0.8)
    assert STOP in bridge.sent and dash.drive is None
    print("ok  lost drive signal stops the robot")

    assert await say(type="drive", x=float("nan")) and dash.drive is None
    assert await say(type="drive", x="1") and dash.drive is None
    print("ok  bad numbers are refused")

    assert "Unlock" in await say(type="action", id="back_flip") and not bridge.sent
    assert "Unlock" in await say(type="custom", topic="Motion", api=2043) and not bridge.sent
    await say(type="unlock", on=True)
    assert await say(type="action", id="back_flip") is None
    assert (c.SPORT, 2043, None) in bridge.sent
    print("ok  acrobatics need unlocking")

    await say(type="action", id="stand_up")
    await say(type="stop")
    assert STOP in bridge.sent and ("twist", 0, 0, 0) in bridge.sent
    assert not dash.unlocked()
    assert "Resume" in await say(type="action", id="hello")
    assert "Resume" in await say(type="drive", x=1)
    bridge.sent.clear()
    await asyncio.sleep(1.6)
    assert (c.SPORT, c.BALANCE_STAND, None) not in bridge.sent
    assert await say(type="action", id="lie_down") is None
    await say(type="resume")
    print("ok  Stop latches, cancels follow-ups and locks acrobatics")

    assert await say(type="avoid", on=True) is None
    assert dash.avoid and (c.AVOID, 1001, {"enable": True}) in bridge.sent
    await say(type="drive", x=1)
    await say(type="drive", x=0)
    assert (c.AVOID, 1003, {"x": 0, "y": 0, "yaw": 0, "mode": 0}) in bridge.sent
    print("ok  stopping also works with obstacle avoidance on")

    c.ENCLOSURE_ATTACHED = True
    await asyncio.sleep(0.6)
    harmful = [a for a in c.ACTIONS.values() if a.get("harm")]
    assert len(harmful) == 13
    dash.unlocked_until = time.monotonic() + 60  # even an open lock must not help
    for a in harmful:
        assert "enclosure" in await say(type="action", id=a["id"]), a["id"]
        assert "enclosure" in await say(type="custom", topic="Motion", api=a["api"]), a["id"]
        assert not bridge.sent, a["id"]
    for old_id in (1021, 1042, 1043, 1044, 1301, 1304, 1305, 1007, 1008):
        assert "enclosure" in await say(type="custom", topic="Motion", api=old_id)
    assert await say(type="action", id="handstand", on=False) is None
    assert (c.SPORT, 2044, {"data": False}) in bridge.sent
    assert await say(type="action", id="stand_up") is None
    assert "enclosure" in await say(type="unlock", on=True)
    print("ok  harmful actions are blocked while the enclosure is attached")

    await say(type="drive", x=1)
    bridge.sent.clear()
    await ws.close()
    await asyncio.sleep(0.2)
    assert STOP in bridge.sent and dash.drive is None
    print("ok  closing the page stops the robot")

    for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}):
        try:
            await client.ws_connect("/ws", headers=headers)
            raise AssertionError("other site was let in")
        except WSServerHandshakeError as e:
            assert e.status == 403
    print("ok  other websites are refused")

    bridge.last_data = 0
    bridge.live = lambda: False
    ws = await client.ws_connect("/ws")
    assert "not connected" in await say(type="action", id="hello")
    print("ok  commands are refused without a robot")
    await ws.close()
    await client.close()

asyncio.run(main())
