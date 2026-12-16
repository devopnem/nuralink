"""Rsync runner supporting Phone->PC, PC->Phone, Two-Way sync, dry-run, and live progress."""

from __future__ import annotations

import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from nuralink.core.models import ConnectionProfile, SyncRule
from nuralink.core.ssh_client import build_rsync_ssh_transport


_PROGRESS_RE = re.compile(r"(\d{1,3})%")


@dataclass
class RsyncResult:
    returncode: int
    output: str
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def _ensure_trailing_slash(path: str) -> str:
    return path if path.endswith("/") else f"{path}/"


class RsyncRunner:
    """Executes native `rsync` over the multiplexed OpenSSH transport."""

    def __init__(self, profile: ConnectionProfile, control_path: str | None = None) -> None:
        self.profile = profile
        self.control_path = control_path

    def set_profile(self, profile: ConnectionProfile) -> None:
        self.profile = profile

    def _build_single_command(
        self,
        source: str,
        destination: str,
        *,
        excludes: list[str] | None = None,
        delete_extraneous: bool = False,
        update_only: bool = False,
        dry_run: bool = False,
        files_from_list: list[str] | None = None,
    ) -> list[str]:
        transport = build_rsync_ssh_transport(self.profile, self.control_path)
        cmd = ["rsync", "-avz", "--progress", "-e", transport]
        if update_only:
            cmd.append("-u")
        if dry_run:
            cmd.append("--dry-run")
        if delete_extraneous and not update_only:
            cmd.append("--delete")
        for pat in excludes or []:
            pat = pat.strip()
            if pat:
                cmd.extend(["--exclude", pat])
        if files_from_list:
            # Include only selected filenames at root of source directory.
            for fname in files_from_list:
                cmd.extend(["--include", fname])
            cmd.extend(["--exclude", "*"])
        cmd.extend([source, destination])
        return cmd

    def build_rule_commands(self, rule: SyncRule, *, dry_run: bool = False) -> list[list[str]]:
        """Build one (or two for two-way) rsync commands for a SyncRule."""
        local_dir = _ensure_trailing_slash(os.path.expanduser(rule.local_path))
        remote_spec = f"{self.profile.target}:{_ensure_trailing_slash(rule.remote_path)}"

        if rule.direction == "phone_to_pc":
            return [
                self._build_single_command(
                    remote_spec,
                    local_dir,
                    excludes=rule.excludes,
                    delete_extraneous=rule.delete_extraneous,
                    dry_run=dry_run,
                )
            ]
        if rule.direction == "pc_to_phone":
            return [
                self._build_single_command(
                    local_dir,
                    remote_spec,
                    excludes=rule.excludes,
                    delete_extraneous=rule.delete_extraneous,
                    dry_run=dry_run,
                )
            ]
        # Two-way sync: newest wins using `rsync -u` in both directions (never --delete).
        return [
            self._build_single_command(
                remote_spec,
                local_dir,
                excludes=rule.excludes,
                delete_extraneous=False,
                update_only=True,
                dry_run=dry_run,
            ),
            self._build_single_command(
                local_dir,
                remote_spec,
                excludes=rule.excludes,
                delete_extraneous=False,
                update_only=True,
                dry_run=dry_run,
            ),
        ]

    def _run_command(
        self,
        cmd: list[str],
        *,
        on_line: Callable[[str], None] | None = None,
        on_progress: Callable[[float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str]:
        lines: list[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError:
            msg = "`rsync` binary not found in PATH. Install it via `xbps-install -S rsync`."
            if on_line:
                on_line(msg + "\n")
            return 127, msg

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                break
            lines.append(raw_line)
            if on_line:
                on_line(raw_line)
            if on_progress:
                match = _PROGRESS_RE.search(raw_line)
                if match:
                    pct = max(0, min(100, int(match.group(1)))) / 100.0
                    on_progress(pct)

        rc = proc.wait()
        return rc, "".join(lines)

    def run_rule(
        self,
        rule: SyncRule,
        *,
        dry_run: bool = False,
        on_line: Callable[[str], None] | None = None,
        on_progress: Callable[[float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RsyncResult:
        """Execute a SyncRule (or dry-run preview) and stream output."""
        local_path = Path(os.path.expanduser(rule.local_path))
        if not dry_run:
            local_path.mkdir(parents=True, exist_ok=True)
        commands = self.build_rule_commands(rule, dry_run=dry_run)
        combined: list[str] = []
        final_rc = 0
        for idx, cmd in enumerate(commands, start=1):
            if len(commands) > 1 and on_line:
                phase = "Phone -> PC (newer)" if idx == 1 else "PC -> Phone (newer)"
                on_line(f"=== Pass {idx}/2: {phase} ===\n")
            rc, out = self._run_command(
                cmd,
                on_line=on_line,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
            combined.append(out)
            if rc != 0:
                final_rc = rc
                break
        if final_rc == 0 and on_progress:
            on_progress(1.0)
        return RsyncResult(returncode=final_rc, output="".join(combined), dry_run=dry_run)

    def sync_screenshots(
        self,
        local_dir: str,
        *,
        remote_dir: str = "~/Pictures/Screenshots",
        selected_names: list[str] | None = None,
        on_line: Callable[[str], None] | None = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> RsyncResult:
        """Copy all or selected screenshots from the phone to local_dir via rsync."""
        expanded = Path(os.path.expanduser(local_dir))
        expanded.mkdir(parents=True, exist_ok=True)
        cmd = self._build_single_command(
            f"{self.profile.target}:{_ensure_trailing_slash(remote_dir)}",
            _ensure_trailing_slash(str(expanded)),
            files_from_list=selected_names,
        )
        rc, out = self._run_command(cmd, on_line=on_line, on_progress=on_progress)
        if rc == 0 and on_progress:
            on_progress(1.0)
        return RsyncResult(returncode=rc, output=out, dry_run=False)
