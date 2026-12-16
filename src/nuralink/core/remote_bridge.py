"""High-level bridge between NuraLink UI and the remote JSON agent over SSH."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from nuralink.core.models import (
    CallRecord,
    Contact,
    ScreenshotFile,
    ServiceUnit,
    SmsMessage,
    SmsThread,
    phone_match_keys,
)
from nuralink.core.local_proxy import LocalHttpProxy, detect_local_ip_for
from nuralink.core.ssh_client import SSHClient, quote_remote_arg


REMOTE_AGENT_PATH = "~/.local/share/nuralink/agent.py"


class RemoteAgentError(RuntimeError):
    """Raised when the remote agent or SSH transport reports an error."""


class RemoteBridge:
    """Manages agent synchronization (SHA-256 verified) and typed RPC calls."""

    def __init__(self, ssh: SSHClient, agent_local_path: Path | None = None) -> None:
        self.ssh = ssh
        self.agent_local_path = agent_local_path or (
            Path(__file__).resolve().parent.parent / "remote" / "nuralink_agent.py"
        )
        self._deploy_lock = threading.Lock()
        self._deployed_targets: dict[str, str] = {}
        self._contacts_cache: list[Contact] = []
        self._phone_name_map: dict[str, str] = {}

    def _local_agent_bytes(self) -> tuple[bytes, str]:
        data = self.agent_local_path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        return data, digest

    def invalidate_deploy_cache(self) -> None:
        with self._deploy_lock:
            self._deployed_targets.clear()

    def ensure_agent_deployed(self, *, force: bool = False) -> bool:
        """Sync nuralink_agent.py to ~/.local/share/nuralink/agent.py if SHA-256 differs."""
        target = f"{self.ssh.profile.target}:{self.ssh.profile.port}"
        agent_bytes, local_hash = self._local_agent_bytes()

        with self._deploy_lock:
            if not force and self._deployed_targets.get(target) == local_hash:
                return True

            check_cmd = (
                "mkdir -p ~/.local/share/nuralink && "
                "if [ -f ~/.local/share/nuralink/agent.py ]; then "
                "sha256sum ~/.local/share/nuralink/agent.py | awk '{print $1}'; "
                "else echo MISSING; fi"
            )
            res = self.ssh.run(check_cmd, timeout=10.0)
            if not res.ok:
                raise RemoteAgentError(res.stderr.strip() or f"SSH check failed (code {res.returncode})")

            remote_hash = res.stdout.strip().splitlines()[-1].strip() if res.stdout.strip() else ""
            if remote_hash != local_hash:
                upload_cmd = (
                    "mkdir -p ~/.local/share/nuralink && "
                    "cat > ~/.local/share/nuralink/agent.py.tmp && "
                    "chmod 700 ~/.local/share/nuralink/agent.py.tmp && "
                    "mv ~/.local/share/nuralink/agent.py.tmp ~/.local/share/nuralink/agent.py && "
                    "sha256sum ~/.local/share/nuralink/agent.py | awk '{print $1}'"
                )
                up_res = self.ssh.run(upload_cmd, stdin_data=agent_bytes, timeout=25.0)
                if not up_res.ok:
                    raise RemoteAgentError(up_res.stderr.strip() or "Failed to upload remote agent.")
                verified = up_res.stdout.strip().splitlines()[-1].strip() if up_res.stdout.strip() else ""
                if verified != local_hash:
                    raise RemoteAgentError(
                        f"Remote agent SHA-256 mismatch (expected {local_hash[:12]}, got {verified[:12]})."
                    )

            self._deployed_targets[target] = local_hash
            return True

    def call_agent(
        self,
        subcommand: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        """Invoke a remote agent subcommand and return its parsed `data` field."""
        self.ensure_agent_deployed()
        stdin_json = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        remote_cmd = f"python3 ~/.local/share/nuralink/agent.py {quote_remote_arg(subcommand)}"
        res = self.ssh.run(remote_cmd, stdin_data=stdin_json, timeout=timeout)
        raw_out = res.stdout.strip()

        if not raw_out:
            raise RemoteAgentError(
                res.stderr.strip() or f"Remote agent `{subcommand}` returned no output (exit {res.returncode})."
            )

        # Parse the last non-empty JSON line in case of benign warnings on stdout.
        json_line = raw_out.splitlines()[-1]
        try:
            envelope = json.loads(json_line)
        except json.JSONDecodeError as exc:
            raise RemoteAgentError(
                f"Invalid JSON from remote agent `{subcommand}`: {raw_out[:240]}"
            ) from exc

        if not isinstance(envelope, dict) or not envelope.get("ok"):
            err = envelope.get("error") if isinstance(envelope, dict) else str(envelope)
            raise RemoteAgentError(str(err or f"Remote agent `{subcommand}` failed."))
        return envelope.get("data")

    # ------------------------------------------------------------------
    # Contact resolution cache
    # ------------------------------------------------------------------

    def update_contacts_cache(self, contacts: list[Contact]) -> None:
        self._contacts_cache = list(contacts)
        mapping: dict[str, str] = {}
        for c in contacts:
            for p in c.phones:
                for key in phone_match_keys(p.number):
                    mapping.setdefault(key, c.full_name)
        self._phone_name_map = mapping

    @property
    def cached_contacts(self) -> list[Contact]:
        return self._contacts_cache

    def resolve_contact_name(self, number: str) -> str:
        for key in phone_match_keys(number):
            if key in self._phone_name_map:
                return self._phone_name_map[key]
        return ""

    # ------------------------------------------------------------------
    # Typed high-level methods
    # ------------------------------------------------------------------

    def get_telemetry(self) -> dict[str, Any]:
        return self.call_agent("telemetry", timeout=15.0)

    def push_clipboard(self, text: str) -> dict[str, Any]:
        return self.call_agent("clipboard_set", {"text": text}, timeout=10.0)

    def pull_clipboard(self) -> str:
        data = self.call_agent("clipboard_get", timeout=10.0)
        return str(data.get("text", ""))

    def open_url(self, url: str) -> dict[str, Any]:
        return self.call_agent("open_url", {"url": url}, timeout=10.0)

    def open_in_gnome_files(self) -> tuple[bool, str]:
        """Mount phone via SFTP using `gio mount` and open in GNOME Files (nautilus)."""
        prof = self.ssh.profile
        port_part = f":{prof.port}" if prof.port and prof.port != 22 else ""
        sftp_uri = f"sftp://{prof.user}@{prof.host}{port_part}/home/{prof.user}"
        try:
            subprocess.run(["gio", "mount", f"sftp://{prof.user}@{prof.host}{port_part}/"], timeout=10, check=False)
            for opener in (["nautilus", sftp_uri], ["gio", "open", sftp_uri]):
                try:
                    subprocess.Popen(opener, start_new_session=True)
                    return True, sftp_uri
                except FileNotFoundError:
                    continue
            return False, "Neither `nautilus` nor `gio` was found."
        except Exception as exc:
            return False, str(exc)

    def list_screenshots(self) -> list[ScreenshotFile]:
        data = self.call_agent("screenshots_list", timeout=15.0)
        return [ScreenshotFile.from_dict(item) for item in data.get("files", [])]

    def capture_screenshot(self) -> ScreenshotFile:
        data = self.call_agent("screenshot_capture", timeout=20.0)
        return ScreenshotFile.from_dict(data)

    def delete_screenshot(self, remote_path: str) -> None:
        self.call_agent("screenshot_delete", {"remote_path": remote_path}, timeout=15.0)

    def list_contacts(self) -> tuple[list[Contact], bool, str]:
        data = self.call_agent("contacts_list", timeout=25.0)
        contacts = [Contact.from_dict(c) for c in data.get("contacts", [])]
        self.update_contacts_cache(contacts)
        return contacts, bool(data.get("eds_write_available", False)), str(data.get("source", "sqlite"))

    def save_contact(self, contact: Contact) -> dict[str, Any]:
        return self.call_agent("contacts_save", contact.to_dict(), timeout=20.0)

    def delete_contact(self, uid: str) -> dict[str, Any]:
        return self.call_agent("contacts_delete", {"uid": uid}, timeout=20.0)

    def export_contacts_vcf(self) -> str:
        data = self.call_agent("contacts_export_vcf", timeout=25.0)
        return str(data.get("vcf", ""))

    def import_contacts_vcf(self, vcf_text: str) -> dict[str, Any]:
        return self.call_agent("contacts_import_vcf", {"vcf": vcf_text}, timeout=45.0)

    def find_duplicate_contacts(self) -> list[dict[str, Any]]:
        data = self.call_agent("contacts_duplicates", timeout=20.0)
        return list(data.get("duplicates", []))

    def merge_contacts(self, uids: list[str], primary_uid: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"uids": list(uids)}
        if primary_uid:
            payload["primary_uid"] = primary_uid
        return self.call_agent("contacts_merge", payload, timeout=30.0)

    def list_calls(self) -> list[CallRecord]:
        data = self.call_agent("calls_list", timeout=20.0)
        records: list[CallRecord] = []
        for item in data.get("calls", []):
            rec = CallRecord.from_dict(item)
            if not rec.contact_name:
                rec.contact_name = self.resolve_contact_name(rec.target)
            records.append(rec)
        return records

    def dial_number(self, number: str) -> dict[str, Any]:
        return self.call_agent("call_dial", {"number": number}, timeout=15.0)

    def list_sms_threads(self) -> list[SmsThread]:
        data = self.call_agent("sms_threads", timeout=20.0)
        threads: list[SmsThread] = []
        for item in data.get("threads", []):
            th = SmsThread.from_dict(item)
            resolved = self.resolve_contact_name(th.peer)
            if resolved:
                th.display_name = resolved
            threads.append(th)
        return threads

    def list_sms_messages(self, thread_id: str) -> list[SmsMessage]:
        data = self.call_agent("sms_messages", {"thread_id": thread_id}, timeout=20.0)
        return [SmsMessage.from_dict(m) for m in data.get("messages", [])]

    def send_sms(self, number: str, text: str) -> dict[str, Any]:
        return self.call_agent("sms_send", {"number": number, "text": text}, timeout=35.0)

    def enable_modem_sudo(self, sudo_password: str) -> None:
        res = self.ssh.run_sudo("mmcli -m any -e", sudo_password, timeout=20.0)
        if not res.ok:
            raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or "Failed to enable modem.")

    def delete_sms_message(self, message_id: str) -> dict[str, Any]:
        return self.call_agent("sms_delete_message", {"message_id": str(message_id)}, timeout=20.0)

    def delete_sms_thread(self, thread_id: str) -> dict[str, Any]:
        return self.call_agent("sms_delete_thread", {"thread_id": str(thread_id)}, timeout=20.0)

    def run_ussd(self, code: str) -> str:
        data = self.call_agent("ussd_run", {"code": code}, timeout=40.0)
        return str(data.get("response", ""))

    def get_system_status(self) -> dict[str, Any]:
        return self.call_agent("sys_status", timeout=15.0)

    def set_system_control(self, control: str, value: Any) -> dict[str, Any]:
        return self.call_agent("sys_toggle", {"control": control, "value": value}, timeout=15.0)

    def set_system_control_sudo(self, control: str, value: Any, sudo_password: str) -> dict[str, Any]:
        """Apply a hardware/radio control with sudo when PolicyKit/sysfs restricts SSH."""
        if control == "wifi":
            desired = bool(value)
            state = "on" if desired else "off"
            cmd = f"rfkill {'unblock' if desired else 'block'} wlan 2>/dev/null || true; nmcli radio wifi {state}"
        elif control == "bluetooth":
            desired = bool(value)
            cmd = f"rfkill {'unblock' if desired else 'block'} bluetooth 2>/dev/null || true; bluetoothctl power {'on' if desired else 'off'} || true"
        elif control == "nfc":
            cmd = f"rfkill {'unblock' if bool(value) else 'block'} nfc"
        elif control == "mobile_data":
            cmd = f"nmcli radio wwan {'on' if bool(value) else 'off'}"
        elif control == "brightness":
            pct = max(1, min(100, int(value)))
            cmd = (
                f'if command -v brightnessctl >/dev/null 2>&1; then brightnessctl set {pct}%; '
                f'else for d in /sys/class/backlight/*; do '
                f'mx=$(cat "$d/max_brightness"); val=$(( (mx * {pct} + 50) / 100 )); '
                f'[ "$val" -lt 1 ] && val=1; printf "%s" "$val" > "$d/brightness"; break; done; fi'
            )
        elif control == "torch":
            desired = bool(value)
            if desired:
                cmd = 'for d in /sys/class/leds/*flash* /sys/class/leds/*torch*; do [ -d "$d" ] || continue; cat "$d/max_brightness" > "$d/brightness"; break; done'
            else:
                cmd = 'for d in /sys/class/leds/*flash* /sys/class/leds/*torch*; do [ -d "$d" ] || continue; printf "0" > "$d/brightness"; break; done'
        else:
            raise RemoteAgentError(f"Unsupported sudo control: {control}")

        res = self.ssh.run_sudo(cmd, sudo_password, timeout=20.0)
        if not res.ok:
            raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or f"sudo {control} failed.")
        return {"control": control, "value": value, "sudo": True}

    def list_services(self, scope: str = "system") -> list[ServiceUnit]:
        data = self.call_agent("services_list", {"scope": scope}, timeout=20.0)
        return [ServiceUnit.from_dict(u) for u in data.get("units", [])]

    def service_action(
        self,
        unit: str,
        action: str,
        scope: str = "system",
        *,
        sudo_password: str | None = None,
    ) -> dict[str, Any]:
        if scope == "system" and action != "status" and sudo_password is not None:
            cmd = f"systemctl {action} {quote_remote_arg(unit)} --no-pager"
            res = self.ssh.run_sudo(cmd, sudo_password, timeout=25.0)
            if not res.ok:
                raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or f"Failed to {action} {unit}")
            return {"unit": unit, "action": action, "returncode": 0, "output": res.stdout.strip()}
        return self.call_agent("service_action", {"unit": unit, "action": action, "scope": scope}, timeout=25.0)

    def get_journal_logs(self, unit: str = "", priority: str = "", lines: int = 200) -> str:
        data = self.call_agent("logs_journal", {"unit": unit, "priority": priority, "lines": lines}, timeout=25.0)
        return str(data.get("text", ""))

    def get_dmesg_logs(self, lines: int = 200, priority: str = "") -> str:
        data = self.call_agent("logs_dmesg", {"lines": lines, "priority": priority}, timeout=20.0)
        return str(data.get("text", ""))

    def get_dmesg_logs_sudo(self, sudo_password: str, lines: int = 200, priority: str = "") -> str:
        limit = max(10, min(5000, int(lines)))
        level_map = {
            "err": "err,crit,alert,emerg",
            "warning": "warn,err,crit,alert,emerg",
            "info": "info,notice,warn,err,crit,alert,emerg",
            "debug": "debug,info,notice,warn,err,crit,alert,emerg",
        }
        lvl = f" -l {level_map[priority]}" if priority in level_map else ""
        cmd = f"(dmesg -T{lvl} || dmesg{lvl}) | tail -n {limit}"
        res = self.ssh.run_sudo(cmd, sudo_password, timeout=25.0)
        if not res.ok and not res.stdout:
            raise RemoteAgentError(res.stderr.strip() or "sudo dmesg failed.")
        return res.stdout

    def check_apk_upgrades(self) -> list[dict[str, str]]:
        data = self.call_agent("apk_upgrades", timeout=30.0)
        items = data.get("items")
        if isinstance(items, list):
            return list(items)
        return [{"name": s.split()[0], "installed": "", "available": "", "raw": s} for s in data.get("upgrades", [])]

    def apk_update_index(self, sudo_password: str) -> str:
        res = self.ssh.run_sudo("apk update", sudo_password, timeout=60.0)
        if not res.ok:
            raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or "apk update failed.")
        return (res.stdout + "\n" + res.stderr).strip()

    def apk_upgrade_packages(self, sudo_password: str, package_names: list[str] | None = None) -> str:
        """Upgrade all packages (`apk upgrade`) or specific selected packages (`apk add --upgrade ...`)."""
        if package_names:
            safe_pkgs = " ".join(quote_remote_arg(p) for p in package_names if p.strip())
            if not safe_pkgs:
                raise RemoteAgentError("No packages selected for upgrade.")
            cmd = f"apk add --upgrade {safe_pkgs}"
        else:
            cmd = "apk upgrade"
        res = self.ssh.run_sudo(cmd, sudo_password, timeout=300.0)
        if not res.ok:
            raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or f"{cmd} failed.")
        return (res.stdout + "\n" + res.stderr).strip()


    def _run_apk_streaming_cmd(
        self,
        apk_cmd: str,
        sudo_password: str,
        on_line,
        *,
        use_laptop_net: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> int:
        if not use_laptop_net:
            return self.ssh.run_streaming(
                apk_cmd,
                on_line=on_line,
                sudo_password=sudo_password,
                cancel_event=cancel_event,
            )
        laptop_ip = detect_local_ip_for(self.ssh.profile.host, self.ssh.profile.port)
        allowed = {self.ssh.profile.host, "127.0.0.1"}
        with LocalHttpProxy(host=laptop_ip, port=0, allowed_clients=allowed) as proxy:
            proxy_url = f"http://{laptop_ip}:{proxy.port}"
            env_prefix = (
                f"env http_proxy={proxy_url} https_proxy={proxy_url} "
                f"HTTP_PROXY={proxy_url} HTTPS_PROXY={proxy_url} "
            )
            on_line(
                f"[NuraLink] Using laptop internet proxy at {proxy_url} (direct USB/LAN link, no sshd forwarding required)\n",
                False,
            )
            return self.ssh.run_streaming(
                env_prefix + apk_cmd,
                on_line=on_line,
                sudo_password=sudo_password,
                cancel_event=cancel_event,
            )

    def apk_update_index_streaming(
        self,
        sudo_password: str,
        on_line,
        *,
        use_laptop_net: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> int:
        return self._run_apk_streaming_cmd(
            "apk update",
            sudo_password,
            on_line,
            use_laptop_net=use_laptop_net,
            cancel_event=cancel_event,
        )

    def apk_upgrade_packages_streaming(
        self,
        sudo_password: str,
        package_names: list[str] | None,
        on_line,
        *,
        use_laptop_net: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> int:
        if package_names:
            safe_pkgs = " ".join(quote_remote_arg(p) for p in package_names if p.strip())
            if not safe_pkgs:
                raise RemoteAgentError("No packages selected for upgrade.")
            cmd = f"apk add --upgrade {safe_pkgs}"
        else:
            cmd = "apk upgrade"
        return self._run_apk_streaming_cmd(
            cmd,
            sudo_password,
            on_line,
            use_laptop_net=use_laptop_net,
            cancel_event=cancel_event,
        )

    def list_apk_installed(self, query: str = "") -> tuple[list[str], int]:
        data = self.call_agent("apk_installed", {"query": query}, timeout=25.0)
        return list(data.get("packages", [])), int(data.get("total", 0))

    def install_local_apk(self, local_apk_path: str | Path, sudo_password: str) -> str:
        """Upload a local .apk to /tmp on the phone and install via `sudo -S apk add --allow-untrusted`."""
        src = Path(local_apk_path)
        if not src.exists():
            raise RemoteAgentError(f"Local APK file not found: {src}")
        remote_tmp = f"/tmp/nuralink-{os.path.basename(src.name)}"
        up = self.ssh.scp_upload(src, remote_tmp, timeout=120.0)
        if not up.ok:
            raise RemoteAgentError(up.stderr.strip() or "Failed to upload APK to phone.")
        try:
            cmd = f"apk add --allow-untrusted {quote_remote_arg(remote_tmp)}"
            res = self.ssh.run_sudo(cmd, sudo_password, timeout=120.0)
            if not res.ok:
                raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or "apk add failed.")
            return (res.stdout + "\n" + res.stderr).strip()
        finally:
            self.ssh.run(f"rm -f {quote_remote_arg(remote_tmp)}", timeout=10.0)

    def power_action(self, action: str, *, sudo_password: str | None = None) -> dict[str, Any]:
        if sudo_password is not None and action in ("suspend", "reboot", "bootloader", "poweroff"):
            cmd_map = {
                "suspend": "systemctl suspend",
                "reboot": "systemctl reboot",
                "bootloader": "systemctl reboot --firmware-setup || reboot bootloader",
                "poweroff": "systemctl poweroff",
            }
            res = self.ssh.run_sudo(cmd_map[action], sudo_password, timeout=15.0)
            if not res.ok:
                raise RemoteAgentError(res.stderr.strip() or res.stdout.strip() or f"Power action {action} failed.")
            return {"action": action, "done": True}
        return self.call_agent("power_action", {"action": action}, timeout=15.0)
