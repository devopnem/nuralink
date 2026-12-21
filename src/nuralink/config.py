"""Persistent JSON configuration manager for NuraLink."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nuralink.core.models import ConnectionProfile, MacroItem, SyncRule


def default_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "nuralink"


def default_cache_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "nuralink"


def default_profiles() -> list[ConnectionProfile]:
    return [
        ConnectionProfile(
            id="usb-nura",
            name="USB Nura",
            host="172.16.42.1",
            user="user",
            port=22,
            is_default=True,
        ),
        ConnectionProfile(
            id="wifi-nura",
            name="Wi-Fi Nura",
            host="192.168.1.50",
            user="user",
            port=22,
            is_default=False,
        ),
    ]


def default_sync_rules() -> list[SyncRule]:
    home = str(Path.home())
    return [
        SyncRule(
            id="preset-screenshots",
            name="Screenshots",
            local_path=f"{home}/Pictures/Nura-Screenshots",
            remote_path="~/Pictures/Screenshots",
            direction="phone_to_pc",
            excludes=[".thumbnails/", "*.tmp"],
            delete_extraneous=False,
            enabled=False,
        ),
        SyncRule(
            id="preset-camera",
            name="Camera & Pictures",
            local_path=f"{home}/Pictures/Nura-Camera",
            remote_path="~/Pictures",
            direction="phone_to_pc",
            excludes=["Screenshots/", ".thumbnails/", "*.tmp"],
            delete_extraneous=False,
            enabled=False,
        ),
        SyncRule(
            id="preset-documents",
            name="Documents",
            local_path=f"{home}/Documents/Nura",
            remote_path="~/Documents",
            direction="two_way",
            excludes=["*.swp", ".Trash*"],
            delete_extraneous=False,
            enabled=False,
        ),
        SyncRule(
            id="preset-downloads",
            name="Downloads",
            local_path=f"{home}/Downloads/Nura",
            remote_path="~/Downloads",
            direction="phone_to_pc",
            excludes=["*.part", "*.crdownload"],
            delete_extraneous=False,
            enabled=False,
        ),
        SyncRule(
            id="preset-voice-memos",
            name="Voice Memos",
            local_path=f"{home}/Music/Nura-VoiceMemos",
            remote_path="~/.local/share/org.gnome.SoundRecorder",
            direction="phone_to_pc",
            excludes=["*.tmp"],
            delete_extraneous=False,
            enabled=False,
        ),
    ]


def default_macros() -> list[MacroItem]:
    return [
        MacroItem(
            id="macro-restart-phosh",
            title="Restart Phosh",
            command="systemctl restart phosh",
            use_sudo=True,
            description="Restart the Phosh graphical shell session",
        ),
        MacroItem(
            id="macro-suspend-stats",
            title="Dump Suspend Stats",
            command="cat /sys/power/suspend_stats; echo '---'; systemd-inhibit --list",
            use_sudo=False,
            description="Inspect kernel deep-sleep counters and active sleep inhibitors",
        ),
        MacroItem(
            id="macro-kernel-errors",
            title="Check Kernel Errors",
            command="dmesg -l err,crit,alert,emerg -T | tail -n 50",
            use_sudo=True,
            description="Show the latest 50 kernel error messages with timestamps",
        ),
        MacroItem(
            id="macro-modem-info",
            title="Modem Summary",
            command="mmcli -m any",
            use_sudo=False,
            description="Print full ModemManager status for the active cellular modem",
        ),
    ]


@dataclass
class AppConfig:
    """In-memory representation of ~/.config/nuralink/config.json."""

    active_profile_id: str = "usb-nura"
    profiles: list[ConnectionProfile] = field(default_factory=default_profiles)
    sync_rules: list[SyncRule] = field(default_factory=default_sync_rules)
    macros: list[MacroItem] = field(default_factory=default_macros)
    screenshots_local_dir: str = field(
        default_factory=lambda: str(Path.home() / "Pictures" / "Nura-Screenshots")
    )
    screenshot_auto_copy: bool = True
    dashboard_auto_refresh: bool = True
    dashboard_refresh_seconds: int = 8
    preferred_terminal: str = ""
    ui_font_scale: int = 100

    def active_profile(self) -> ConnectionProfile:
        for prof in self.profiles:
            if prof.id == self.active_profile_id:
                return prof
        if self.profiles:
            return self.profiles[0]
        fallback = default_profiles()[0]
        self.profiles = [fallback]
        self.active_profile_id = fallback.id
        return fallback

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_profile_id": self.active_profile_id,
            "profiles": [p.to_dict() for p in self.profiles],
            "sync_rules": [r.to_dict() for r in self.sync_rules],
            "macros": [m.to_dict() for m in self.macros],
            "screenshots_local_dir": self.screenshots_local_dir,
            "screenshot_auto_copy": self.screenshot_auto_copy,
            "dashboard_auto_refresh": self.dashboard_auto_refresh,
            "dashboard_refresh_seconds": self.dashboard_refresh_seconds,
            "preferred_terminal": self.preferred_terminal,
            "ui_font_scale": self.ui_font_scale,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        profiles_raw = data.get("profiles")
        profiles = (
            [ConnectionProfile.from_dict(p) for p in profiles_raw if isinstance(p, dict)]
            if isinstance(profiles_raw, list) and profiles_raw
            else default_profiles()
        )
        rules_raw = data.get("sync_rules")
        rules = (
            [SyncRule.from_dict(r) for r in rules_raw if isinstance(r, dict)]
            if isinstance(rules_raw, list)
            else default_sync_rules()
        )
        macros_raw = data.get("macros")
        macros = (
            [MacroItem.from_dict(m) for m in macros_raw if isinstance(m, dict)]
            if isinstance(macros_raw, list)
            else default_macros()
        )
        refresh_sec = int(data.get("dashboard_refresh_seconds", 8))
        refresh_sec = max(3, min(120, refresh_sec))
        font_scale = max(80, min(160, int(data.get("ui_font_scale", 100))))
        return cls(
            active_profile_id=str(data.get("active_profile_id", profiles[0].id)),
            profiles=profiles,
            sync_rules=rules,
            macros=macros,
            screenshots_local_dir=str(
                data.get(
                    "screenshots_local_dir",
                    str(Path.home() / "Pictures" / "Nura-Screenshots"),
                )
            ),
            screenshot_auto_copy=bool(data.get("screenshot_auto_copy", True)),
            dashboard_auto_refresh=bool(data.get("dashboard_auto_refresh", True)),
            dashboard_refresh_seconds=refresh_sec,
            preferred_terminal=str(data.get("preferred_terminal", "")),
            ui_font_scale=font_scale,
        )


class ConfigManager:
    """Loads and atomically saves NuraLink JSON configuration."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or (default_config_dir() / "config.json")
        self.config = self.load()

    def load(self) -> AppConfig:
        if not self.config_path.exists():
            cfg = AppConfig()
            return cfg
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg = AppConfig.from_dict(raw)
                migrated = False
                for m in cfg.macros:
                    if m.id == "macro-kernel-errors" and "dmesg" in m.command and not m.use_sudo:
                        m.use_sudo = True
                        migrated = True
                if migrated:
                    self.config = cfg
                    try:
                        self.save()
                    except OSError:
                        pass
                return cfg
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return AppConfig()

    def save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.config_path.with_suffix(".json.tmp")
        payload = json.dumps(self.config.to_dict(), indent=2, ensure_ascii=False)
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        os.replace(tmp_path, self.config_path)
