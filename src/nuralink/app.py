"""NuraLink Adw.Application class with theme-aware CSS and clean SSH ControlMaster teardown."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from pathlib import Path
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from nuralink import APP_ID, APP_NAME, __version__
from nuralink.config import ConfigManager
from nuralink.core.remote_bridge import RemoteBridge
from nuralink.core.rsync_runner import RsyncRunner
from nuralink.core.ssh_client import SSHClient


_APP_CSS = """
.status-dot {
    min-width: 10px;
    min-height: 10px;
    border-radius: 999px;
}
.status-online {
    background-color: @success_color;
}
.status-offline {
    background-color: @error_color;
}
.status-checking {
    background-color: @warning_color;
}
.metric-value {
    font-size: 1.45em;
    font-weight: 700;
}
.metric-card {
    padding: 14px;
    border-radius: 12px;
}
.chat-bubble-in {
    background-color: alpha(@card_bg_color, 0.95);
    border: 1px solid alpha(@borders, 0.7);
    border-radius: 14px;
    padding: 10px 14px;
}
.chat-bubble-out {
    background-color: alpha(@accent_bg_color, 0.22);
    border: 1px solid alpha(@accent_bg_color, 0.45);
    border-radius: 14px;
    padding: 10px 14px;
}
.monospace-log {
    font-family: monospace;
    font-size: 0.95em;
}
.thumb-card {
    padding: 8px;
    border-radius: 10px;
}
"""


class NuraLinkApplication(Adw.Application):
    """Main GTK4 + Libadwaita application."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.config_mgr = ConfigManager()
        active_profile = self.config_mgr.config.active_profile()
        self.ssh = SSHClient(active_profile)
        self.bridge = RemoteBridge(self.ssh)
        self.rsync = RsyncRunner(active_profile, control_path=self.ssh.control_path)
        self.window = None
        self._font_provider = Gtk.CssProvider()

        self._setup_actions()

    def _setup_actions(self) -> None:
        for name, cb in (
            ("preferences", self._on_preferences),
            ("about", self._on_about),
            ("quit", self._on_quit),
            ("font-increase", lambda *_: self.adjust_font_scale(10)),
            ("font-decrease", lambda *_: self.adjust_font_scale(-10)),
            ("font-reset", lambda *_: self.set_font_scale(100)),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("app.font-increase", ["<Control>plus", "<Control>equal"])
        self.set_accels_for_action("app.font-decrease", ["<Control>minus"])
        self.set_accels_for_action("app.font-reset", ["<Control>0"])

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

        provider = Gtk.CssProvider()
        provider.load_from_data(_APP_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            icon_theme = Gtk.IconTheme.get_for_display(display)
            for p in (
                Path.home() / ".local" / "share" / "icons",
                Path(__file__).resolve().parent.parent.parent / "data",
            ):
                if p.exists():
                    icon_theme.add_search_path(str(p))
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._font_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
        self.apply_font_scale(self.config_mgr.config.ui_font_scale)

    def do_activate(self) -> None:
        from nuralink.window import NuraLinkWindow

        if self.window is None:
            self.window = NuraLinkWindow(application=self)
        self.window.present()

    def do_shutdown(self) -> None:
        try:
            self.ssh.close_all_masters()
        except Exception:
            pass
        Adw.Application.do_shutdown(self)


    def apply_font_scale(self, scale_pct: int) -> None:
        scale_pct = max(80, min(160, int(scale_pct)))
        size_pt = round(11.0 * (scale_pct / 100.0), 2)
        css = f"window, dialog, popover {{ font-size: {size_pt}pt; }}\n"
        self._font_provider.load_from_data(css.encode("utf-8"))
        if self.window is not None and hasattr(self.window, "update_font_scale_label"):
            self.window.update_font_scale_label(scale_pct)

    def set_font_scale(self, scale_pct: int) -> None:
        scale_pct = max(80, min(160, int(scale_pct)))
        self.config_mgr.config.ui_font_scale = scale_pct
        self.config_mgr.save()
        self.apply_font_scale(scale_pct)

    def adjust_font_scale(self, delta: int) -> None:
        self.set_font_scale(self.config_mgr.config.ui_font_scale + delta)

    def _on_preferences(self, *_args) -> None:
        if self.window is not None:
            self.window.open_preferences()

    def _on_about(self, *_args) -> None:
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            developer_name="NuraLink Contributors",
            license_type=Gtk.License.GPL_3_0,
            comments="Native GTK4 + Libadwaita desktop companion for Nura (postmarketOS + Phosh) over SSH.",
            website="https://github.com/nuralink/nuralink",
        )
        about.present(self.window)

    def _on_quit(self, *_args) -> None:
        self.quit()
