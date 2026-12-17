"""Verify ROS image encodings/row padding without importing ROS."""
from types import SimpleNamespace
import unittest

import cv2
import numpy as np
from bridge import Bridge, RosBridge


class ImageTests(unittest.TestCase):
    def test_ros_encodings_and_padded_rows(self):
        for encoding, pixel in [('rgb8', [255, 0, 0]), ('bgr8', [0, 0, 255]),
                                ('rgba8', [255, 0, 0, 255]), ('bgra8', [0, 0, 255, 255])]:
            with self.subTest(encoding=encoding):
                bridge = RosBridge.__new__(RosBridge)
                Bridge.__init__(bridge)
                bridge.viewers, bridge._last_frame = 1, 0
                row = bytes(pixel * 8 + [0] * 4)
                msg = SimpleNamespace(encoding=encoding, width=8, height=8,
                                      step=len(row), data=row * 8)
                bridge._on_image(msg)
                self.assertEqual(bridge.jpeg_seq, 1)
                decoded = cv2.imdecode(np.frombuffer(bridge.jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
                np.testing.assert_allclose(decoded[0, 0], [0, 0, 255], atol=3)

    def test_sensor_presence_does_not_require_a_viewer(self):
        bridge = RosBridge.__new__(RosBridge)
        Bridge.__init__(bridge)
        bridge._last_frame = 0
        bridge._on_image(SimpleNamespace(encoding='rgb8'))
        self.assertGreater(bridge.camera_at, 0)
        self.assertIsNone(bridge.jpeg)


if __name__ == '__main__':
    unittest.main()
