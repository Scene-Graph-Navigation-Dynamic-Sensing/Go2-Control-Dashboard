"""Runs, maps, camera mount and system load helpers; no ROS needed."""
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jetson

TEGRA = ("12-17-2026 16:02:34 RAM 2488/7421MB (lfb 42x4MB) CPU [100%@1344,14%@1344,19%@1344,"
         "14%@1344,47%@1344,54%@1344] GR3D_FREQ 28% soc0@50.906C cpu@51.968C tj@52.125C gpu@52.125C")


class StatsTests(unittest.TestCase):
    def test_tegrastats_line(self):
        s = jetson.parse_tegrastats(TEGRA)
        self.assertEqual((s["ram_used"], s["ram_total"], s["cpu_max"], s["gpu"], s["temp"]),
                         (2488, 7421, 100, 28, 52))
        self.assertEqual(s["cpu"], round((100 + 14 + 19 + 14 + 47 + 54) / 6))

    def test_wifi_signal(self):
        text = ("Inter-| sta-|   Quality        |\n face | tus | link level noise |\n"
                "wlP1p1s0: 0000   49.  -61.  -256        0      0      0      0      0        0\n")
        self.assertEqual(jetson.wifi_signal(text), -61)
        self.assertIsNone(jetson.wifi_signal("header\nheader\n"))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.runs, self.maps = root / "runs", root / "maps"
        for name in ("20261217_100000_lab1", "20261217_110000_lab1", "20261217_120000_kitchen"):
            (self.runs / name).mkdir(parents=True)
            (self.runs / name / "x.mcap").write_bytes(b"0" * 1000)
        (self.runs / "notes").mkdir()
        self.maps.mkdir()
        for ext in (".area", ".posegraph", ".data", ".pgm", ".yaml"):
            (self.maps / f"lab1{ext}").write_text("x")
        (self.maps / "half.posegraph").write_text("x")
        (self.maps / "nogrid.area").write_text("x")       # a ZED map without its grid is not usable
        self.env = patch.dict(os.environ, {"RUNS_DIR": str(self.runs), "MAPS_DIR": str(self.maps),
                                           "MAP_SOURCE": "zed", "DASHBOARD_ROBOT_ENV": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_lists_only_run_folders_and_maps(self):
        runs = jetson.list_runs()
        self.assertEqual([r["name"] for r in runs],
                         ["20261217_120000_kitchen", "20261217_110000_lab1", "20261217_100000_lab1"])
        self.assertEqual(runs[0]["bytes"], 1000)
        self.assertEqual([(m["name"], m["image"]) for m in jetson.list_maps()], [("lab1", True)])
        self.assertTrue(jetson.map_exists("lab1"))
        self.assertFalse(jetson.map_exists("nogrid"))
        self.assertFalse(jetson.map_exists("half"))
        self.assertFalse(jetson.map_exists("../lab1"))
        with patch.dict(os.environ, {"MAP_SOURCE": "lidar"}):
            self.assertEqual([m["name"] for m in jetson.list_maps()], ["half", "lab1"])
            self.assertTrue(jetson.map_exists("half"))

    def test_active_run_is_the_newest_with_that_name(self):
        self.assertEqual(jetson.active_run("lab1"), "20261217_110000_lab1")
        self.assertIsNone(jetson.active_run(""))

    def test_delete_run_refuses_active_and_bad_names(self):
        with self.assertRaises(jetson.Refused):
            jetson.delete_run("20261217_110000_lab1", active="20261217_110000_lab1")
        for bad in ("notes", "../maps", "20261217_110000_lab1/x.mcap", ""):
            with self.assertRaises(jetson.Refused):
                jetson.delete_run(bad)
        jetson.delete_run("20261217_100000_lab1")
        self.assertFalse((self.runs / "20261217_100000_lab1").exists())

    def test_delete_map_removes_its_files_only(self):
        with self.assertRaises(jetson.Refused):
            jetson.delete_map("lab1", in_use="lab1")
        jetson.delete_map("lab1")
        self.assertEqual(sorted(p.name for p in self.maps.iterdir()), ["half.posegraph", "nogrid.area"])
        with self.assertRaises(jetson.Refused):
            jetson.delete_map("lab1")


class MountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_file = Path(self.tmp.name) / "robot.env"
        self.env_file.write_text('ROBOT_IP=\n# ZED position\nZED_MOUNT="0.25 0.0 0.12 0.0 0.0 0.0"\nZED_MODEL=zed2\n')
        self.patch = patch.dict(os.environ, {"DASHBOARD_ROBOT_ENV": str(self.env_file)})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_read_and_write_keep_other_lines(self):
        self.assertEqual(jetson.read_mount(), [0.25, 0.0, 0.12, 0.0, 0.0, 0.0])
        jetson.write_mount([0.3, 0, 0.1, 0, 0.17, 0])
        text = self.env_file.read_text()
        self.assertIn('ZED_MOUNT="0.3 0 0.1 0 0.17 0"', text)
        self.assertIn("ZED_MODEL=zed2", text)
        self.assertIn("# ZED position", text)
        self.assertEqual(jetson.read_mount(), [0.3, 0.0, 0.1, 0.0, 0.17, 0.0])

    def test_map_source_from_robot_env(self):
        self.assertEqual(jetson.map_source(), "zed")
        self.env_file.write_text(self.env_file.read_text() + "MAP_SOURCE=lidar\n")
        self.assertEqual(jetson.map_source(), "lidar")
        self.assertEqual(jetson.read_env("ZED_MODEL"), "zed2")

    def test_bad_values_are_refused(self):
        for bad in ([0, 0, 0], [0, 0, 0, 0, 0, "x"], [2, 0, 0, 0, 0, 0], [0, 0, 0, 0, 4, 0],
                    [0, 0, 0, 0, math.nan, 0], None, [True, 0, 0, 0, 0, 0]):
            with self.assertRaises(jetson.Refused, msg=bad):
                jetson.write_mount(bad)
        self.assertIn('ZED_MOUNT="0.25 0.0 0.12 0.0 0.0 0.0"', self.env_file.read_text())


if __name__ == "__main__":
    unittest.main()
