"""Full command catalog remains usable with the original enclosure restrictions."""
import unittest
from unittest.mock import patch

import commands as c


class CommandPolicyTests(unittest.TestCase):
    def allowed(self, api, payload=None, *, topic=c.SPORT, enabled=True, unlocked=False):
        return c.request_allowed(topic, api, payload, enabled=enabled, unlocked=unlocked)

    def test_original_actions_respect_enclosure(self):
        for action in c.ACTIONS.values():
            payload = {'data': True} if action.get('kind') == 'switch' else None
            with self.subTest(action=action['id']):
                self.assertEqual(self.allowed(action['api'], payload), not bool(action.get('harm')))
        self.assertTrue(self.allowed(2044, {'data': False}))

    def test_unlock_required_without_enclosure(self):
        with patch.object(c, 'ENCLOSURE_ATTACHED', False):
            self.assertFalse(self.allowed(2043))
            self.assertTrue(self.allowed(2043, unlocked=True))
            self.assertFalse(self.allowed(1008, {'x': 2}))
            self.assertTrue(self.allowed(1008, {'x': 2}, unlocked=True))

    def test_body_pace_avoidance_and_stopped_actions(self):
        self.assertTrue(self.allowed(1007, {'x': 0, 'y': 0.2, 'z': 0}))
        self.assertFalse(self.allowed(1007, {'x': 4, 'y': 0, 'z': 0}))
        self.assertTrue(self.allowed(1015, {'data': -1}))
        self.assertFalse(self.allowed(1015, {'data': True}))
        self.assertTrue(self.allowed(1001, {'enable': True}, topic=c.AVOID))
        self.assertTrue(self.allowed(1003, {'x': 0.2, 'y': 0, 'yaw': 0}, topic=c.AVOID))
        self.assertFalse(self.allowed(1003, {'x': float('nan')}, topic=c.AVOID))
        self.assertFalse(self.allowed(1003, {'x': 1}, topic=c.AVOID, enabled=False))
        self.assertTrue(self.allowed(1003, {'x': 0}, topic=c.AVOID, enabled=False))
        self.assertTrue(self.allowed(1005, enabled=False))
        self.assertTrue(self.allowed(1001, enabled=False))
        self.assertFalse(self.allowed(1004, enabled=False))


if __name__ == '__main__':
    unittest.main()
