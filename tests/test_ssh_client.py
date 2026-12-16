"""Unit tests for SSHClient, ControlMaster args, mmcli SMS escaping, and mock SSH transport."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from nuralink.core.models import ConnectionProfile  # noqa: E402
from nuralink.core.remote_bridge import RemoteBridge  # noqa: E402
from nuralink.core.ssh_client import (  # noqa: E402
    SSHClient,
    build_mmcli_sms_args,
    build_ssh_base_args,
    escape_mmcli_value,
    quote_remote_arg,
)


class MockSSHTransport:
    """In-memory mock subprocess.run transport simulating OpenSSH + remote agent."""

    def __init__(self, agent_path: Path) -> None:
        self.agent_path = agent_path
        self.agent_hash = hashlib.sha256(agent_path.read_bytes()).hexdigest()
        self.remote_hash = "MISSING"
        self.calls: list[list[str]] = []
        self.stdins: list[bytes | None] = []

    def __call__(self, cmd: list[str], *, input=None, capture_output=True, timeout=None, check=False):
        self.calls.append(list(cmd))
        self.stdins.append(input)

        # ControlMaster exit
        if "-O" in cmd and "exit" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        remote_str = cmd[-1] if cmd else ""
        if remote_str == "printf ok":
            return subprocess.CompletedProcess(cmd, 0, b"ok", b"")

        if "sha256sum ~/.local/share/nuralink/agent.py" in remote_str and "cat >" not in remote_str:
            return subprocess.CompletedProcess(cmd, 0, (self.remote_hash + "\n").encode(), b"")

        if "cat > ~/.local/share/nuralink/agent.py.tmp" in remote_str:
            assert input is not None
            self.remote_hash = hashlib.sha256(input).hexdigest()
            return subprocess.CompletedProcess(cmd, 0, (self.remote_hash + "\n").encode(), b"")

        if "sudo -S -p ''" in remote_str:
            return subprocess.CompletedProcess(cmd, 0, b"sudo-ok\n", b"")

        if "python3 ~/.local/share/nuralink/agent.py" in remote_str:
            subcmd = remote_str.split("agent.py", 1)[1].strip().strip("'")
            payload = json.loads(input.decode("utf-8")) if input else {}
            resp = self._handle_agent(subcmd, payload)
            return subprocess.CompletedProcess(cmd, 0, (json.dumps(resp) + "\n").encode("utf-8"), b"")

        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    def _handle_agent(self, subcmd: str, payload: dict[str, Any]) -> dict[str, Any]:
        if subcmd == "telemetry":
            return {"ok": True, "data": {"hostname": "nura-montana", "battery": {"present": True, "capacity": 84}}}
        if subcmd == "contacts_list":
            return {
                "ok": True,
                "data": {
                    "eds_write_available": True,
                    "source": "eds",
                    "contacts": [
                        {
                            "uid": "c1",
                            "full_name": "Karim",
                            "phones": [{"number": "+213550112233", "label": "CELL"}],
                            "emails": [],
                            "note": "",
                        }
                    ],
                },
            }
        if subcmd == "calls_list":
            return {
                "ok": True,
                "data": {
                    "calls": [
                        {"id": 7, "target": "0550112233", "direction": "incoming", "timestamp": "2026-12-16 05:00:00", "duration": 42}
                    ]
                },
            }
        if subcmd == "sms_send":
            return {"ok": True, "data": {"sent": True, "number": payload.get("number"), "sms_path": "/org/freedesktop/ModemManager1/SMS/5"}}
        return {"ok": False, "error": f"Unhandled mock subcmd: {subcmd}"}


class TestSSHClientAndMockTransport(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = ConnectionProfile(
            id="usb-nura",
            name="USB Nura",
            host="172.16.42.1",
            user="user",
            port=22,
        )

    def test_controlmaster_arguments(self) -> None:
        args = build_ssh_base_args(self.profile, control_path="/run/user/1000/nuralink-%r@%h:%p")
        joined = " ".join(args)
        self.assertIn("ControlMaster=auto", joined)
        self.assertIn("ControlPersist=10m", joined)
        self.assertIn("ControlPath=/run/user/1000/nuralink-%r@%h:%p", joined)
        self.assertIn("ConnectTimeout=5", joined)
        self.assertIn("ServerAliveInterval=15", joined)
        self.assertIn("BatchMode=yes", joined)

        custom = ConnectionProfile(id="wifi", name="Wi-Fi", host="192.168.1.50", user="user", port=2222)
        args2 = build_ssh_base_args(custom, control_path="/tmp/cp")
        self.assertIn("-p", args2)
        self.assertIn("2222", args2)

    def test_remote_arg_quoting(self) -> None:
        dangerous = "hello; rm -rf / $(whoami) 'quoted'"
        q = quote_remote_arg(dangerous)
        self.assertTrue(q.startswith("'"))
        self.assertNotEqual(q, dangerous)

    def test_mmcli_sms_escaping_unicode_and_special_chars(self) -> None:
        text = "مرحبا! It's \"quoted\" \\ $(reboot); line1\nline2"
        escaped = escape_mmcli_value(text)
        self.assertIn("مرحبا!", escaped)
        self.assertIn("\\'", escaped)
        self.assertIn("\\\\", escaped)
        self.assertNotIn("\r", escaped)

        argv = build_mmcli_sms_args("+213 550-12-34-56", text)
        self.assertEqual(argv[:3], ["mmcli", "-m", "any"])
        self.assertTrue(argv[3].startswith("--messaging-create-sms=text='"))
        self.assertIn("number='+213550123456'", argv[3])
        self.assertIn("مرحبا!", argv[3])

        with self.assertRaises(ValueError):
            build_mmcli_sms_args("not-a-phone;rm", "hi")
        with self.assertRaises(ValueError):
            build_mmcli_sms_args("+213550123456", "   ")

    def test_mock_ssh_transport_and_bridge(self) -> None:
        agent_path = ROOT / "src" / "nuralink" / "remote" / "nuralink_agent.py"
        mock = MockSSHTransport(agent_path)
        ssh = SSHClient(self.profile, control_path="/tmp/test-nuralink-%r@%h:%p", runner=mock)
        bridge = RemoteBridge(ssh, agent_local_path=agent_path)

        ok, latency, err = ssh.check_connection()
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertGreaterEqual(latency, 0.0)

        # First call deploys agent and verifies SHA-256
        telem = bridge.get_telemetry()
        self.assertEqual(telem["hostname"], "nura-montana")
        self.assertEqual(mock.remote_hash, mock.agent_hash)

        # Contacts cache populates and resolves national number in Call Log
        contacts, eds_ok, _src = bridge.list_contacts()
        self.assertTrue(eds_ok)
        self.assertEqual(len(contacts), 1)
        calls = bridge.list_calls()
        self.assertEqual(calls[0].contact_name, "Karim")

        # SMS send works with Arabic text
        sent = bridge.send_sms("+213550112233", "أهلاً بك 'test'")
        self.assertTrue(sent["sent"])

        # Sudo pipes password via stdin, never in argv
        res = ssh.run_sudo("systemctl restart phosh", "secret-pw")
        self.assertTrue(res.ok)
        self.assertNotIn("secret-pw", " ".join(mock.calls[-1]))
        self.assertEqual(mock.stdins[-1], b"secret-pw\n")


        # Sudo dmesg with priority filter
        dmesg_out = bridge.get_dmesg_logs_sudo("secret-pw", lines=100, priority="err")
        self.assertIn("sudo-ok", dmesg_out)
        self.assertIn("err,crit,alert,emerg", " ".join(mock.calls[-1]))


        # Sudo Wi-Fi control & APK upgrades (selected and all)
        wifi_res = bridge.set_system_control_sudo("wifi", True, "secret-pw")
        self.assertTrue(wifi_res["sudo"])
        self.assertIn("nmcli radio wifi on", " ".join(mock.calls[-1]))

        upg_sel = bridge.apk_upgrade_packages("secret-pw", ["wireplumber", "wayland-libs-cursor"])
        self.assertIn("sudo-ok", upg_sel)
        self.assertIn("apk add --upgrade wireplumber wayland-libs-cursor", " ".join(mock.calls[-1]))

        upg_all = bridge.apk_upgrade_packages("secret-pw", None)
        self.assertIn("sudo-ok", upg_all)
        self.assertIn("apk upgrade", " ".join(mock.calls[-1]))

        # Clean ControlMaster exit on quit
        ssh.close_all_masters()
        self.assertIn("-O", mock.calls[-1])
        self.assertIn("exit", mock.calls[-1])


if __name__ == "__main__":
    unittest.main()
