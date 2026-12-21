"""Unit tests for NuraLink JSON configuration manager and default presets."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from nuralink.config import ConfigManager  # noqa: E402
from nuralink.core.models import ConnectionProfile  # noqa: E402


class TestConfigManager(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_file = Path(self.tmp.name) / "config.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_defaults_and_presets(self) -> None:
        mgr = ConfigManager(self.cfg_file)
        active = mgr.config.active_profile()
        self.assertEqual(active.name, "USB Nura")
        self.assertEqual(active.host, "172.16.42.1")
        self.assertEqual(active.user, "user")

        # 5 out-of-the-box sync presets, all disabled by default
        self.assertEqual(len(mgr.config.sync_rules), 5)
        self.assertTrue(all(not r.enabled for r in mgr.config.sync_rules))
        self.assertTrue(all(not r.delete_extraneous for r in mgr.config.sync_rules))

        # Built-in macros present
        titles = {m.title for m in mgr.config.macros}
        self.assertIn("Restart Phosh", titles)
        self.assertIn("Dump Suspend Stats", titles)
        self.assertIn("Check Kernel Errors", titles)

    def test_save_and_reload(self) -> None:
        mgr = ConfigManager(self.cfg_file)
        mgr.config.profiles.append(
            ConnectionProfile(id="lab", name="Lab Wi-Fi", host="10.0.0.42", user="user", port=2222)
        )
        mgr.config.active_profile_id = "lab"
        mgr.config.sync_rules[0].enabled = True
        mgr.save()

        mgr2 = ConfigManager(self.cfg_file)
        self.assertEqual(mgr2.config.active_profile().host, "10.0.0.42")
        self.assertEqual(mgr2.config.active_profile().port, 2222)
        self.assertTrue(mgr2.config.sync_rules[0].enabled)

    def test_corrupt_json_falls_back_gracefully(self) -> None:
        self.cfg_file.write_text("{not-valid-json", encoding="utf-8")
        mgr = ConfigManager(self.cfg_file)
        self.assertEqual(mgr.config.active_profile().host, "172.16.42.1")


    def test_ui_font_scale_clamping_and_persistence(self) -> None:
        mgr = ConfigManager(self.cfg_file)
        self.assertEqual(mgr.config.ui_font_scale, 100)
        mgr.config.ui_font_scale = 125
        mgr.save()
        mgr2 = ConfigManager(self.cfg_file)
        self.assertEqual(mgr2.config.ui_font_scale, 125)

    def test_migrates_kernel_errors_macro_to_sudo(self) -> None:
        import json
        old_cfg = {
            "active_profile_id": "usb-nura",
            "macros": [
                {
                    "id": "macro-kernel-errors",
                    "title": "Check Kernel Errors",
                    "command": "dmesg -l err,crit,alert,emerg -T | tail -n 50",
                    "use_sudo": False,
                    "description": "old default",
                }
            ],
        }
        self.cfg_file.write_text(json.dumps(old_cfg), encoding="utf-8")
        mgr = ConfigManager(self.cfg_file)
        self.assertTrue(mgr.config.macros[0].use_sudo)

if __name__ == "__main__":
    unittest.main()
