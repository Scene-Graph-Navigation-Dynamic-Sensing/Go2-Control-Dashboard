"""Hardware-profile tests with simulated telemetry; no ROS or robot driver."""
import asyncio
import math
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer
from bridge import DemoBridge
from server import make_app, Driver


class ManagedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bridge = DemoBridge()
        self.bridge.managed = True
        self.bridge.control = {'enabled': False}
        async def set_enabled(enabled):
            self.bridge.control['enabled'] = enabled
            return True
        self.bridge.set_enabled = set_enabled
        self.app = make_app(self.bridge, demo=True)
        self.dash = self.app['dash']
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.ws = await self.client.ws_connect('/ws')
        self.setup = await self.ws.receive_json()
        await asyncio.sleep(0.15)

    async def asyncTearDown(self):
        await self.client.close()

    async def test_gate_resume_ownership_and_anyone_stop(self):
        self.assertTrue(self.dash.stopped)
        owner, viewer = object(), object()
        from server import Refused
        with self.assertRaises(Refused):
            await self.dash.handle(owner, {'type': 'drive', 'x': 1})
        await self.dash.handle(owner, {'type': 'resume'})
        await self.dash.handle(owner, {'type': 'drive', 'x': 1, 'y': 1, 'speed': 8, 'turn': 8})
        self.assertLessEqual(math.hypot(*self.dash.drive[:2]), 0.200001)
        with self.assertRaises(Refused):
            await self.dash.handle(viewer, {'type': 'action', 'id': 'stand_up'})
        await self.dash.handle(viewer, {'type': 'stop'})
        self.assertTrue(self.dash.stopped)
        self.assertFalse(self.bridge.control['enabled'])
        self.assertIsNone(self.dash.drive)

    async def test_signal_gaps_do_not_stop(self):
        owner = object()
        await self.dash.handle(owner, {'type': 'resume'})
        self.dash.owner_at = time.monotonic() - 3          # browser heartbeat gap
        await self.dash.handle(owner, {'type': 'drive', 'x': 0.1})
        self.dash.drive_at = time.monotonic() - 1          # drive messages gap
        await asyncio.sleep(0.25)
        self.assertFalse(self.dash.stopped)
        self.assertIs(self.dash.owner, owner)
        self.assertTrue(self.bridge.control['enabled'])
        self.assertIsNone(self.dash.drive)                 # halted, ready for the next command

    async def test_closing_the_page_still_stops(self):
        await self.ws.send_json({'type': 'resume'})
        await asyncio.sleep(0.2)
        self.assertFalse(self.dash.stopped)
        await self.ws.close()
        await asyncio.sleep(0.3)
        self.assertTrue(self.dash.stopped)
        self.assertFalse(self.bridge.control['enabled'])

    async def test_explore_needs_navigation_and_stop_ends_it(self):
        from server import Refused
        owner = object()
        with self.assertRaisesRegex(Refused, 'Navigation'):
            await self.dash.handle(owner, {'type': 'explore', 'action': 'start'})
        sent = []
        self.bridge.explore = lambda cmd: sent.append(cmd) or True
        self.bridge.navigation_ready = lambda: True
        self.dash.driver.nav = True
        with patch.object(self.dash.driver, 'running', lambda: True):
            await self.dash.handle(owner, {'type': 'explore', 'action': 'start'})
        self.assertEqual(sent, ['start'])
        self.assertFalse(self.dash.stopped)            # starting also resumed
        self.bridge._exploration = {'state': 'exploring', 'message': 'x'}
        self.assertEqual(self.dash.state()['exploration']['state'], 'exploring')
        await self.dash.handle(object(), {'type': 'stop'})
        self.assertEqual(sent, ['start', 'stop'])
        self.assertTrue(self.dash.stopped)

    async def test_save_map_needs_jetson_setup_and_mapping(self):
        from server import Refused
        owner = object()
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('DASHBOARD_SAVE_MAP_SCRIPT', None)
            with self.assertRaises(Refused):
                await self.dash.handle(owner, {'type': 'save_map'})
        with patch.dict('os.environ', {'DASHBOARD_SAVE_MAP_SCRIPT': '/robot/scripts/save_map.sh'}):
            with self.assertRaisesRegex(Refused, 'Build map'):
                await self.dash.handle(owner, {'type': 'save_map'})

    async def test_goal_needs_navigation(self):
        from server import Refused
        owner = object()
        with self.assertRaisesRegex(Refused, 'Navigation'):
            await self.dash.handle(owner, {'type': 'goal', 'x': 1, 'y': 2, 'yaw': 0})
        with self.assertRaisesRegex(Refused, 'No goal'):
            await self.dash.handle(owner, {'type': 'cancel_goal'})

    async def test_state_carries_map_goal_and_health(self):
        state = self.dash.state()
        for key in ('map', 'pose', 'path', 'goal', 'nav', 'nav_ready', 'localize', 'health'):
            self.assertIn(key, state)
        self.assertIn('rates', state['health'])

    async def test_task_needs_planner_and_text(self):
        import json
        from server import Refused
        owner = object()
        with self.assertRaisesRegex(Refused, 'planner'):
            await self.dash.handle(owner, {'type': 'task', 'text': 'find the vase'})
        self.bridge._on_task_status(json.dumps({'state': 'idle', 'planner': 'test'}))
        self.assertTrue(self.bridge.planner_online())
        for bad in ('', '   ', 'x' * 201):
            with self.assertRaises(Refused):
                await self.dash.handle(owner, {'type': 'task', 'text': bad})
        sent = []
        self.bridge.send_task = lambda payload: sent.append(payload) or True
        await self.dash.handle(owner, {'type': 'task', 'text': '  find   the vase '})
        self.assertEqual((sent[0]['id'], sent[0]['text']), (1, 'find the vase'))
        self.bridge._on_task_status(json.dumps({'id': 1, 'state': 'walking', 'text': 'to table_0'}))
        self.bridge._on_task_status('not json')
        log = self.dash.state()['task']['log']
        self.assertEqual([(e['id'], e['state']) for e in log], [(1, 'walking')])

    async def test_disconnect_latches_stop(self):
        owner = self.dash.clients[0]
        await self.dash.handle(owner, {'type': 'resume'})
        await self.dash.handle(owner, {'type': 'drive', 'x': 1})
        await self.ws.close()
        await asyncio.sleep(0.15)
        self.assertTrue(self.dash.stopped)
        self.assertFalse(self.bridge.control['enabled'])
        self.assertIsNone(self.dash.drive)

    async def test_full_controls_use_original_enclosure_rules(self):
        import commands as c
        from server import Refused
        owner = object()
        await self.dash.handle(owner, {'type': 'resume'})
        for action in c.ACTIONS.values():
            message = {'type': 'action', 'id': action['id']}
            if action.get('harm'):
                with self.assertRaises(Refused):
                    await self.dash.handle(owner, message)
            else:
                await self.dash.handle(owner, message)
        for message in ({'type': 'tilt', 'pitch': 0.2},
                        {'type': 'speed_level', 'value': -1},
                        {'type': 'avoid', 'on': True},
                        {'type': 'custom', 'topic': 'Light and volume', 'api': 1005,
                         'parameter': '{"brightness":2}'}):
            await self.dash.handle(owner, message)
        await asyncio.sleep(0)
        self.assertTrue(self.dash.avoid)
        self.assertTrue(any(request[0] == c.SPORT and request[1] == 1007
                            for request in self.bridge.sent))
        with self.assertRaises(Refused):
            await self.dash.handle(owner, {'type': 'custom', 'topic': 'Motion', 'api': 2043})
        with self.assertRaises(Refused):
            await self.dash.handle(owner, {'type': 'unlock', 'on': True})

    async def test_health_and_setup(self):
        self.assertTrue(self.setup['managed'])
        self.assertEqual(self.setup['max_linear'], 0.2)
        response = await self.client.get('/')
        self.assertEqual(response.status, 200)
        self.assertIn('Current hotspot IP', await response.text())


class DriverTests(unittest.IsolatedAsyncioTestCase):
    async def test_managed_driver_uses_runtime_ip_without_shell(self):
        process = AsyncMock()
        process.stdout.readline.return_value = b''
        process.wait.return_value = 0
        with patch.dict('os.environ', {'DASHBOARD_DRIVER_SCRIPT': '/robot/scripts/dashboard_driver.sh'}):
            with patch('asyncio.create_subprocess_exec', return_value=process) as launch:
                driver = Driver(lambda *args: None)
                await driver.start('192.168.55.77', True, True)
                self.assertEqual(launch.call_args.args,
                                 ('/robot/scripts/dashboard_driver.sh', '192.168.55.77',
                                  'slam=true', 'nav2=true', 'zed=false', 'record=', 'map='))
                self.assertTrue(launch.call_args.kwargs['start_new_session'])
                await asyncio.sleep(0)

    async def test_managed_driver_passes_camera_and_run_name(self):
        process = AsyncMock()
        process.stdout.readline.return_value = b''
        process.wait.return_value = 0
        with patch.dict('os.environ', {'DASHBOARD_DRIVER_SCRIPT': '/robot/scripts/dashboard_driver.sh'}):
            with patch('asyncio.create_subprocess_exec', return_value=process) as launch:
                driver = Driver(lambda *args: None)
                await driver.start('192.168.55.77', False, True, True, 'lab1', 'office')
                self.assertEqual(launch.call_args.args,
                                 ('/robot/scripts/dashboard_driver.sh', '192.168.55.77',
                                  'slam=false', 'nav2=true', 'zed=true', 'record=lab1', 'map=office'))
                self.assertEqual((driver.slam, driver.nav, driver.record, driver.localize),
                                 (False, True, 'lab1', 'office'))
                await asyncio.sleep(0)


if __name__ == '__main__':
    unittest.main()
