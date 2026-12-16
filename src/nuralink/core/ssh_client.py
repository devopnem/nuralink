"""SSH ControlMaster transport manager using native OpenSSH CLI (zero pip deps)."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from nuralink.core.models import ConnectionProfile


_PHONE_CLEAN_RE = re.compile(r"[\s\-().]+")
_PHONE_VALID_RE = re.compile(r"^\+?[0-9*#]{2,32}$")


@dataclass
class SSHResult:
    """Result of an SSH command execution."""

    returncode: int
    stdout: str
    stderr: str
    duration_ms: float = 0.0
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def build_control_path(runtime_dir: str | None = None) -> str:
    """Return the OpenSSH ControlPath template in $XDG_RUNTIME_DIR."""
    base = runtime_dir if runtime_dir is not None else os.environ.get("XDG_RUNTIME_DIR", "")
    if not base:
        base = f"/tmp/nuralink-{os.getuid()}"
        Path(base).mkdir(parents=True, exist_ok=True)
    return os.path.join(base, "nuralink-%r@%h:%p")


def quote_remote_arg(value: str) -> str:
    """Safely POSIX-shell-quote a single argument for remote execution."""
    return shlex.quote(value)


def sanitize_phone_number(number: str) -> str:
    """Strip formatting characters and validate a dialable phone number."""
    cleaned = _PHONE_CLEAN_RE.sub("", (number or "").strip())
    if not _PHONE_VALID_RE.match(cleaned):
        raise ValueError(f"Invalid phone number: {number!r}")
    return cleaned


def escape_mmcli_value(value: str) -> str:
    """Escape a string value for single-quoted mmcli key='value' arguments.

    Handles backslashes, single quotes, double quotes, control chars, and
    arbitrary Unicode (including Arabic text) safely when passed via argv.
    """
    normalized = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    # Escape backslashes first, then single quotes, and neutralize null bytes.
    escaped = normalized.replace("\x00", "")
    escaped = escaped.replace("\\", "\\\\")
    escaped = escaped.replace("'", "\\'")
    return escaped


def build_mmcli_sms_args(number: str, text: str) -> list[str]:
    """Build safe argv list for `mmcli -m any --messaging-create-sms=...`."""
    clean_num = sanitize_phone_number(number)
    if not (text or "").strip():
        raise ValueError("SMS message text cannot be empty.")
    esc_text = escape_mmcli_value(text)
    esc_num = escape_mmcli_value(clean_num)
    return [
        "mmcli",
        "-m",
        "any",
        f"--messaging-create-sms=text='{esc_text}',number='{esc_num}'",
    ]


def build_ssh_base_args(
    profile: ConnectionProfile,
    *,
    control_path: str | None = None,
    batch_mode: bool = True,
    connect_timeout: int = 5,
    extra_options: Sequence[str] = (),
) -> list[str]:
    """Construct the native OpenSSH command prefix with ControlMaster multiplexing."""
    cp = control_path or build_control_path()
    args = [
        "ssh",
        "-o",
        "ControlMaster=auto",
        "-o",
        "ControlPersist=10m",
        "-o",
        f"ControlPath={cp}",
        "-o",
        f"ConnectTimeout={connect_timeout}",
        "-o",
        "ServerAliveInterval=15",
    ]
    if batch_mode:
        args.extend(["-o", "BatchMode=yes"])
    if profile.port and profile.port != 22:
        args.extend(["-p", str(profile.port)])
    if profile.identity_file:
        args.extend(["-i", os.path.expanduser(profile.identity_file)])
    for opt in extra_options:
        args.extend(["-o", opt])
    return args


def build_rsync_ssh_transport(
    profile: ConnectionProfile,
    control_path: str | None = None,
) -> str:
    """Return the `-e` SSH transport string for rsync using ControlMaster."""
    args = build_ssh_base_args(profile, control_path=control_path, batch_mode=True)
    return " ".join(shlex.quote(a) for a in args)


def detect_terminal(preferred: str = "") -> list[str] | None:
    """Detect an available GNOME / Linux terminal emulator."""
    candidates: list[tuple[str, list[str]]] = [
        ("kgx", ["kgx", "--"]),
        ("ptyxis", ["ptyxis", "--"]),
        ("gnome-terminal", ["gnome-terminal", "--"]),
        ("foot", ["foot"]),
        ("alacritty", ["alacritty", "-e"]),
        ("kitty", ["kitty"]),
        ("xterm", ["xterm", "-e"]),
    ]
    if preferred:
        path = shutil.which(preferred)
        if path:
            for name, cmd in candidates:
                if name == preferred:
                    return [path, *cmd[1:]]
            return [path, "-e"]
    for name, cmd in candidates:
        path = shutil.which(name)
        if path:
            return [path, *cmd[1:]]
    return None


class SSHClient:
    """Multiplexed OpenSSH client wrapping system `ssh` and `scp` binaries."""

    def __init__(
        self,
        profile: ConnectionProfile,
        *,
        control_path: str | None = None,
        runner: Callable[..., subprocess.CompletedProcess[Any]] | None = None,
        popen_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.profile = profile
        self.control_path = control_path or build_control_path()
        self._runner = runner or subprocess.run
        self._popen_factory = popen_factory or subprocess.Popen
        self._lock = threading.Lock()
        self._opened_targets: set[tuple[str, int, str]] = set()

    def set_profile(self, profile: ConnectionProfile) -> None:
        with self._lock:
            self.profile = profile

    def _profile_key(self, profile: ConnectionProfile | None = None) -> tuple[str, int, str]:
        p = profile or self.profile
        return (p.target, p.port, self.control_path)

    def build_command(
        self,
        remote_cmd: str | Sequence[str],
        *,
        batch_mode: bool = True,
        connect_timeout: int = 5,
    ) -> list[str]:
        """Build full argv list for invoking a remote command via multiplexed SSH."""
        base = build_ssh_base_args(
            self.profile,
            control_path=self.control_path,
            batch_mode=batch_mode,
            connect_timeout=connect_timeout,
        )
        base.append(self.profile.target)
        if isinstance(remote_cmd, str):
            base.append(remote_cmd)
        else:
            base.append(" ".join(quote_remote_arg(str(a)) for a in remote_cmd))
        return base

    def run(
        self,
        remote_cmd: str | Sequence[str],
        *,
        stdin_data: bytes | str | None = None,
        timeout: float = 30.0,
        batch_mode: bool = True,
    ) -> SSHResult:
        """Execute a command over SSH and return stdout/stderr/exit status."""
        cmd = self.build_command(remote_cmd, batch_mode=batch_mode)
        input_bytes: bytes | None
        if isinstance(stdin_data, str):
            input_bytes = stdin_data.encode("utf-8")
        else:
            input_bytes = stdin_data

        start = time.monotonic()
        try:
            proc = self._runner(
                cmd,
                input=input_bytes,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            elapsed = (time.monotonic() - start) * 1000.0
            stdout = (
                proc.stdout.decode("utf-8", errors="replace")
                if isinstance(proc.stdout, (bytes, bytearray))
                else str(proc.stdout or "")
            )
            stderr = (
                proc.stderr.decode("utf-8", errors="replace")
                if isinstance(proc.stderr, (bytes, bytearray))
                else str(proc.stderr or "")
            )
            if proc.returncode == 0:
                with self._lock:
                    self._opened_targets.add(self._profile_key())
            return SSHResult(
                returncode=proc.returncode,
                stdout=stdout,
                stderr=stderr,
                duration_ms=elapsed,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = (time.monotonic() - start) * 1000.0
            out = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, (bytes, bytearray))
                else str(exc.stdout or "")
            )
            err = (
                exc.stderr.decode("utf-8", errors="replace")
                if isinstance(exc.stderr, (bytes, bytearray))
                else str(exc.stderr or f"SSH command timed out after {timeout}s")
            )
            return SSHResult(
                returncode=124,
                stdout=out,
                stderr=err,
                duration_ms=elapsed,
                timed_out=True,
            )
        except FileNotFoundError:
            return SSHResult(
                returncode=127,
                stdout="",
                stderr="OpenSSH client (`ssh`) not found in PATH.",
                duration_ms=0.0,
            )

    def run_sudo(
        self,
        remote_cmd: str,
        password: str,
        *,
        timeout: float = 60.0,
    ) -> SSHResult:
        """Execute a remote shell command with `sudo -S`, piping password via stdin."""
        wrapped = f"sudo -S -p '' sh -c {quote_remote_arg(remote_cmd)}"
        return self.run(wrapped, stdin_data=f"{password}\n", timeout=timeout)

    def run_streaming(
        self,
        remote_cmd: str,
        on_line: Callable[[str, bool], None],
        *,
        sudo_password: str | None = None,
        cancel_event: threading.Event | None = None,
        reverse_forward: tuple[int, int] | None = None,
    ) -> int:
        """Execute a remote command and stream stdout/stderr lines via callback."""
        if sudo_password is not None:
            actual_cmd = f"sudo -S -p '' sh -c {quote_remote_arg(remote_cmd)}"
        else:
            actual_cmd = remote_cmd

        if reverse_forward is not None:
            r_port, l_port = reverse_forward
            cmd = [
                "ssh",
                "-o",
                "ControlMaster=no",
                "-o",
                "ControlPath=none",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "ServerAliveInterval=15",
                "-o",
                "ExitOnForwardFailure=yes",
                "-R",
                f"127.0.0.1:{r_port}:127.0.0.1:{l_port}",
            ]
            if self.profile.port and self.profile.port != 22:
                cmd.extend(["-p", str(self.profile.port)])
            if self.profile.identity_file:
                cmd.extend(["-i", os.path.expanduser(self.profile.identity_file)])
            cmd.extend([self.profile.target, actual_cmd])
        else:
            cmd = self.build_command(actual_cmd)
        proc = self._popen_factory(
            cmd,
            stdin=subprocess.PIPE if sudo_password is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )

        if sudo_password is not None and proc.stdin is not None:
            try:
                proc.stdin.write(f"{sudo_password}\n")
                proc.stdin.flush()
                proc.stdin.close()
            except OSError:
                pass

        def _pump(stream: Any, is_err: bool) -> None:
            if stream is None:
                return
            try:
                for line in stream:
                    on_line(line, is_err)
            finally:
                try:
                    stream.close()
                except OSError:
                    pass

        t_out = threading.Thread(target=_pump, args=(proc.stdout, False), daemon=True)
        t_err = threading.Thread(target=_pump, args=(proc.stderr, True), daemon=True)
        t_out.start()
        t_err.start()

        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
            time.sleep(0.05)

        t_out.join(timeout=2)
        t_err.join(timeout=2)
        rc = proc.wait()
        if rc == 0:
            with self._lock:
                self._opened_targets.add(self._profile_key())
        return rc

    def check_connection(self) -> tuple[bool, float, str]:
        """Verify live SSH connectivity (and establish ControlMaster if needed)."""
        res = self.run("printf ok", timeout=8.0)
        if res.ok and res.stdout.strip() == "ok":
            return True, res.duration_ms, ""
        err = res.stderr.strip() or f"SSH exited with code {res.returncode}"
        return False, res.duration_ms, err

    def is_auth_error(self, error_text: str) -> bool:
        """Detect whether an SSH error indicates missing key authentication."""
        lower = (error_text or "").lower()
        return any(
            marker in lower
            for marker in (
                "permission denied",
                "publickey",
                "authentication failed",
                "host key verification failed",
            )
        )

    def scp_upload(self, local_path: str | Path, remote_path: str, *, timeout: float = 120.0) -> SSHResult:
        """Upload a local file to the remote device via `scp` using ControlMaster."""
        cmd = [
            "scp",
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={self.control_path}",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
        ]
        if self.profile.port and self.profile.port != 22:
            cmd.extend(["-P", str(self.profile.port)])
        if self.profile.identity_file:
            cmd.extend(["-i", os.path.expanduser(self.profile.identity_file)])
        cmd.extend([str(local_path), f"{self.profile.target}:{remote_path}"])
        start = time.monotonic()
        proc = self._runner(cmd, capture_output=True, timeout=timeout, check=False)
        elapsed = (time.monotonic() - start) * 1000.0
        return SSHResult(
            returncode=proc.returncode,
            stdout=proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or ""),
            stderr=proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr or ""),
            duration_ms=elapsed,
        )

    def scp_download(self, remote_path: str, local_path: str | Path, *, timeout: float = 120.0) -> SSHResult:
        """Download a remote file via `scp` using ControlMaster."""
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "scp",
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={self.control_path}",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
        ]
        if self.profile.port and self.profile.port != 22:
            cmd.extend(["-P", str(self.profile.port)])
        if self.profile.identity_file:
            cmd.extend(["-i", os.path.expanduser(self.profile.identity_file)])
        cmd.extend([f"{self.profile.target}:{remote_path}", str(local_path)])
        start = time.monotonic()
        proc = self._runner(cmd, capture_output=True, timeout=timeout, check=False)
        elapsed = (time.monotonic() - start) * 1000.0
        return SSHResult(
            returncode=proc.returncode,
            stdout=proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or ""),
            stderr=proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr or ""),
            duration_ms=elapsed,
        )

    def close_master(self, profile: ConnectionProfile | None = None) -> None:
        """Close the ControlMaster socket cleanly if opened by NuraLink."""
        key = self._profile_key(profile)
        with self._lock:
            if key not in self._opened_targets:
                return
            self._opened_targets.discard(key)
        target, port, cp = key
        cmd = ["ssh", "-o", f"ControlPath={cp}", "-O", "exit"]
        if port != 22:
            cmd.extend(["-p", str(port)])
        cmd.append(target)
        try:
            self._runner(cmd, capture_output=True, timeout=5, check=False)
        except Exception:
            pass

    def close_all_masters(self) -> None:
        """Close all ControlMaster sockets opened during this session."""
        with self._lock:
            keys = list(self._opened_targets)
            self._opened_targets.clear()
        for target, port, cp in keys:
            cmd = ["ssh", "-o", f"ControlPath={cp}", "-O", "exit"]
            if port != 22:
                cmd.extend(["-p", str(port)])
            cmd.append(target)
            try:
                self._runner(cmd, capture_output=True, timeout=5, check=False)
            except Exception:
                pass

    def build_ssh_copy_id_command(self) -> list[str]:
        """Build the interactive `ssh-copy-id` command for key setup."""
        cmd = ["ssh-copy-id"]
        if self.profile.port and self.profile.port != 22:
            cmd.extend(["-p", str(self.profile.port)])
        if self.profile.identity_file:
            cmd.extend(["-i", os.path.expanduser(self.profile.identity_file)])
        cmd.append(self.profile.target)
        return cmd

    def open_external_terminal(self, *, preferred_terminal: str = "", run_copy_id: bool = False) -> tuple[bool, str]:
        """Launch a native external terminal connected via SSH or running ssh-copy-id."""
        term_cmd = detect_terminal(preferred_terminal)
        if not term_cmd:
            return False, "No supported terminal emulator (kgx, gnome-terminal, xterm) found."
        if run_copy_id:
            inner = self.build_ssh_copy_id_command()
            shell_snippet = (
                f"{' '.join(shlex.quote(x) for x in inner)}; "
                "echo ''; echo 'Press Enter to close...'; read _"
            )
            full_cmd = [*term_cmd, "sh", "-c", shell_snippet]
        else:
            ssh_cmd = ["ssh"]
            if self.profile.port and self.profile.port != 22:
                ssh_cmd.extend(["-p", str(self.profile.port)])
            if self.profile.identity_file:
                ssh_cmd.extend(["-i", os.path.expanduser(self.profile.identity_file)])
            ssh_cmd.append(self.profile.target)
            full_cmd = [*term_cmd, *ssh_cmd]
        try:
            self._popen_factory(full_cmd, start_new_session=True)
            return True, ""
        except OSError as exc:
            return False, str(exc)
